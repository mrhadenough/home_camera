"""Small, fail-closed ONVIF client (stdlib only).

Discovery never moves or stops a camera. ``move`` is synchronous, but refuses
rather than queues concurrent moves. Only bounded continuous pan/tilt is exposed.
A Stop invalidates pending dispatches, including HTTP authentication retries.
Already transmitted commands cannot be recalled: camera-side Timeout, a local
watchdog, and a final Stop provide independent bounds. No network protocol can
promise physical stopping when the camera or network fails.
"""

from __future__ import annotations

import base64
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import http.client
import math
import logging
import re
import secrets
import socket
import threading
import time
from urllib.parse import urlsplit
from urllib.request import parse_http_list, parse_keqv_list
import xml.etree.ElementTree as ET


SOAP = "http://www.w3.org/2003/05/soap-envelope"
TDS = "http://www.onvif.org/ver10/device/wsdl"
TRT = "http://www.onvif.org/ver10/media/wsdl"
TPTZ = "http://www.onvif.org/ver20/ptz/wsdl"
TT = "http://www.onvif.org/ver10/schema"
WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
WSU = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
TOKEN = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0"
SECURITY = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0"
MAX_BODY = 1024 * 1024
# Some Tapo cameras advertise a one-second minimum even for short button steps.
# The server still stops at the requested duration; never accept an unbounded or
# multi-second camera-side fallback when Stop packets cannot get through.
MAX_CAMERA_TIMEOUT = 1.0
logger = logging.getLogger(__name__)


class OnvifUnavailable(RuntimeError):
    """The camera cannot safely satisfy this operation; messages contain no wire data."""


class OnvifAuthRejected(OnvifUnavailable):
    """An authenticated request received an explicit HTTP 401/403 rejection."""



class OnvifBusy(OnvifUnavailable):
    """A move or probe is already in progress; the operation was not queued."""


class OnvifCancelled(OnvifUnavailable):
    """Stop or rediscovery invalidated a movement before dispatch."""


class OnvifDispatchExpired(OnvifUnavailable):
    """The already-started movement's absolute send window expired."""


@dataclass(frozen=True)
class ProbeResult:
    model: str | None
    hardware_version: str | None
    firmware: str | None
    ptz_supported: bool
    ptz_reason: str


@dataclass(frozen=True)
class _Motion:
    path: str
    profile: str
    space: str
    xmin: float
    xmax: float
    ymin: float
    ymax: float
    timeout_min: float
    timeout_max: float


def _child(parent: ET.Element, namespace: str, name: str, value: str | None = None,
           **attributes: str) -> ET.Element:
    element = ET.SubElement(parent, f"{{{namespace}}}{name}", attributes)
    element.text = value
    return element


def _text(parent: ET.Element, namespace: str, name: str) -> str | None:
    value = parent.findtext(f"{{{namespace}}}{name}")
    return value.strip() if value and value.strip() else None


def _path(url: str) -> str:
    """Accept only literal ONVIF service paths; discard discovered authorities."""
    if not isinstance(url, str) or not url or any(c.isspace() for c in url):
        raise ValueError
    if any(c in url for c in "?#\\%"):
        raise ValueError
    parsed = urlsplit(url)
    if parsed.scheme or parsed.netloc:
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError
        if parsed.username is not None or parsed.password is not None:
            raise ValueError
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            raise ValueError
    if not re.fullmatch(r"/onvif/(?:[A-Za-z0-9._~-]+/)*[A-Za-z0-9._~-]+/?", parsed.path):
        raise ValueError
    if any(part in (".", "..") for part in parsed.path.split("/")):
        raise ValueError
    return parsed.path


def _seconds(value: str | None) -> float:
    # Deliberately exclude calendar-dependent years/months and unbounded values.
    match = re.fullmatch(r"PT(?:(\d+(?:\.\d+)?)H)?(?:(\d+(?:\.\d+)?)M)?(?:(\d+(?:\.\d+)?)S)?", value or "")
    if not match or not any(match.groups()):
        raise ValueError
    result = sum(float(v or 0) * scale for v, scale in zip(match.groups(), (3600, 60, 1)))
    if not math.isfinite(result):
        raise ValueError
    return result


class OnvifClient:
    def __init__(self, base_url: str, username: str, password: str, timeout: float = 1.5,
                 *, velocity: float = 1.0):
        try:
            parsed = urlsplit(base_url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise ValueError
            self._device_path = _path(base_url if parsed.path not in ("", "/")
                                      else base_url.rstrip("/") + "/onvif/device_service")
            value = float(timeout)
            if not math.isfinite(value) or value <= 0 or isinstance(timeout, bool):
                raise ValueError
            if (type(velocity) not in (int, float) or not math.isfinite(velocity)
                    or not 0.1 <= velocity <= 1.0):
                raise ValueError
            self._velocity = float(velocity)
            if not isinstance(username, str) or not isinstance(password, str):
                raise ValueError
            self._scheme, self._host, self._port = parsed.scheme, parsed.hostname, parsed.port
            self._timeout = min(value, 1.5)
        except Exception:
            raise ValueError("Invalid ONVIF configuration.") from None
        self._username, self._password = username, password
        self._state_lock = threading.RLock()
        self._move_lock = threading.Lock()
        self._epoch = 0
        self._stop_lock = threading.Lock()
        self._pending_stops = 0
        self._stop_confirmed = True
        self._digest_challenge = ""
        self._digest_key: tuple[str, str, str] | None = None
        self._digest_count = 0
        self._motion: _Motion | None = None
        self._last_motion: _Motion | None = None
        self._unknown = False
        self._stop_failed = False
        self._wake: threading.Event | None = None
        self._clock_offset = 0.0
        self._clock_known = False

    def set_velocity(self, velocity: float) -> None:
        if type(velocity) not in (int, float) or not math.isfinite(velocity) or not 0.1 <= velocity <= 1:
            raise ValueError("Invalid PTZ velocity")
        with self._state_lock:
            self._velocity = float(velocity)


    def _envelope(self, namespace: str, action: str,
                  populate=None) -> bytes:
        envelope = ET.Element(f"{{{SOAP}}}Envelope")
        header = _child(envelope, SOAP, "Header")
        if not (namespace == TDS and action == "GetSystemDateAndTime"):
            security = _child(header, WSSE, "Security", **{f"{{{SOAP}}}mustUnderstand": "true"})
            token = _child(security, WSSE, "UsernameToken")
            nonce = secrets.token_bytes(24)
            now = datetime.now(timezone.utc) + timedelta(seconds=self._clock_offset)
            created = now.isoformat(timespec="milliseconds").replace("+00:00", "Z")
            digest = base64.b64encode(hashlib.sha1(nonce + created.encode() + self._password.encode()).digest()).decode()
            _child(token, WSSE, "Username", self._username)
            _child(token, WSSE, "Password", digest, Type=TOKEN + "#PasswordDigest")
            _child(token, WSSE, "Nonce", base64.b64encode(nonce).decode(), EncodingType=SECURITY + "#Base64Binary")
            _child(token, WSU, "Created", created)
        operation = _child(_child(envelope, SOAP, "Body"), namespace, action)
        if populate:
            populate(operation)
        return ET.tostring(envelope, encoding="utf-8", xml_declaration=True)

    def _digest(self, challenge: str, path: str) -> str:
        """One bounded HTTP Digest retry (auth qop only, no redirects)."""
        if not challenge.lower().startswith("digest ") or len(challenge) > 8192:
            raise ValueError
        fields = parse_keqv_list(parse_http_list(challenge[7:]))
        realm, nonce = fields["realm"], fields["nonce"]
        algorithm = fields.get("algorithm", "MD5").upper()
        name = {"MD5": "md5", "SHA-256": "sha256", "SHA-512-256": "sha512_256"}.get(algorithm.removesuffix("-SESS"))
        if not name or not nonce:
            raise ValueError
        qop = fields.get("qop")
        if qop is not None and "auth" not in [v.strip() for v in qop.split(",")]:
            raise ValueError
        def digest(value):
            return hashlib.new(name, value.encode("utf-8")).hexdigest()
        # A cached nonce must not reuse nc=1 on every command. Increment under
        # the state lock even when a priority Stop authenticates concurrently.
        with self._state_lock:
            key = (realm, nonce, algorithm)
            if key != self._digest_key:
                self._digest_key, self._digest_count = key, 0
            self._digest_count += 1
            if self._digest_count > 0xffffffff:
                raise ValueError
            nc = f"{self._digest_count:08x}"
        cnonce = secrets.token_hex(16)
        ha1 = digest(f"{self._username}:{realm}:{self._password}")
        if algorithm.endswith("-SESS"):
            ha1 = digest(f"{ha1}:{nonce}:{cnonce}")
        ha2 = digest(f"POST:{path}")
        response = digest(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}" if qop is not None
                          else f"{ha1}:{nonce}:{ha2}")
        def quote(value):
            if any(ord(c) < 32 or ord(c) == 127 for c in value):
                raise ValueError
            return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
        values = {"username": self._username, "realm": realm, "nonce": nonce,
                  "uri": path, "response": response, "algorithm": algorithm}
        if "opaque" in fields:
            values["opaque"] = fields["opaque"]
        if qop is not None:
            values.update(qop="auth", nc=nc, cnonce=cnonce)
        elif algorithm.endswith("-SESS"):
            values["cnonce"] = cnonce
        return "Digest " + ", ".join(
            f"{key}={value if key in ('algorithm', 'qop', 'nc') else quote(value)}"
            for key, value in values.items()
        )

    def _exchange(self, path: str, body: bytes, headers: dict[str, str],
                  deadline: float, guard=None) -> tuple[int, str, bytes]:
        """Direct http.client transport: no environment proxies or redirect handler."""
        ready = getattr(self, "network_ready", None)
        if ready is not None and not ready():
            raise OnvifUnavailable("Named router transport is not current.")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise OnvifUnavailable("ONVIF request timed out.")
        factory = http.client.HTTPSConnection if self._scheme == "https" else http.client.HTTPConnection
        connection = factory(self._host, self._port, timeout=remaining)
        # Expiry must be terminal: http.client otherwise reconnects implicitly
        # between header/body writes after close(), while still holding the guard.
        connection.auto_open = 0
        interrupt_socket = None
        def expire():
            # Shutdown interrupts even a peer dribbling headers/body indefinitely.
            try:
                if interrupt_socket is not None:
                    interrupt_socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            finally:
                connection.close()
        timer = threading.Timer(remaining, expire)
        timer.daemon = True
        timer.start()
        try:
            connection.connect()
            if connection.sock is not None:
                # HTTPConnection may clear .sock for Connection: close responses.
                # A duplicate keeps a shutdown handle to interrupt a dribbling body.
                interrupt_socket = connection.sock.dup()
            with guard() if guard else nullcontext() as dispatch_deadline:
                remaining = min(deadline, dispatch_deadline if dispatch_deadline is not None else deadline) - time.monotonic()
                if remaining <= 0:
                    raise OnvifUnavailable("ONVIF request timed out.")
                if connection.sock is not None:
                    connection.sock.settimeout(remaining)
                # The epoch lock covers dispatch, not response waiting. Stop can
                # proceed while a response is stalled, and retries recheck it.
                dispatch_timer = None
                if dispatch_deadline is not None:
                    # request() can perform several writes; enforce one absolute
                    # send deadline, not a fresh socket budget for each write.
                    dispatch_timer = threading.Timer(remaining, expire)
                    dispatch_timer.daemon = True
                    dispatch_timer.start()
                try:
                    connection.request("POST", path, body=body, headers=headers)
                finally:
                    if dispatch_timer is not None:
                        dispatch_timer.cancel()
            # Sending under the movement lock is bounded by the step deadline;
            # only acknowledgement waiting gets the longer transport budget.
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OnvifUnavailable("ONVIF request timed out.")
            if connection.sock is not None:
                connection.sock.settimeout(remaining)
            response = connection.getresponse()
            length = response.getheader("Content-Length")
            if length is not None and (int(length) < 0 or int(length) > MAX_BODY):
                raise ValueError
            if response.getheader("Content-Encoding", "identity").lower() != "identity":
                raise ValueError
            chunks, size = [], 0
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                if connection.sock is not None:
                    connection.sock.settimeout(remaining)
                chunk = response.read(min(65536, MAX_BODY + 1 - size))
                if not chunk:
                    break
                chunks.append(chunk)
                size += len(chunk)
                if size > MAX_BODY:
                    raise ValueError
            if time.monotonic() >= deadline:
                raise TimeoutError
            return response.status, response.getheader("WWW-Authenticate", ""), b"".join(chunks)
        finally:
            timer.cancel()
            connection.close()
            if interrupt_socket is not None:
                interrupt_socket.close()

    def _soap(self, path: str, namespace: str, action: str, populate=None,
              *, timeout: float | None = None, guard=None) -> ET.Element:
        started = time.monotonic()
        failure = "transport"
        try:
            deadline = started + min(self._timeout, timeout if timeout is not None else self._timeout)
            body = self._envelope(namespace, action, populate)
            headers = {"Content-Type": f'application/soap+xml; charset=utf-8; action="{namespace}/{action}"',
                       "Accept": "application/soap+xml", "Connection": "close"}
            # Reuse a challenge learned by read-only discovery. Re-authenticating
            # every step needlessly spends its short dispatch window on a 401.
            with self._state_lock:
                challenge = self._digest_challenge
            if challenge:
                headers["Authorization"] = self._digest(challenge, path)
            status, challenge, content = self._exchange(path, body, headers, deadline, guard)
            if status == 401:
                headers["Authorization"] = self._digest(challenge, path)
                status, _, content = self._exchange(path, body, headers, deadline, guard)
                if status == 200:
                    with self._state_lock:
                        self._digest_challenge = challenge
            if status in {401, 403}:
                raise OnvifAuthRejected("ONVIF authentication rejected.")
            if status != 200:
                failure = f"http_{status}"
                raise ValueError
            failure = "invalid_response"
            text = content.decode("utf-8-sig")
            if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", text, re.IGNORECASE):
                raise ValueError
            root = ET.fromstring(text)
            if root.tag != f"{{{SOAP}}}Envelope":
                raise ValueError
            soap_body = root.find(f"{{{SOAP}}}Body")
            if soap_body is None or len(soap_body) != 1:
                raise ValueError
            result = soap_body[0]
            if result.tag != f"{{{namespace}}}{action}Response":
                raise ValueError
            return result
        except OnvifUnavailable as error:
            category = ("cancelled" if isinstance(error, OnvifCancelled) else
                        "dispatch_timeout" if isinstance(error, OnvifDispatchExpired) else "unavailable")
            logger.warning("ONVIF %s failed (%s, %.0f ms).",
                           action, category, (time.monotonic() - started) * 1000)
            raise
        except Exception as error:
            if isinstance(error, TimeoutError):
                failure = "timeout"
            # Never log exception text, URLs, headers, XML or authentication data.
            logger.warning("ONVIF %s failed (%s, %.0f ms).",
                           action, failure, (time.monotonic() - started) * 1000)
            raise OnvifUnavailable("ONVIF request unavailable.") from None

    def _read_clock(self, timeout: float = 0.75) -> tuple[float, str, bool]:
        """Camera clock offset from this server in seconds, its time zone and summer-time flag."""
        try:
            clock = self._soap(self._device_path, TDS, "GetSystemDateAndTime", timeout=timeout)
            system = clock.find(f"{{{TDS}}}SystemDateAndTime")
            utc = system.find(f"{{{TT}}}UTCDateTime")
            date, clock_time = utc.find(f"{{{TT}}}Date"), utc.find(f"{{{TT}}}Time")
            stamp = datetime(*[int(_text(date, TT, key)) for key in ("Year", "Month", "Day")],
                             *[int(_text(clock_time, TT, key)) for key in ("Hour", "Minute", "Second")],
                             tzinfo=timezone.utc)
            if not 1970 <= stamp.year <= 2100:
                raise ValueError
            zone = system.findtext(f"{{{TT}}}TimeZone/{{{TT}}}TZ") or ""
            zone = zone if re.fullmatch(r"[A-Za-z0-9+:.,/<>_-]{1,64}", zone) else ""
            summer = (system.findtext(f"{{{TT}}}DaylightSavings") or "").strip().lower() in {"true", "1"}
            return stamp.timestamp() - time.time(), zone, summer
        except (ValueError, TypeError, AttributeError):
            raise OnvifUnavailable("Camera clock could not be read.") from None

    def _sync_clock(self, timeout: float = 0.75) -> None:
        # Isolated cameras can have a different clock. Reading never changes it.
        try:
            self._clock_offset, self._clock_known = self._read_clock(timeout)[0], True
        except OnvifUnavailable:
            self._clock_offset, self._clock_known = 0.0, False

    @property
    def clock_error(self) -> float | None:
        """Last observed difference from server time, or None when unknown."""
        return self._clock_offset if self._clock_known else None

    def set_clock(self) -> bool:
        """Set UTC from this server, keep the camera's time zone settings, then read it back."""
        if not self._move_lock.acquire(blocking=False):
            raise OnvifBusy("ONVIF operation already in progress.")
        try:
            offset, zone, summer = self._read_clock()
            self._clock_offset, self._clock_known = offset, True

            def populate(operation):
                now = datetime.now(timezone.utc)
                _child(operation, TDS, "DateTimeType", "Manual")
                _child(operation, TDS, "DaylightSavings", "true" if summer else "false")
                if zone:
                    _child(_child(operation, TDS, "TimeZone"), TT, "TZ", zone)
                value = _child(operation, TDS, "UTCDateTime")
                clock, date = _child(value, TT, "Time"), _child(value, TT, "Date")
                for parent, names in ((clock, ("Hour", "Minute", "Second")), (date, ("Year", "Month", "Day"))):
                    for name in names:
                        _child(parent, TT, name, str(getattr(now, name.lower())))
            self._soap(self._device_path, TDS, "SetSystemDateAndTime", populate)
            # Accepted: sign the next requests with server time even if the read-back fails.
            self._clock_offset = 0.0
            self._clock_offset = self._read_clock()[0]
            return abs(self._clock_offset) <= 5
        finally:
            self._move_lock.release()

    def check_connection(self) -> None:
        """Read-only clock/account check without motor or safety-state changes."""
        self._sync_clock(timeout=0.5)
        self._soap(self._device_path, TDS, "GetDeviceInformation", timeout=1.0)


    def probe(self) -> ProbeResult:
        if not self._move_lock.acquire(blocking=False):
            raise OnvifBusy("ONVIF operation already in progress.")
        try:
            # A failed reprobe must not leave stale motion capabilities usable.
            with self._state_lock:
                self._motion = None
                self._epoch += 1
            self._sync_clock()
            info = self._soap(self._device_path, TDS, "GetDeviceInformation")
            def category(operation):
                _child(operation, TDS, "Category", "All")
            capabilities = self._soap(self._device_path, TDS, "GetCapabilities", category)
            caps = capabilities.find(f"{{{TDS}}}Capabilities")
            if caps is None:
                raise ValueError
            ptz = caps.find(f"{{{TT}}}PTZ")
            motion = None
            reason = "PTZ service is not advertised."
            if ptz is not None:
                path = _path(_text(ptz, TT, "XAddr"))
                media = caps.find(f"{{{TT}}}Media")
                if media is None:
                    raise ValueError
                media_path = _path(_text(media, TT, "XAddr"))
                profiles = self._soap(media_path, TRT, "GetProfiles")
                reason = "No PTZ-enabled media profile is available."
                for profile in profiles.findall(f"{{{TRT}}}Profiles")[:2]:
                    config = profile.find(f"{{{TT}}}PTZConfiguration")
                    if config is None:
                        continue
                    profile_token, config_token = profile.get("token"), config.get("token")
                    if not profile_token or not config_token:
                        raise ValueError
                    def configuration(operation):
                        _child(operation, TPTZ, "ConfigurationToken", config_token)
                    options = self._soap(path, TPTZ, "GetConfigurationOptions", configuration)
                    motion, reason = self._options(options, path, profile_token)
                    if motion is not None:
                        break
            with self._state_lock:
                self._motion = motion
                if motion is not None:
                    self._last_motion = motion
            return ProbeResult(_text(info, TDS, "Model"), _text(info, TDS, "HardwareId"),
                               _text(info, TDS, "FirmwareVersion"), motion is not None, reason)
        except OnvifUnavailable:
            raise
        except Exception:
            raise OnvifUnavailable("ONVIF discovery unavailable.") from None
        finally:
            self._move_lock.release()

    @staticmethod
    def _options(response: ET.Element, path: str, profile: str) -> tuple[_Motion | None, str]:
        options = response.find(f"{{{TPTZ}}}PTZConfigurationOptions")
        if options is None:
            raise ValueError
        timeout = options.find(f"{{{TT}}}PTZTimeout")
        if timeout is None:
            return None, "Bounded PTZ timeout is not advertised."
        lower, upper = _seconds(_text(timeout, TT, "Min")), _seconds(_text(timeout, TT, "Max"))
        if lower > upper:
            raise ValueError
        # Round upward to the precision used on the wire, never below an
        # advertised fractional minimum (or above its maximum after rounding).
        required_timeout = math.ceil(max(lower, 0.25) * 1000) / 1000
        if required_timeout > min(upper, MAX_CAMERA_TIMEOUT):
            return None, "A 250 ms step with a camera fallback timeout of at most 1 s is not supported."
        spaces = options.find(f"{{{TT}}}Spaces")
        if spaces is None:
            return None, "Continuous pan/tilt velocity is not advertised."
        for space in spaces.findall(f"{{{TT}}}ContinuousPanTiltVelocitySpace"):
            uri = _text(space, TT, "URI")
            if not uri:
                raise ValueError
            ranges = []
            for axis in ("XRange", "YRange"):
                bounds = space.find(f"{{{TT}}}{axis}")
                if bounds is None:
                    raise ValueError
                lo, hi = float(_text(bounds, TT, "Min")), float(_text(bounds, TT, "Max"))
                if not math.isfinite(lo) or not math.isfinite(hi) or lo >= hi:
                    raise ValueError
                ranges.extend((lo, hi))
            if ranges[0] < 0 < ranges[1] and ranges[2] < 0 < ranges[3]:
                return _Motion(path, profile, uri, *ranges, lower, upper), "250 ms steps with a camera-side fallback timeout of at most 1 s are supported."
        return None, "Continuous pan/tilt velocity is not supported."

    @contextmanager
    def _movement_guard(self, epoch: int, deadline: float | None = None, begin_dispatch=None):
        with self._state_lock:
            if self._epoch != epoch or self._unknown or self._stop_failed:
                raise OnvifCancelled("Movement cancelled before dispatch.")
            # Connection establishment is bounded by the request timeout, but is
            # not movement. Arm the short motor watchdog immediately before the
            # first write, not before a potentially slow TCP connection.
            if deadline is None:
                deadline = begin_dispatch()
            if time.monotonic() >= deadline:
                raise OnvifDispatchExpired("Movement dispatch deadline elapsed.")
            yield deadline

    def move(self, direction: str, duration_ms: int = 250) -> None:
        if direction not in ("left", "right", "up", "down"):
            raise ValueError("Unsupported movement direction.")
        if type(duration_ms) is not int or not 100 <= duration_ms <= 500:
            raise ValueError("Movement duration must be 100 to 500 milliseconds.")
        if not self._move_lock.acquire(blocking=False):
            raise OnvifBusy("ONVIF operation already in progress.")
        timer = None
        deadline = None
        motion = None
        try:
            duration = duration_ms / 1000
            with self._state_lock:
                motion = self._motion
                if motion is None or self._unknown or self._stop_failed:
                    motion = None
                    raise OnvifUnavailable("Movement unavailable; discovery and a known stopped state are required.")
                camera_timeout = math.ceil(max(duration, motion.timeout_min) * 1000) / 1000
                if camera_timeout > min(motion.timeout_max, MAX_CAMERA_TIMEOUT):
                    motion = None
                    raise OnvifUnavailable("Movement duration is not supported.")
                self._epoch += 1
                epoch = self._epoch
                wake = self._wake = threading.Event()
                speed = self._velocity
            def watchdog():
                try:
                    self._stop(motion, explicit=False, expected_epoch=epoch)
                except OnvifUnavailable:
                    pass
            def begin_dispatch():
                nonlocal timer, deadline
                deadline = time.monotonic() + duration
                timer = threading.Timer(duration, watchdog)
                timer.daemon = True
                timer.start()
                return deadline
            def movement(operation):
                _child(operation, TPTZ, "ProfileToken", motion.profile)
                velocity = _child(operation, TPTZ, "Velocity")
                x = max(-speed, motion.xmin * speed) if direction == "left" else min(speed, motion.xmax * speed) if direction == "right" else 0.0
                y = max(-speed, motion.ymin * speed) if direction == "down" else min(speed, motion.ymax * speed) if direction == "up" else 0.0
                _child(velocity, TT, "PanTilt", x=str(x), y=str(y), space=motion.space)
                # C200C rejects fractional syntax for integral seconds (PT1.000S).
                # Canonicalize without changing the already bounded value.
                _child(operation, TPTZ, "Timeout", f"PT{camera_timeout:g}S")
            # Movement duration bounds dispatch and the independent watchdog,
            # not how long a slow camera may take to acknowledge an issued call.
            self._soap(motion.path, TPTZ, "ContinuousMove", movement, timeout=self._timeout,
                       guard=lambda: self._movement_guard(epoch, deadline, begin_dispatch))
            if deadline is not None:
                wake.wait(max(0.0, deadline - time.monotonic()))
        finally:
            try:
                if timer is not None:
                    timer.cancel()
                    # No old watchdog may issue a Stop after a later move starts.
                    timer.join()
                if motion is not None:
                    self._stop(motion, explicit=False)
                    with self._state_lock:
                        if self._stop_failed:
                            raise OnvifUnavailable("Stop could not be confirmed; movement is inhibited.")
            finally:
                with self._state_lock:
                    self._wake = None
                self._move_lock.release()

    def _stop(self, motion: _Motion, *, explicit: bool,
              expected_epoch: int | None = None) -> None:
        # Invalidate pending movement immediately, even while another Stop is
        # waiting for its acknowledgement. Never serialize Stop behind a move.
        with self._state_lock:
            if expected_epoch is not None and self._epoch != expected_epoch:
                return
            self._epoch += 1
            epoch = self._epoch
            self._pending_stops += 1
            self._unknown = True
            if self._wake is not None:
                self._wake.set()
        def stopping(operation):
            _child(operation, TPTZ, "ProfileToken", motion.profile)
            _child(operation, TPTZ, "PanTilt", "true")
            _child(operation, TPTZ, "Zoom", "false")
        # Serialize only Stops. Otherwise an older watchdog failure can arrive
        # after an explicit recovery and re-latch it, or overload the device.
        with self._stop_lock:
            try:
                with self._state_lock:
                    if expected_epoch is not None and self._epoch != epoch:
                        return  # A newer Stop superseded this queued watchdog.
                try:
                    self._soap(motion.path, TPTZ, "Stop", stopping, timeout=self._timeout)
                except Exception:
                    with self._state_lock:
                        self._stop_confirmed = False
                        self._stop_failed = True
                    raise OnvifUnavailable("Stop could not be confirmed; movement is inhibited.") from None
                with self._state_lock:
                    self._stop_confirmed = True
                    if explicit:
                        self._stop_failed = False
            finally:
                with self._state_lock:
                    self._pending_stops -= 1
                    # A successful reply must not reopen dispatch while another
                    # registered Stop still needs to finish.
                    self._unknown = self._pending_stops > 0 or not self._stop_confirmed

    def stop(self) -> None:
        """Bypass the move lock, invalidate pending moves, and confirm stopping.

        Only an explicit successful Stop clears the failed-Stop safety latch.
        """
        with self._state_lock:
            motion = self._motion or self._last_motion
            if motion is None:
                self._epoch += 1
                raise OnvifUnavailable("Stop unavailable; PTZ discovery is required.")
        self._stop(motion, explicit=True)
