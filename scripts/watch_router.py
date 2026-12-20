#!/usr/bin/env python3
"""Monitor a router's unauthenticated mDNS name on the Linux Docker host.

No application imports or credentials are used. --trust-mdns explicitly authorizes
this logical device name for transport; it does not authenticate mDNS responses.
Run as the deployment user, not in the API container. Monitor mode never writes.
"""

import argparse
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
RESOLVER_TIMEOUT = 5
DOCKER_TIMEOUT = 120
MAX_BYTES = 8192
PRIVATE_NETWORKS = tuple(ipaddress.IPv4Network(net) for net in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
))


class WatchError(Exception):
    """Only fixed, public-safe messages may be supplied by this module."""


def normalize_hostname(value):
    """Accept exactly one ASCII host label under .local, optionally absolute."""
    if not isinstance(value, str) or not value.isascii():
        raise ValueError("Invalid mDNS hostname.")
    value = value.lower()
    if value.endswith("."):
        value = value[:-1]
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.local", value):
        raise ValueError("Invalid mDNS hostname.")
    return value


def private_ipv4(value):
    if not isinstance(value, str):
        raise ValueError("Invalid router address.")
    address = ipaddress.IPv4Address(value)
    if not any(address in network for network in PRIVATE_NETWORKS):
        raise ValueError("Not an RFC1918 IPv4 address.")
    return str(address)


def resolver_output(command):
    """A failed/missing resolver permits fallback; its diagnostics are discarded."""
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=RESOLVER_TIMEOUT, check=False, shell=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode:
        return None
    if len(result.stdout) > MAX_BYTES:
        raise WatchError("Router resolution was rejected.")
    try:
        return result.stdout.decode("ascii")
    except UnicodeError:
        raise WatchError("Router resolution was rejected.") from None


def parse_addresses(output, hostname, avahi=False):
    addresses = set()
    for line in output.splitlines():
        if not line.strip():
            continue
        fields = line.split()
        try:
            if avahi:
                if len(fields) != 2 or normalize_hostname(fields[0]) != hostname:
                    raise ValueError
                address = fields[1]
            else:
                if len(fields) not in (2, 3) or fields[1] not in {"STREAM", "DGRAM", "RAW"}:
                    raise ValueError
                address = fields[0]
            addresses.add(private_ipv4(address))
        except ValueError:
            raise WatchError("Router resolution was rejected.") from None
    if len(addresses) > 1:
        # Never use fallback to conceal ambiguity or an unsafe answer.
        raise WatchError("Router resolution was rejected.")
    return next(iter(addresses), None)


def resolve_ipv4(hostname):
    hostname = normalize_hostname(hostname)
    for command, avahi in ((["getent", "ahostsv4", hostname], False),
                           (["avahi-resolve-host-name", "-4", hostname], True)):
        output = resolver_output(command)
        if output is not None:
            address = parse_addresses(output, hostname, avahi)
            if address is not None:
                return address
    return None


def compose_document(hostname, address):
    return {"services": {
        "api": {"environment": {"ROUTER_MDNS_HOSTNAME": hostname, "ROUTER_MDNS_IPV4": address},
                "extra_hosts": {hostname: address}},
        "media": {"extra_hosts": {hostname: address}},
    }}


def private_directories(root, leaf):
    # Do not follow a discovery/data directory symlink into saved credentials.
    for directory in (root / ".local", root / ".local" / leaf):
        if directory.is_symlink():
            raise OSError("Unsafe discovery directory")
        directory.mkdir(mode=0o700, exist_ok=True)
        if not directory.is_dir():
            raise OSError("Invalid discovery directory")


def read_json(path):
    """Read only our small regular files, never a symlink or an unbounded stream."""
    for parent in (path.parent, path.parent.parent):
        if parent.is_symlink():
            raise OSError("Unsafe discovery directory")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise ValueError("Invalid discovery file")
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Invalid discovery file")
    return json.loads(data)


def atomic_json(root, leaf, filename, document):
    data = (json.dumps(document, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
    if len(data) > MAX_BYTES:
        raise ValueError("Invalid discovery document")
    private_directories(root, leaf)
    directory = root / ".local" / leaf
    fd, temporary = tempfile.mkstemp(prefix=".router-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, directory / filename)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def saved_change(document, hostname):
    if not isinstance(document, dict) or document.get("version") != 1 or document.get("hostname") != hostname:
        return None
    value = document.get("changed_at")
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00", value):
        try:
            datetime.fromisoformat(value)
            return value
        except ValueError:
            pass
    return None


def ensure_camera_settings_applied(root):
    marker = read_json(root / ".local/data/camera-settings-state.json")
    if (not isinstance(marker, dict) or set(marker) != {"version", "pending"}
            or type(marker["version"]) is not int or marker["version"] != 1 or type(marker["pending"]) is not bool):
        raise WatchError("Rebuild the updated API before enabling dynamic routing.")
    if marker["pending"]:
        raise WatchError("Pending camera settings require explicit application; automatic cutover is paused.")



@contextmanager
def apply_lock(root):
    private_directories(root, "router-discovery")
    fd = os.open(root / ".local/router-discovery/watch.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise WatchError("Router watcher lock is invalid.")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise WatchError("Another router watcher is already applying changes.") from None
        yield
    finally:
        os.close(fd)



class RouterWatcher:
    def __init__(self, root, hostname, stale_after=60, apply=False, trust_mdns=False):
        if apply and not trust_mdns:
            raise ValueError("Applying requires explicit mDNS trust.")
        self.root = Path(root).resolve()
        self.hostname = normalize_hostname(hostname)
        self.stale_after = stale_after
        self.apply = apply
        self.override = self.root / ".local/router-discovery/compose.json"
        self.status_file = self.root / ".local/data/router-discovery.json"
        self.initialized = False
        self.mapping = None  # The mapping currently on disk (also used for stop).
        self.last_mapping = None  # Last successfully activated/observed mapping.
        self.changed_at = None
        self.active = False  # Never infer Docker success from an existing file.
        self.stopped = False
        self.last_seen = time.monotonic()
        self.candidate = None
        self.consistent = 0

    def initialize(self):
        if self.initialized:
            return
        if self.apply:
            document = read_json(self.override)
            if document is not None:
                try:
                    environment = document["services"]["api"]["environment"]
                    name = normalize_hostname(environment["ROUTER_MDNS_HOSTNAME"])
                    address = private_ipv4(environment["ROUTER_MDNS_IPV4"])
                    if document != compose_document(name, address):
                        raise ValueError
                except (KeyError, TypeError, ValueError):
                    raise WatchError("Discovery override is invalid.") from None
                self.mapping = self.last_mapping = (name, address)
            state = read_json(self.status_file)
            self.changed_at = saved_change(state, self.hostname)
            if isinstance(state, dict) and state.get("hostname") == self.hostname:
                # A restart must not renew a stale lease or force a healthy pair
                # to restart. An unavailable/error state is recovered via up.
                if (state.get("state") in {"ready", "changed"} and self.mapping
                        == (self.hostname, state.get("observed_ipv4"))):
                    checked = datetime.fromisoformat(state["checked_at"])
                    age = max(0, (datetime.now(timezone.utc) - checked).total_seconds())
                    self.last_seen = time.monotonic() - age
                    self.active = True
                else:
                    self.last_seen = time.monotonic() - self.stale_after
        self.initialized = True

    def docker(self, *arguments, override=None):
        command = ["docker", "compose", "-f", str(self.root / "compose.yaml")]
        if override is not None or self.mapping is not None:
            command.extend(["-f", str(override or self.override)])
        command.extend(arguments)
        try:
            result = subprocess.run(command, cwd=self.root, timeout=DOCKER_TIMEOUT,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    check=False, shell=False)
        except (OSError, subprocess.SubprocessError):
            raise WatchError("Docker Compose operation failed.") from None
        if result.returncode:
            raise WatchError("Docker Compose operation failed.")

    def stop(self):
        if not self.stopped:
            self.active = False
            self.docker("stop", "api", "media")
            self.stopped = True

    def activate(self, desired):
        # Stop with the OLD override before replacing it. On first migration only
        # the base compose file exists, so stop using that file alone.
        ensure_camera_settings_applied(self.root)
        self.stop()
        ensure_camera_settings_applied(self.root)
        if self.mapping == desired:
            self.stopped = False
            self.docker("up", "-d", "api", "media")
        else:
            # compose.json is an applied marker: leave it intact until up has
            # succeeded with the candidate. A partial failure is retried using
            # the same confirmed observation on the next cycle.
            pending = self.override.with_name("pending.json")
            try:
                atomic_json(self.root, "router-discovery", pending.name, compose_document(*desired))
                self.stopped = False
                self.docker("up", "-d", "api", "media", override=pending)
                os.replace(pending, self.override)
                self.mapping = desired
            finally:
                if pending.exists():
                    pending.unlink()
        self.active = True

    def observe(self, address, once):
        now = time.monotonic()
        if address is None:
            self.candidate, self.consistent = None, 0
            if self.apply and now - self.last_seen >= self.stale_after:
                self.stop()
            return "unavailable", "Router name is unavailable."
        self.last_seen = now
        self.consistent = self.consistent + 1 if self.candidate == address else 1
        self.candidate = address
        desired = (self.hostname, address)
        if self.apply and (not self.active or self.mapping != desired):
            if not once and self.consistent < 2:
                return "unavailable", "Waiting for a second consistent observation."
            self.activate(desired)
        changed = self.last_mapping is not None and self.last_mapping != desired
        if self.last_mapping != desired:
            self.changed_at = timestamp()
        self.last_mapping = desired
        if self.apply:
            return "ready", "Router transport mapping is active."
        return ("changed", "Router IPv4 changed.") if changed else ("ready", "Router IPv4 observed.")

    def poll(self, once=False):
        address = None
        checked_at = timestamp()
        try:
            self.initialize()
            try:
                address = resolve_ipv4(self.hostname)
                checked_at = timestamp()
            except WatchError:
                self.candidate, self.consistent = None, 0
                if self.apply and time.monotonic() - self.last_seen >= self.stale_after:
                    self.stop()
                raise
            state, message = self.observe(address, once)
        except WatchError as exc:
            state, message = "error", str(exc)
        except (OSError, ValueError, TypeError, KeyError):
            state, message = "error", "Discovery files could not be accessed."
        document = {"version": 1, "hostname": self.hostname, "state": state,
                    "checked_at": checked_at, "message": message}
        document["expires_at"] = (datetime.fromisoformat(document["checked_at"])
                                  + timedelta(seconds=self.stale_after)).isoformat(timespec="seconds")
        if address is not None:
            document["observed_ipv4"] = address
        if self.changed_at is not None:
            document["changed_at"] = self.changed_at
        if self.apply:
            try:
                atomic_json(self.root, "data", "router-discovery.json", document)
            except (OSError, ValueError):
                document.update(state="error", message="Discovery state could not be published.")
        return document


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hostname", default="esp32-nat-router.local")
    parser.add_argument("--interval", type=int, default=10)
    parser.add_argument("--stale-after", type=int, default=60)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--trust-mdns", action="store_true",
                        help="Authorize the unauthenticated logical mDNS name for transport")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    try:
        args.hostname = normalize_hostname(args.hostname)
    except ValueError:
        parser.error("Use a single ASCII hostname under .local.")
    if not 2 <= args.interval <= 300:
        parser.error("--interval must be between 2 and 300 seconds.")
    if not args.interval <= args.stale_after <= 3600:
        parser.error("--stale-after must be at least --interval and at most 3600 seconds.")
    if args.apply and not args.trust_mdns:
        parser.error("--apply requires --trust-mdns; mDNS is unauthenticated.")
    if os.getuid() == 0:
        parser.error("Run as your regular Linux deployment user, not root.")
    return args


def main(argv=None):
    args = parse_args(argv)
    watcher = RouterWatcher(args.root, args.hostname, args.stale_after, args.apply, args.trust_mdns)
    try:
        with apply_lock(watcher.root) if args.apply else nullcontext():
            while True:
                document = watcher.poll(once=args.once)
                print(json.dumps(document, sort_keys=True), flush=True)
                if args.once:
                    return 0 if document["state"] in {"ready", "changed"} else 1
                time.sleep(args.interval)
    except (WatchError, OSError):
        print(json.dumps({"version": 1, "hostname": args.hostname, "state": "error",
                          "message": "Router watcher could not acquire its private apply lock."}), flush=True)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
