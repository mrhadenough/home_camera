"""ONVIF wire and stop-safety tests with fake HTTP only; never camera hardware."""

import base64
from contextlib import nullcontext
import hashlib
import threading
import time
import xml.etree.ElementTree as ET

import pytest

from camera_console.onvif import (
    MAX_BODY, SOAP, TDS, TPTZ, TRT, TT, WSSE, WSU,
    OnvifBusy, OnvifCancelled, OnvifClient, OnvifDispatchExpired, OnvifUnavailable,
)


def response(namespace, action, content=""):
    return (f'<s:Envelope xmlns:s="{SOAP}" xmlns:tds="{TDS}" xmlns:trt="{TRT}" xmlns:tptz="{TPTZ}" xmlns:tt="{TT}">'
            f'<s:Body><r:{action}Response xmlns:r="{namespace}">{content}</r:{action}Response></s:Body></s:Envelope>').encode()


class FakeHTTP:
    def __init__(self):
        self.calls = []
        self.fail_stop = False
        self.fail_move = False
        self.before_move_guard = None
        self.hold_move = None
        self.move_sent = threading.Event()
        self.stop_seen = threading.Event()
        self.payloads = {
            "GetSystemDateAndTime": ('<tds:SystemDateAndTime><tt:UTCDateTime><tt:Date><tt:Year>2025</tt:Year>'
                '<tt:Month>6</tt:Month><tt:Day>15</tt:Day></tt:Date><tt:Time><tt:Hour>12</tt:Hour>'
                '<tt:Minute>0</tt:Minute><tt:Second>0</tt:Second></tt:Time></tt:UTCDateTime></tds:SystemDateAndTime>'),
            "GetDeviceInformation": '<tds:Model>C200C</tds:Model><tds:HardwareId>V5</tds:HardwareId><tds:FirmwareVersion>fixture</tds:FirmwareVersion>',
            "GetCapabilities": ('<tds:Capabilities><tt:Media><tt:XAddr>http://192.168.4.2:2020/onvif/media_service</tt:XAddr>'
                                '</tt:Media><tt:PTZ><tt:XAddr>http://192.168.4.2:2020/onvif/ptz_service</tt:XAddr></tt:PTZ></tds:Capabilities>'),
            "GetProfiles": '<trt:Profiles token="stream1"><tt:PTZConfiguration token="ptz1"/></trt:Profiles>',
            "GetConfigurationOptions": ('<tptz:PTZConfigurationOptions><tt:PTZTimeout><tt:Min>PT0S</tt:Min><tt:Max>PT1S</tt:Max>'
                '</tt:PTZTimeout><tt:Spaces><tt:ContinuousPanTiltVelocitySpace><tt:URI>http://www.onvif.org/ver10/tptz/PanTiltSpaces/VelocityGenericSpace</tt:URI>'
                '<tt:XRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:XRange>'
                '<tt:YRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:YRange>'
                '</tt:ContinuousPanTiltVelocitySpace></tt:Spaces></tptz:PTZConfigurationOptions>'),
            "ContinuousMove": "", "Stop": "", "SetSystemDateAndTime": "",
        }

    def exchange(self, path, body, headers, deadline, guard=None):
        operation = ET.fromstring(body).find(f"{{{SOAP}}}Body")[0]
        namespace, action = operation.tag[1:].split("}")
        if action == "ContinuousMove" and self.before_move_guard:
            self.before_move_guard()
        with guard() if guard else nullcontext():
            self.calls.append((action, path, body, dict(headers), deadline))
        if action == "ContinuousMove":
            self.move_sent.set()
            if self.hold_move:
                self.hold_move.wait(1)
            if self.fail_move:
                raise OSError("private-password from failed camera move")
        if action == "Stop":
            self.stop_seen.set()
            if self.fail_stop:
                raise OSError("private-password from failed Stop")
        return 200, "", response(namespace, action, self.payloads[action])


@pytest.fixture
def rig(monkeypatch):
    client = OnvifClient("http://router.invalid:2020/onvif/device_service", "user<&", "private-password")
    http = FakeHTTP()
    monkeypatch.setattr(client, "_exchange", http.exchange)
    return client, http


def test_probe_is_read_only_rewrites_nat_paths_and_reads_camera_clock(rig):
    client, http = rig
    result = client.probe()
    assert result.ptz_supported is True and result.model == "C200C"
    assert [call[0] for call in http.calls] == ["GetSystemDateAndTime", "GetDeviceInformation", "GetCapabilities", "GetProfiles", "GetConfigurationOptions"]
    assert http.calls[3][1] == "/onvif/media_service"
    assert http.calls[4][1] == "/onvif/ptz_service"
    assert client._host == "router.invalid" and client._port == 2020
    assert not http.move_sent.is_set() and not http.stop_seen.is_set()
    token = ET.fromstring(http.calls[1][2]).find(f".//{{{WSSE}}}UsernameToken")
    assert token.findtext(f"{{{WSU}}}Created").startswith("2025-06-15")
    assert ET.fromstring(http.calls[0][2]).find(f".//{{{WSSE}}}UsernameToken") is None


def test_ws_security_nonce_digest_and_xml_escaping(rig):
    client, _ = rig
    body = client._envelope(TDS, "GetDeviceInformation")
    token = ET.fromstring(body).find(f".//{{{WSSE}}}UsernameToken")
    assert token.findtext(f"{{{WSSE}}}Username") == "user<&"
    nonce = base64.b64decode(token.findtext(f"{{{WSSE}}}Nonce"))
    created = token.findtext(f"{{{WSU}}}Created").encode()
    expected = base64.b64encode(hashlib.sha1(nonce + created + b"private-password").digest()).decode()
    assert token.findtext(f"{{{WSSE}}}Password") == expected
    assert b"private-password" not in body and b"user&lt;&amp;" in body


@pytest.mark.parametrize("bad", ["http://evil.invalid/admin", "http://user:pass@camera.invalid/onvif/ptz_service",
                                 "http://camera.invalid/onvif/../admin", "http://camera.invalid/onvif/%2e%2e/admin",
                                 "http://camera.invalid/onvif/ptz_service?url=other"])
def test_unsafe_discovered_paths_are_rejected_without_following_destinations(rig, bad):
    client, http = rig
    http.payloads["GetCapabilities"] = http.payloads["GetCapabilities"].replace("http://192.168.4.2:2020/onvif/ptz_service", bad)
    with pytest.raises(OnvifUnavailable):
        client.probe()
    assert client._motion is None
    assert not http.move_sent.is_set()


def test_missing_ptz_and_incompatible_timeouts_do_not_claim_supported(rig):
    client, http = rig
    original = http.payloads["GetCapabilities"]
    http.payloads["GetCapabilities"] = '<tds:Capabilities/>'
    assert client.probe().ptz_supported is False
    http.payloads["GetCapabilities"] = original
    http.payloads["GetConfigurationOptions"] = http.payloads["GetConfigurationOptions"].replace(
        "<tt:Min>PT0S", "<tt:Min>PT1.001S").replace("<tt:Max>PT1S", "<tt:Max>PT600S")
    assert client.probe().ptz_supported is False
    with pytest.raises(OnvifUnavailable):
        client.move("left", 100)
    assert not http.move_sent.is_set()


@pytest.mark.parametrize("direction,axis,sign", [("left", "x", -1), ("right", "x", 1), ("up", "y", 1), ("down", "y", -1)])
def test_moves_default_to_full_velocity_bounded_and_always_stopped(rig, direction, axis, sign):
    client, http = rig
    client.probe()
    client.move(direction, 100)
    moves = [c for c in http.calls if c[0] == "ContinuousMove"]
    assert len(moves) == 1 and http.stop_seen.is_set()
    body = ET.fromstring(moves[0][2])
    velocity = body.find(f".//{{{TT}}}PanTilt")
    assert float(velocity.get(axis)) == sign
    assert float(velocity.get("y" if axis == "x" else "x")) == 0
    assert body.findtext(f".//{{{TPTZ}}}Timeout") == "PT0.1S"
    assert http.calls[-1][0] == "Stop"


@pytest.mark.parametrize("speed", [0.1, 0.3, 0.5, 1.0])
def test_explicit_velocity_profile_keeps_step_and_camera_timeout_bounds(rig, speed):
    client, http = rig
    client = OnvifClient("http://router.invalid:2020/onvif/device_service", "user", "private-password", velocity=speed)
    client._exchange = http.exchange
    http.payloads["GetConfigurationOptions"] = http.payloads["GetConfigurationOptions"].replace("<tt:Min>PT0S", "<tt:Min>PT1S")
    client.probe()
    client.move("left", 100)
    body = ET.fromstring(next(c[2] for c in http.calls if c[0] == "ContinuousMove"))
    velocity = body.find(f".//{{{TT}}}PanTilt")
    assert float(velocity.get("x")) == -speed and float(velocity.get("y")) == 0
    assert body.findtext(f".//{{{TPTZ}}}Timeout") == "PT1S"
    assert http.calls[-1][0] == "Stop"


@pytest.mark.parametrize("speed", [0, -0.3, 0.099, 1.001, float("nan"), float("inf"), True, "0.5", None])
def test_invalid_velocity_profiles_fail_before_any_network_request(speed):
    with pytest.raises(ValueError, match="Invalid ONVIF configuration"):
        OnvifClient("http://router.invalid:2020/onvif/device_service", "user", "private-password", velocity=speed)



def test_slow_connect_does_not_spend_motor_duration_before_first_dispatch(rig):
    client, http = rig
    client.probe()
    dispatched_at, stopped_at = [], []
    http.before_move_guard = lambda: time.sleep(0.44)  # Operator's observed failure latency.
    exchange = http.exchange
    def timed(path, body, headers, deadline, guard=None):
        action = ET.fromstring(body).find(f"{{{SOAP}}}Body")[0].tag
        result = exchange(path, body, headers, deadline, guard)
        (dispatched_at if action.endswith("ContinuousMove") else stopped_at).append(time.monotonic())
        return result
    client._exchange = timed
    started = time.monotonic()
    client.move("left", 250)
    assert dispatched_at[0] - started >= 0.4
    assert 0.15 <= stopped_at[0] - dispatched_at[0] < 0.7
    assert len([c for c in http.calls if c[0] == "ContinuousMove"]) == 1
    assert not client._stop_failed and not client._unknown


def test_stop_during_connection_prevents_any_late_movement(rig):
    client, http = rig
    client.probe()
    def connect():
        client.stop()
        time.sleep(0.3)
    http.before_move_guard = connect
    with pytest.raises(OnvifCancelled):
        client.move("left", 250)
    assert not http.move_sent.is_set()
    assert http.stop_seen.is_set()


def test_discovery_digest_is_reused_before_movement_dispatch(rig, monkeypatch):
    client, http = rig
    challenges = []
    def challenged(path, body, headers, deadline, guard=None):
        if "Authorization" not in headers:
            challenges.append(path)
            with guard() if guard else nullcontext():
                pass
            return 401, 'Digest realm="camera", nonce="test-nonce", qop="auth", algorithm=MD5', b""
        return http.exchange(path, body, headers, deadline, guard)
    monkeypatch.setattr(client, "_exchange", challenged)
    client.probe()
    client.move("left", 100)
    assert len(challenges) == 1  # Read-only discovery, not every move and Stop.
    assert all("Authorization" in c[3] for c in http.calls)
    assert all("private-password" not in c[3]["Authorization"] for c in http.calls)


def test_cached_digest_nonce_count_increments_and_resets_only_for_a_new_challenge(rig):
    client, _ = rig
    challenge = 'Digest realm="camera", nonce="test-nonce", qop="auth", algorithm=MD5'
    first = client._digest(challenge, "/onvif/device_service")
    second = client._digest(challenge, "/onvif/ptz_service")
    third = client._digest(challenge, "/onvif/ptz_service")
    assert "nc=00000001" in first and "nc=00000002" in second and "nc=00000003" in third
    assert "nc=00000001" in client._digest(challenge.replace("test-nonce", "new-nonce"), "/onvif/ptz_service")
    assert all("private-password" not in value for value in (first, second, third))



def test_expired_digest_retry_cannot_dispatch_after_stop(rig, monkeypatch):
    client, http = rig
    client.probe()
    client._digest_challenge = 'Digest realm="camera", nonce="old", qop="auth"'
    def challenged(path, body, headers, deadline, guard=None):
        action = ET.fromstring(body).find(f"{{{SOAP}}}Body")[0].tag
        if action.endswith("ContinuousMove"):
            # Authentication refused the first packet; do not model it as applied.
            with guard():
                pass
            client.stop()
            return 401, 'Digest realm="camera", nonce="new", qop="auth"', b""
        return http.exchange(path, body, headers, deadline, guard)
    monkeypatch.setattr(client, "_exchange", challenged)
    with pytest.raises(OnvifCancelled):
        client.move("left", 100)
    assert not http.move_sent.is_set()



def test_ambiguous_move_failure_still_sends_stop_without_retrying_move(rig):
    client, http = rig
    client.probe()
    http.fail_move = True
    with pytest.raises(OnvifUnavailable):
        client.move("left", 100)
    assert [c[0] for c in http.calls].count("ContinuousMove") == 1
    assert http.calls[-1][0] == "Stop"


def test_overlapping_stops_serialize_and_explicit_recovery_cannot_be_undone_by_old_failure(rig, monkeypatch):
    client, http = rig
    client.probe()
    entered, release = threading.Event(), threading.Event()
    calls, errors = [], []
    exchange = http.exchange
    def stops(path, body, headers, deadline, guard=None):
        if b"Stop" in body:
            calls.append(threading.current_thread().name)
            if len(calls) == 1:
                entered.set()
                assert release.wait(1)
                raise TimeoutError("old watchdog acknowledgement lost")
        return exchange(path, body, headers, deadline, guard)
    monkeypatch.setattr(client, "_exchange", stops)
    def automatic():
        try:
            client._stop(client._motion, explicit=False)
        except OnvifUnavailable as error:
            errors.append(error)
    automatic_stop = threading.Thread(target=automatic, name="watchdog")
    explicit_stop = threading.Thread(target=client.stop, name="explicit")
    automatic_stop.start()
    assert entered.wait(1)
    explicit_stop.start()
    try:
        until = time.monotonic() + 1
        while client._pending_stops < 2 and time.monotonic() < until:
            time.sleep(0.001)
        assert client._pending_stops == 2
        assert calls == ["watchdog"]
        with pytest.raises(OnvifUnavailable):
            client.move("left", 100)
    finally:
        release.set()
        automatic_stop.join(2)
        explicit_stop.join(2)
    assert not automatic_stop.is_alive() and not explicit_stop.is_alive()
    assert len(errors) == 1 and calls == ["watchdog", "explicit"]
    assert client._pending_stops == 0
    assert not client._unknown and not client._stop_failed


def test_queued_final_stop_does_not_discard_successful_explicit_recovery(rig, monkeypatch):
    client, http = rig
    client.probe()
    client._stop_failed = True
    entered, release = threading.Event(), threading.Event()
    exchange = http.exchange
    calls = []
    def stops(path, body, headers, deadline, guard=None):
        calls.append(threading.current_thread().name)
        if len(calls) == 1:
            entered.set()
            assert release.wait(1)
        return exchange(path, body, headers, deadline, guard)
    monkeypatch.setattr(client, "_exchange", stops)
    explicit_stop = threading.Thread(target=client.stop, name="explicit")
    final_stop = threading.Thread(target=lambda: client._stop(client._motion, explicit=False), name="final")
    explicit_stop.start()
    assert entered.wait(1)
    final_stop.start()
    try:
        until = time.monotonic() + 1
        while client._pending_stops < 2 and time.monotonic() < until:
            time.sleep(0.001)
        assert client._pending_stops == 2 and client._unknown
    finally:
        release.set()
        explicit_stop.join(2)
        final_stop.join(2)
    assert calls == ["explicit", "final"]
    assert not explicit_stop.is_alive() and not final_stop.is_alive()
    assert not client._stop_failed and not client._unknown



@pytest.mark.parametrize("camera_minimum", ["PT0S", "PT1S"])
def test_failed_stop_inhibits_movement_until_explicit_successful_stop(rig, camera_minimum):
    client, http = rig
    http.payloads["GetConfigurationOptions"] = http.payloads["GetConfigurationOptions"].replace("<tt:Min>PT0S", f"<tt:Min>{camera_minimum}")
    client.probe()
    http.fail_stop = True
    with pytest.raises(OnvifUnavailable):
        client.move("left", 100)
    before = len([c for c in http.calls if c[0] == "ContinuousMove"])
    http.fail_stop = False
    with pytest.raises(OnvifUnavailable):
        client.move("right", 100)
    assert len([c for c in http.calls if c[0] == "ContinuousMove"]) == before
    client.stop()
    client.move("right", 100)


@pytest.mark.parametrize("camera_minimum", ["PT0S", "PT1S"])
def test_stop_invalidates_a_move_that_has_not_yet_been_dispatched(rig, camera_minimum):
    client, http = rig
    http.payloads["GetConfigurationOptions"] = http.payloads["GetConfigurationOptions"].replace("<tt:Min>PT0S", f"<tt:Min>{camera_minimum}")
    client.probe()
    http.before_move_guard = client.stop
    with pytest.raises(OnvifUnavailable):
        client.move("left", 100)
    assert not http.move_sent.is_set()
    assert http.stop_seen.is_set()


@pytest.mark.parametrize("camera_minimum", ["PT0S", "PT1S"])
def test_watchdog_stops_while_move_response_is_blocked_and_rejects_queued_moves(rig, camera_minimum):
    client, http = rig
    http.payloads["GetConfigurationOptions"] = http.payloads["GetConfigurationOptions"].replace("<tt:Min>PT0S", f"<tt:Min>{camera_minimum}")
    client.probe()
    http.hold_move = threading.Event()
    errors = []

    def move():
        try:
            client.move("left", 100)
        except OnvifUnavailable as error:
            errors.append(error)

    thread = threading.Thread(target=move)
    thread.start()
    try:
        assert http.move_sent.wait(0.5)
        with pytest.raises(OnvifBusy):
            client.move("right", 100)
        assert http.stop_seen.wait(0.5)  # Independent watchdog, before the held response.
        client.stop()  # Explicit Stop bypasses the held movement lock too.
    finally:
        http.hold_move.set()
        thread.join(timeout=2)
    assert not thread.is_alive()
    assert len([c for c in http.calls if c[0] == "ContinuousMove"]) == 1


@pytest.mark.parametrize("direction,duration", [("reboot", 100), ("left", True), ("left", 99), ("left", 501)])
def test_invalid_commands_never_reach_transport(rig, direction, duration):
    client, http = rig
    with pytest.raises(ValueError):
        client.move(direction, duration)
    assert http.calls == []


@pytest.mark.parametrize("content,status", [(b'<!DOCTYPE x [<!ENTITY x "private-password">]><x/>', 200),
                                           (b'<bad>private-password</bad>', 200), (b'private-password', 302),
                                           (b'private-password', 500)])
def test_untrusted_xml_redirects_and_faults_are_generic(rig, monkeypatch, content, status):
    client, _ = rig
    monkeypatch.setattr(client, "_exchange", lambda *a, **k: (status, "", content))
    with pytest.raises(OnvifUnavailable) as error:
        client.probe()
    assert "private-password" not in str(error.value)
    assert client._motion is None


@pytest.mark.parametrize("status,content,category", [
    (500, b"private-password", "http_500"),
    (200, b"private-password", "invalid_response"),
])
def test_failure_logs_identify_operation_without_wire_data(rig, monkeypatch, caplog, status, content, category):
    client, _ = rig
    monkeypatch.setattr(client, "_exchange", lambda *a, **k: (status, "", content))
    with pytest.raises(OnvifUnavailable):
        client._soap("/onvif/ptz_service", TPTZ, "ContinuousMove")
    assert f"ONVIF ContinuousMove failed ({category}," in caplog.text
    assert "private-password" not in caplog.text
    assert "router.invalid" not in caplog.text


@pytest.mark.parametrize("error,category", [
    (TimeoutError("private-password"), "timeout"),
    (OSError("private-password"), "transport"),
    (OnvifUnavailable("private-password"), "unavailable"),
    (OnvifCancelled("private-password"), "cancelled"),
    (OnvifDispatchExpired("private-password"), "dispatch_timeout"),
])
def test_stop_failure_logs_are_safe_and_categorized(rig, monkeypatch, caplog, error, category):
    client, _ = rig
    def fail(*args, **kwargs):
        raise error
    monkeypatch.setattr(client, "_exchange", fail)
    with pytest.raises(OnvifUnavailable):
        client._soap("/onvif/ptz_service", TPTZ, "Stop")
    assert f"ONVIF Stop failed ({category}," in caplog.text
    assert "private-password" not in caplog.text
    assert "router.invalid" not in caplog.text


def test_http_digest_retries_once_without_plaintext_password(rig, monkeypatch):
    client, http = rig
    calls = []

    def challenged(path, body, headers, deadline, guard=None):
        calls.append(dict(headers))
        if "Authorization" not in headers:
            return 401, 'Digest realm="camera", nonce="test-nonce", qop="auth", algorithm=MD5', b""
        return http.exchange(path, body, headers, deadline, guard)

    monkeypatch.setattr(client, "_exchange", challenged)
    client._soap("/onvif/device_service", TDS, "GetDeviceInformation")
    assert len(calls) == 2 and calls[1]["Authorization"].startswith("Digest ")
    assert "private-password" not in calls[1]["Authorization"]


def test_real_transport_enforces_body_limit_and_fixed_origin_without_proxies(monkeypatch):
    calls = []

    class Connection:
        sock = None
        def __init__(self, host, port, timeout): calls.append((host, port, timeout))
        def connect(self): pass
        def request(self, method, path, body, headers): calls.append((method, path))
        def getresponse(self): return self
        def getheader(self, name, default=None): return str(MAX_BODY + 1) if name == "Content-Length" else default
        def read(self, size): pytest.fail("must reject declared oversize without reading")
        def close(self): pass

    monkeypatch.setattr("camera_console.onvif.http.client.HTTPConnection", Connection)
    monkeypatch.setenv("HTTP_PROXY", "http://not-a-real-proxy.invalid")
    client = OnvifClient("http://router.invalid:2020/onvif/device_service", "user", "password")
    with pytest.raises(OnvifUnavailable):
        client.probe()
    assert calls[0][0:2] == ("router.invalid", 2020)
    assert all("proxy" not in str(call) for call in calls)


def test_failed_rediscovery_keeps_emergency_stop_target(rig, monkeypatch):
    client, http = rig
    client.probe()
    exchange = http.exchange

    def fail_probe(path, body, headers, deadline, guard=None):
        if b"GetCapabilities" in body:
            raise OSError("temporary discovery failure")
        return exchange(path, body, headers, deadline, guard)

    monkeypatch.setattr(client, "_exchange", fail_probe)
    with pytest.raises(OnvifUnavailable):
        client.probe()
    assert client._motion is None
    client.stop()
    assert http.calls[-1][0] == "Stop"


@pytest.mark.parametrize("minimum,maximum,supported", [
    ("PT0.4S", "PT0.5S", True), ("PT0.1S", "PT0.2S", False),
    ("PT0.25S", "PT0.25S", True), ("PT1S", "PT600S", True),
    ("PT1.001S", "PT600S", False), ("PT0S", "PT600S", True),
    ("PT0.2501S", "PT0.2502S", False), ("PT0.2501S", "PT0.251S", True),
])
def test_discovery_only_enables_short_steps_with_at_most_one_second_camera_fallback(rig, minimum, maximum, supported):
    client, http = rig
    options = http.payloads["GetConfigurationOptions"]
    options = options.replace("<tt:Min>PT0S", f"<tt:Min>{minimum}").replace("<tt:Max>PT1S", f"<tt:Max>{maximum}")
    http.payloads["GetConfigurationOptions"] = options
    assert client.probe().ptz_supported is supported
    if supported:
        client.move("left")
        assert http.stop_seen.is_set()
        move = next(call for call in http.calls if call[0] == "ContinuousMove")
        wire_timeout = float(ET.fromstring(move[2]).findtext(f".//{{{TPTZ}}}Timeout")[2:-1])
        assert float(minimum[2:-1]) <= wire_timeout <= min(float(maximum[2:-1]), 1.0)



def test_real_c200c_timeout_range_uses_one_second_fallback_but_stops_at_250ms(rig):
    client, http = rig
    http.payloads["GetConfigurationOptions"] = http.payloads["GetConfigurationOptions"].replace(
        "<tt:Min>PT0S", "<tt:Min>PT1S").replace("<tt:Max>PT1S", "<tt:Max>PT600S")
    assert client.probe().ptz_supported
    stopped_at = []
    exchange = http.exchange
    def timed_exchange(path, body, headers, deadline, guard=None):
        if b"ContinuousMove" in body:
            assert 0.25 < deadline - time.monotonic() <= client._timeout
        if ET.fromstring(body).find(f"{{{SOAP}}}Body")[0].tag == f"{{{TPTZ}}}Stop":
            stopped_at.append(time.monotonic())
        return exchange(path, body, headers, deadline, guard)
    client._exchange = timed_exchange
    started = time.monotonic()
    client.move("left", 250)
    body = ET.fromstring(next(call[2] for call in http.calls if call[0] == "ContinuousMove"))
    assert body.findtext(f".//{{{TPTZ}}}Timeout") == "PT1S"
    assert stopped_at and 0.15 <= stopped_at[0] - started < 0.8
    assert http.calls[-1][0] == "Stop"


def test_slow_stop_acknowledgement_does_not_extend_requested_movement(rig):
    client, http = rig
    http.payloads["GetConfigurationOptions"] = http.payloads["GetConfigurationOptions"].replace("<tt:Min>PT0S", "<tt:Min>PT1S")
    assert client.probe().ptz_supported
    exchange = http.exchange
    stop_times = []
    def slow_stop(path, body, headers, deadline, guard=None):
        action = ET.fromstring(body).find(f"{{{SOAP}}}Body")[0].tag
        if action == f"{{{TPTZ}}}Stop":
            stop_times.append(time.monotonic())
            assert deadline - time.monotonic() > 1.0
            if len(stop_times) == 1:
                time.sleep(0.55)  # ESP32 acknowledgement may exceed the old 500ms limit.
        return exchange(path, body, headers, deadline, guard)
    client._exchange = slow_stop
    started = time.monotonic()
    client.move("left", 250)
    assert stop_times and 0.15 <= stop_times[0] - started < 0.5
    assert http.calls[-1][0] == "Stop"
    assert not client._stop_failed



def test_transport_bounds_locked_send_by_step_but_allows_longer_acknowledgement(monkeypatch):
    budgets = {}
    body = response(TPTZ, "ContinuousMove")
    class Socket:
        timeout = None
        def dup(self): return self
        def settimeout(self, value): self.timeout = value
        def shutdown(self, direction): pass
        def close(self): pass
    class Connection:
        status = 200
        def __init__(self, *args, **kwargs):
            self.sock = Socket()
            self.sent_response = False
        def connect(self): pass
        def request(self, *args, **kwargs): budgets["send"] = self.sock.timeout
        def getresponse(self):
            budgets["ack"] = self.sock.timeout
            return self
        def getheader(self, name, default=None): return str(len(body)) if name == "Content-Length" else default
        def read(self, size):
            if self.sent_response: return b""
            self.sent_response = True
            return body
        def close(self): pass
    monkeypatch.setattr("camera_console.onvif.http.client.HTTPConnection", Connection)
    client = OnvifClient("http://camera.invalid:2020/onvif/device_service", "user", "password")
    deadline = time.monotonic() + 0.25
    client._soap("/onvif/ptz_service", TPTZ, "ContinuousMove", timeout=client._timeout,
                 guard=lambda: client._movement_guard(0, deadline))
    assert 0 < budgets["send"] <= 0.25
    assert 1.0 < budgets["ack"] <= client._timeout



def test_stalled_send_is_interrupted_before_it_can_block_stop_for_ack_timeout(monkeypatch):
    interrupted = threading.Event()
    stop_acquired = threading.Event()
    class Socket:
        def dup(self): return self
        def settimeout(self, value): pass
        def shutdown(self, direction): interrupted.set()
        def close(self): pass
    class Connection:
        def __init__(self, *args, **kwargs): self.sock = Socket()
        def connect(self): pass
        def request(self, *args, **kwargs):
            assert interrupted.wait(0.5), "a stalled send must not hold the movement lock for 1.5 seconds"
            raise OSError("send interrupted at step deadline")
        def close(self): pass
    monkeypatch.setattr("camera_console.onvif.http.client.HTTPConnection", Connection)
    client = OnvifClient("http://camera.invalid:2020/onvif/device_service", "user", "password")
    def watchdog():
        with client._state_lock:
            stop_acquired.set()
    stop_timer = threading.Timer(0.1, watchdog)
    stop_timer.start()
    started = time.monotonic()
    try:
        with pytest.raises(OnvifUnavailable):
            client._soap("/onvif/ptz_service", TPTZ, "ContinuousMove", timeout=client._timeout,
                         guard=lambda: client._movement_guard(0, started + 0.1))
        assert interrupted.is_set() and stop_acquired.wait(0.3)
        assert time.monotonic() - started < 0.5
    finally:
        stop_timer.cancel()
        stop_timer.join(1)



def test_expiry_between_real_http_header_and_body_writes_never_reconnects(monkeypatch):
    from http.client import HTTPConnection
    interrupted, closed = threading.Event(), threading.Event()
    connections = []
    class Socket:
        def dup(self): return self
        def settimeout(self, value): pass
        def shutdown(self, direction): interrupted.set()
        def close(self): closed.set()
        def sendall(self, value):
            assert interrupted.wait(0.5)
            assert closed.wait(0.5)  # Simulate the header write completing after expiry closes .sock.
    class Connection(HTTPConnection):
        def connect(self):
            connections.append(True)
            assert len(connections) == 1, "expired dispatch must never reopen between header/body sends"
            self.sock = Socket()
    monkeypatch.setattr("camera_console.onvif.http.client.HTTPConnection", Connection)
    client = OnvifClient("http://camera.invalid:2020/onvif/device_service", "user", "password")
    deadline = time.monotonic() + 0.1
    with pytest.raises(OnvifUnavailable):
        client._soap("/onvif/ptz_service", TPTZ, "ContinuousMove", timeout=client._timeout,
                     guard=lambda: client._movement_guard(0, deadline))
    assert interrupted.is_set() and closed.is_set()
    assert len(connections) == 1



def test_connection_close_dribbling_body_is_interrupted_by_absolute_deadline(monkeypatch):
    interrupted = threading.Event()

    class Handle:
        def dup(self): return Handle()
        def settimeout(self, timeout): pass
        def shutdown(self, direction): interrupted.set()
        def close(self): pass

    class Connection:
        def __init__(self, *args, **kwargs): self.sock = Handle()
        def connect(self): pass
        def request(self, *args, **kwargs): pass
        def getresponse(self):
            self.sock = None  # http.client does this for Connection: close.
            return self
        def getheader(self, name, default=None): return default
        def read(self, size):
            assert interrupted.wait(0.5), "absolute timeout must interrupt a dribbling body"
            raise OSError("interrupted")
        def close(self): pass

    monkeypatch.setattr("camera_console.onvif.http.client.HTTPConnection", Connection)
    client = OnvifClient("http://router.invalid:2020/onvif/device_service", "user", "password")
    started = time.monotonic()
    with pytest.raises(OnvifUnavailable):
        client._soap("/onvif/ptz_service", TPTZ, "Stop", timeout=0.1)
    assert interrupted.is_set() and time.monotonic() - started < 0.5
