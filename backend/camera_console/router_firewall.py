"""Router parser and targeted ACL toggle, adapted from camera_firewall.py.

No list-clearing operations. Only the terminal per-camera to_ap deny is removed.
The original standalone CLI remains at the repository root as the reference.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
import hashlib
from html.parser import HTMLParser
import http.client
import http.cookiejar
import ipaddress
import json
import os
from pathlib import Path
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from .router_network import named_url


class FirewallError(Exception):
    """An unsafe, unsupported, or unsuccessful operation."""


@dataclass(frozen=True)
class Rule:
    proto: int
    src: str
    sport: int
    dst: str
    dport: int
    action: int

    def blocks_camera(self, camera: str) -> bool:
        return (self.proto == 0 and self.src == camera and self.sport == 0
                and self.dst == 'any' and self.dport == 0 and self.action in (0, 2))


class Page(HTMLParser):
    """Read only data-table rows and the presence of the portal login form."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self.table = None
        self.row = []
        self.cell = None
        self.login = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'input' and attrs.get('name') == 'login_password':
            self.login = True
        if tag == 'table' and 'data-table' in attrs.get('class', '').split():
            self.table = []
        if self.table is not None:
            if tag == 'tr':
                self.row = []
            if tag in ('td', 'th'):
                self.cell = ''

    def handle_data(self, data):
        if self.cell is not None:
            self.cell += data

    def handle_endtag(self, tag):
        if self.table is not None:
            if tag in ('td', 'th') and self.cell is not None:
                self.row.append(self.cell.strip())
                self.cell = None
            if tag == 'tr':
                self.table.append(self.row)
            if tag == 'table':
                self.tables.append(self.table)
                self.table = None

    @classmethod
    def parse(cls, text):
        page = cls()
        page.feed(text)
        return page


def normalize_router(value):
    if '://' not in value:
        value = 'http://' + value
    parsed = urllib.parse.urlsplit(value)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.path not in ('', '/') or parsed.query or parsed.fragment):
        raise FirewallError('--router must be an HTTP(S) origin, without credentials or a path.')
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc.lower(), '', '', ''))


class SameOriginRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old = urllib.parse.urlsplit(req.full_url)
        new = urllib.parse.urlsplit(newurl)
        if (old.scheme, old.netloc) != (new.scheme, new.netloc):
            raise FirewallError('Refusing a redirect to a different router origin.')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Router:
    def __init__(self, base, password=None, timeout=10, *, connect_host=None):
        self.base = normalize_router(base)
        # Keep base as the saved policy/lock identity. An explicitly authorized
        # name changes only the transport and cookies are fresh on each recreation.
        self.transport_base = named_url(self.base, connect_host) if connect_host else self.base
        self.password = password
        self.timeout = timeout
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),  # Never send LAN requests through an environment proxy.
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
            SameOriginRedirect(),
        )

    def request(self, path, *, query=None, form=None):
        ready = getattr(self, "network_ready", None)
        if ready is not None and not ready():
            raise FirewallError('Named router transport is not current; no request sent.')
        if query:
            path += '?' + urllib.parse.urlencode(query)
        body = urllib.parse.urlencode(form).encode() if form is not None else None
        req = urllib.request.Request(self.transport_base + path, data=body, headers={
            'Referer': self.transport_base + '/', 'Cache-Control': 'no-cache',
        })
        try:
            with self.opener.open(req, timeout=self.timeout) as response:
                body = response.read(2_000_001)
                if len(body) > 2_000_000:
                    raise FirewallError('Unexpectedly large router response.')
                return Page.parse(body.decode('utf-8', errors='replace'))
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            raise FirewallError(f'Router request failed: {exc}') from exc

    def page(self, path):
        page = self.request(path)
        if page.login:
            if self.password is None:
                raise FirewallError('Router login required. Set ESP32_ROUTER_PASSWORD or use --ask-password.')
            # POST only: never put the password into a URL or saved state.
            self.request('/', form={'login_password': self.password})
            page = self.request(path)
            if page.login:
                raise FirewallError('Router login failed or is rate-limited; check the password.')
        return page

    def rules(self):
        aliases = {}
        for table in self.page('/mappings').tables:
            for row in table:
                if len(row) < 3 or len(row[0].split(':')) != 6:
                    continue
                try:
                    address = str(ipaddress.IPv4Address(row[1]))
                except ipaddress.AddressValueError:
                    continue
                if row[2]:
                    aliases.setdefault(row[2], set()).add(address)

        def address(value):
            if value.lower() == 'any':
                return 'any'
            if value in aliases:
                if len(aliases[value]) != 1:
                    raise FirewallError('Ambiguous device name in the router tables.')
                value = next(iter(aliases[value]))
            try:
                net = ipaddress.IPv4Network(value, strict=False)
            except ValueError as exc:
                raise FirewallError('Unrecognized IP/device name in firewall; no guessing.') from exc
            if net.prefixlen == 0:
                return 'any'
            return str(net.network_address) if net.prefixlen == 32 else str(net)

        tables = self.page('/firewall').tables
        if len(tables) != 4:
            raise FirewallError('Unsupported firewall page; expected four ACL tables.')
        result = []
        protocols = {'IP': 0, 'TCP': 6, 'UDP': 17, 'ICMP': 1}
        actions = {'Deny': 0, 'Allow': 1, 'Deny+M': 2, 'Allow+M': 3}
        try:
            for table in tables:
                if not table or table[0][:7] != ['#', 'Proto', 'Source', 'SPort', 'Dest', 'DPort', 'Action']:
                    raise ValueError('Unexpected table headers')
                rules = []
                for row in table[1:]:
                    if row == ['No rules (all packets allowed)']:
                        if len(table) != 2:
                            raise ValueError('Invalid empty table')
                        continue
                    if len(row) < 8 or int(row[0]) != len(rules):
                        raise ValueError('Unexpected rule indexing')
                    rule = Rule(protocols[row[1]], address(row[2]),
                                0 if row[3] == '*' else int(row[3]), address(row[4]),
                                0 if row[5] == '*' else int(row[5]), actions[row[6]])
                    if not (0 <= rule.sport <= 65535 and 0 <= rule.dport <= 65535):
                        raise ValueError('Invalid port')
                    rules.append(rule)
                result.append(rules)
        except (ValueError, KeyError) as exc:
            raise FirewallError('Unsupported or malformed firewall rows; no changes made by parsing.') from exc
        return result

    def delete(self, index, *, acl=2):
        if type(acl) is not int or acl not in (0, 2):
            raise FirewallError('Only managed ingress/camera ACLs can be changed.')
        self.page_mutation({'del_acl': str(acl), 'del_idx': str(index)})

    def add(self, rule, *, acl=2):
        if type(acl) is not int or acl not in (0, 2):
            raise FirewallError('Only managed ingress/camera ACLs can be changed.')
        self.page_mutation(dict(acl_action='Add Rule', acl_list=str(acl), proto=str(rule.proto),
                                src_ip=rule.src, src_port=str(rule.sport or '*'),
                                dst_ip=rule.dst, dst_port=str(rule.dport or '*'),
                                action=str(rule.action)))

    def page_mutation(self, query):
        # Do not retry a delete on transport failure: indices may have shifted.
        if self.request('/firewall', query=query).login:
            raise FirewallError('Router session expired during the change. Run on to verify protection.')


def encode(rules):
    return [[asdict(rule) for rule in group] for group in rules]


def decode(data):
    try:
        groups = [[Rule(**rule) for rule in group] for group in data]
        if len(groups) != 4:
            raise ValueError('Invalid number of ACL lists')
        return groups
    except (TypeError, ValueError, KeyError) as exc:
        raise FirewallError('Invalid saved firewall rules.') from exc


class State:
    def __init__(self, path):
        self.path = Path(path).expanduser()

    def load(self):
        if not self.path.exists():
            return None
        try:
            return json.loads(self.path.read_text())
        except (ValueError, OSError) as exc:
            raise FirewallError('Cannot read saved state; do not overwrite it blindly.') from exc

    def save(self, data):
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=self.path.name + '.', dir=self.path.parent)
        try:
            with os.fdopen(fd, 'w') as stream:
                json.dump(data, stream, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)  # mkstemp uses mode 0600.
            directory_fd = os.open(self.path.parent, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
            try:
                os.fsync(directory_fd)  # Make the rename durable before permitting deletion.
            finally:
                os.close(directory_fd)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    @contextmanager
    def locked(self, router=None):
        try:
            import fcntl
        except ImportError as exc:
            raise FirewallError('File locking requires Linux/macOS.') from exc
        if router is None:
            lock_path = Path(str(self.path) + '.lock')
        else:
            key = hashlib.sha256(router.encode()).hexdigest()[:16]
            lock_path = Path.home() / '.local/state/esp32-camera-firewall/locks' / (key + '.lock')
        lock_path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise FirewallError('Another toggle process is changing this router/state.') from exc
            yield
        finally:
            os.close(fd)


class Toggle:
    def __init__(self, router, camera, state):
        self.router = router
        self.camera = str(ipaddress.IPv4Address(camera))
        self.state = state
        self.restore_needed = False

    def saved(self):
        data = self.state.load()
        if data is None:
            return None
        if (not isinstance(data, dict) or data.get('version') != 1
                or data.get('router') != self.router.base or data.get('camera') != self.camera
                or data.get('phase') not in ('prepared', 'off', 'on')):
            raise FirewallError('Saved state belongs to another router/camera or unsupported version.')
        try:
            before, after = decode(data['before']), decode(data['off'])
            if not before[2] or not before[2][-1].blocks_camera(self.camera):
                raise ValueError('Missing original camera deny')
            expected = [list(group) for group in before]
            expected[2].pop()
            if after != expected:
                raise ValueError('Invalid disabled policy')
        except (KeyError, ValueError) as exc:
            raise FirewallError('Invalid restore snapshot; inspect the saved state.') from exc
        return data

    def status(self):
        rules = self.router.rules()
        matches = [i for i, rule in enumerate(rules[2]) if rule.blocks_camera(self.camera)]
        return rules, matches

    def off(self, dry_run=False):
        before, matches = self.status()
        saved = self.saved()
        if not matches:
            if saved is not None and before == decode(saved['off']):
                if not dry_run:
                    self.restore_needed = True
                return 'Already OFF; original restore snapshot retained.'
            raise FirewallError('No saved disabled policy or exact camera deny found; refusing to guess.')
        if len(matches) != 1 or matches[0] != len(before[2]) - 1:
            raise FirewallError('OFF requires exactly one terminal, per-camera catch-all deny.')
        if dry_run:
            return f'DRY RUN: would remove only to_ap rule #{matches[0]} for {self.camera}.'
        after = [list(group) for group in before]
        after[2].pop()
        data = dict(version=1, router=self.router.base, camera=self.camera, phase='prepared',
                    before=encode(before), off=encode(after))
        self.state.save(data)  # Must succeed BEFORE opening Internet access.
        if self.router.rules() != before:
            raise FirewallError('Rules changed concurrently; no delete performed. Recheck the router.')
        self.restore_needed = True
        try:
            self.router.delete(matches[0])
            if self.router.rules() != after:
                raise FirewallError('OFF result did not match the saved policy.')
            data['phase'] = 'off'
            self.state.save(data)
        except BaseException as original:
            try:
                self.on()
            except Exception as recovery:
                raise FirewallError('OFF failed and restoration could not be verified. '
                                    'Run on immediately or restore the camera deny in the UI. '
                                    f'Recovery error: {recovery}') from original
            if isinstance(original, (KeyboardInterrupt, SystemExit)):
                raise
            raise FirewallError('OFF failed; camera protection was restored/verified.') from original
        return 'OFF verified: camera Internet access allowed; all other rules retained.'

    def on(self, dry_run=False):
        current, matches = self.status()
        data = self.saved()
        if matches:
            self.restore_needed = False
            if data is not None:
                if current != decode(data['before']):
                    raise FirewallError('Camera deny is present, but other rules differ from the snapshot; review the UI.')
                if not dry_run:
                    data['phase'] = 'on'
                    self.state.save(data)
            return 'Already ON: camera catch-all deny is present (not a full security audit).'
        if data is not None:
            baseline = decode(data['before'])
            if not baseline[2] or not baseline[2][-1].blocks_camera(self.camera):
                raise FirewallError('Saved state has no terminal camera deny; inspect the backup.')
            restore_rule = baseline[2][-1]
        else:
            restore_rule = Rule(0, self.camera, 0, 'any', 0, 0)
        if dry_run:
            return 'DRY RUN: would append the camera catch-all deny; no other rules removed.'
        self.router.add(restore_rule)
        after = self.router.rules()
        expected = [list(group) for group in current]
        expected[2].append(restore_rule)
        if after != expected:
            raise FirewallError('ON could not be verified. Check the final camera deny in the UI.')
        self.restore_needed = False
        if data is not None:
            data['phase'] = 'on'
            self.state.save(data)
            if after != decode(data['before']):
                raise FirewallError('Camera deny restored, but other rules differ from the original snapshot; '
                                    'review the UI. No other rules were overwritten.')
        return 'ON verified: camera catch-all deny restored; no other rules changed.'
