"""Read-only discovery, including NAT aliases, arbitrary forwarded ports and RTSP diagnostics."""

from html import escape
import socket
import threading

import pytest

from camera_console import discovery
from camera_console.discovery import DiscoveryError, camera_from_mappings, discover_camera, port_reachable, probe_rtsp
from camera_console.router_firewall import Page, FirewallError


def mappings(forwards, clients=None):
    clients = clients or [["58:D8:12:26:A5:DD", "192.168.4.2", "C200C"]]
    def table(rows):
        return '<table class="data-table">' + ''.join(
            '<tr>' + ''.join(f'<td>{escape(str(cell))}</td>' for cell in row) + '</tr>' for row in rows) + '</table>'
    return Page.parse(table([["MAC Address", "IP Address", "Device Name"], *clients]) + table([
        ["Interface", "Protocol", "Ext. Port", "Internal IP", "Int. Port", "Action"], *forwards]))


def test_resolves_real_router_shape_and_does_not_invent_onvif_mapping():
    result = camera_from_mappings(mappings([["STA", "TCP", 8554, "C200C", 554]]), "http://192.168.1.46")
    assert result.camera_ipv4 == "192.168.4.2"
    assert result.rtsp_url == "rtsp://192.168.1.46:8554/stream1"
    assert result.onvif_url == ""


def test_custom_forwarded_ports_and_administration_port_are_distinct():
    page = mappings([["STA", "TCP", 9554, "192.168.4.2", 554],
                     ["STA", "TCP", 9020, "C200C", 2020],
                     ["STA", "TCP", 2020, "192.168.4.3", 2020],
                     ["VPN", "TCP", 554, "C200C", 554],
                     ["STA", "UDP", 8554, "C200C", 554]])
    result = camera_from_mappings(page, "http://router.local:8080")
    assert result.rtsp_url == "rtsp://router.local:9554/stream1"
    assert result.onvif_url == "http://router.local:9020/onvif/device_service"


def test_multiple_cameras_require_selection():
    page = mappings([["STA", "TCP", 8554, "192.168.4.2", 554], ["STA", "TCP", 8555, "192.168.4.3", 554]])
    with pytest.raises(DiscoveryError, match="Multiple RTSP"):
        camera_from_mappings(page, "router.local")
    assert camera_from_mappings(page, "router.local", "192.168.4.3").rtsp_url == "rtsp://router.local:8555/stream1"


def test_ambiguous_alias_is_not_guessed():
    page = mappings([["STA", "TCP", 8554, "C200C", 554]], [
        ["58:D8:12:26:A5:DD", "192.168.4.2", "C200C"], ["58:D8:12:26:A5:DE", "192.168.4.3", "C200C"]])
    with pytest.raises(DiscoveryError, match="Ambiguous"):
        camera_from_mappings(page, "router.local")


@pytest.mark.parametrize("row", [
    ["STA", "TCP", 99999, "C200C", 554], ["STA", "TCP", 8554, "unknown", 554],
    ["STA", "TCP", "bad", "C200C", 554],
])
def test_malformed_mapping_rejected(row):
    with pytest.raises(DiscoveryError, match="malformed"):
        camera_from_mappings(mappings([row]), "router.local")


def test_missing_mapping_and_unsupported_or_login_page():
    with pytest.raises(DiscoveryError, match="No camera RTSP"):
        camera_from_mappings(mappings([]), "router.local")
    with pytest.raises(DiscoveryError, match="Unsupported"):
        camera_from_mappings(Page.parse("<html>unknown</html>"), "router.local")
    with pytest.raises(DiscoveryError, match="login required"):
        camera_from_mappings(Page.parse('<input name="login_password">'), "router.local")


@pytest.mark.parametrize("origin", ["http://user:secret@router.local", "http://router.local/admin", "http://router.local:99999"])
def test_unsafe_router_origins_rejected(origin):
    with pytest.raises(DiscoveryError):
        camera_from_mappings(mappings([]), origin)


def test_discover_only_reads_mappings_and_redacts_transport_failures(monkeypatch):
    calls = []
    class Router:
        def __init__(self, base, password, timeout):
            assert (base, password, timeout) == ("http://router.local", "private", 3)
        def page(self, path):
            calls.append(path)
            return mappings([["STA", "TCP", 8554, "C200C", 554]])
    monkeypatch.setattr(discovery, "Router", Router)
    assert discover_camera("http://router.local", router_password="private").camera_ipv4 == "192.168.4.2"
    assert calls == ["/mappings"]
    def fail(*a):
        raise FirewallError("private password in raw upstream error")
    monkeypatch.setattr(Router, "page", fail)
    with pytest.raises(DiscoveryError) as error:
        discover_camera("http://router.local", router_password="private")
    assert "private password in raw" not in str(error.value)


@pytest.mark.parametrize(("response", "expected"), [
    (b"RTSP/1.0 401 Unauthorized\r\nCSeq: 1\r\n\r\n", "authentication_required"),
    (b"RTSP/1.0 200 OK\r\nCSeq: 1\r\n\r\n", "description_available"),
    (b"RTSP/1.0 404 Not Found\r\n\r\n", "unexpected_response"),
    (b"HTTP/1.1 200 OK\r\n\r\n", "unexpected_response"),
    (b"RTSP/1.0 200 OK\r\n", "unexpected_response"),
    (b"a" * 17000, "unexpected_response"),
])
def test_probe_uses_bounded_describe_only_on_real_loopback_socket(response, expected):
    requests = []
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(3)
        port = listener.getsockname()[1]
        def serve():
            with listener.accept()[0] as client:
                client.settimeout(3)
                requests.append(client.recv(4096))
                client.sendall(response)
        thread = threading.Thread(target=serve)
        thread.start()
        try:
            assert probe_rtsp(f"rtsp://127.0.0.1:{port}/stream1") == expected
        finally:
            thread.join(4)
        assert not thread.is_alive()
    assert len(requests) == 1
    assert requests[0].startswith(b"DESCRIBE ")
    assert b"Authorization" not in requests[0] and b"PLAY" not in requests[0]


def test_unreachable_and_timeout_are_not_authentication(monkeypatch):
    def refused(*a, **kw):
        raise ConnectionRefusedError
    monkeypatch.setattr(socket, "create_connection", refused)
    assert probe_rtsp("rtsp://router.local:8554/stream1") == "unreachable"
    assert port_reachable("http://router.local:2020/onvif/device_service") is False


@pytest.mark.parametrize("url", ["rtsp://user:private@camera/stream1", "rtsp://camera/stream1\r\nPLAY /", "http://camera/stream1"])
def test_probe_does_not_send_credentials_or_injected_requests(url, monkeypatch):
    monkeypatch.setattr(socket, "create_connection", lambda *a, **kw: pytest.fail("must reject before connecting"))
    with pytest.raises(DiscoveryError):
        probe_rtsp(url)


def test_event_port_mapping_is_resolved_for_same_camera_only():
    page = mappings([["STA", "TCP", 8554, "C200C", 554],
                     ["STA", "TCP", 9024, "C200C", 1024],
                     ["STA", "TCP", 1024, "192.168.4.3", 1024]])
    assert camera_from_mappings(page, "http://router.local:8080").events_origin == "http://router.local:9024"
    with pytest.raises(DiscoveryError, match="Multiple event"):
        camera_from_mappings(mappings([["STA", "TCP", 8554, "C200C", 554],
                                      ["STA", "TCP", 1024, "C200C", 1024],
                                      ["STA", "TCP", 9024, "C200C", 1024]]), "http://router.local")


@pytest.mark.parametrize("network", ["0.0.0.0/0", "192.168.0.0/16", "192.168.1.3/24", "8.8.8.0/24",
                                      "127.0.0.0/24", "169.254.1.0/24", "224.0.0.0/24", "192.0.2.0/24", "::1/128", "bad"])
def test_scan_rejects_nonlocal_or_large_ranges_before_network_io(network, monkeypatch):
    monkeypatch.setattr(discovery, "_router_candidate", lambda *a: pytest.fail("must validate before probing"))
    with pytest.raises(DiscoveryError):
        discovery.scan_routers(network)


def test_scan_is_explicit_bounded_and_never_uses_saved_passwords(monkeypatch):
    calls = []
    def probe(host, timeout):
        calls.append((host, timeout))
        return {"router_url": "http://" + host, "access": "login_required"} if host.endswith(".2") else None
    monkeypatch.setattr(discovery, "_router_candidate", probe)
    assert discovery.scan_routers("192.168.1.0/30") == [{"router_url": "http://192.168.1.2", "access": "login_required"}]
    assert sorted(calls) == [("192.168.1.1", 0.6), ("192.168.1.2", 0.6)]


@pytest.mark.parametrize(("status", "body", "expected"), [
    (200, '<table class="data-table"><tr><td>Interface</td><td>Protocol</td><td>Ext. Port</td><td>Internal IP</td><td>Int. Port</td></tr></table>', "mappings_available"),
    (200, '<title>ESP32 NAT Router Login</title><input name="login_password">', "login_required"),
    (200, '<title>Unrelated Device</title><input name="login_password">', None),
    (302, '<title>ESP32 NAT Router</title><input name="login_password">', None),
    (200, 'x' * 262145, None),
])
def test_candidate_fingerprinting_never_authenticates_or_follows_redirects(status, body, expected, monkeypatch):
    calls = []
    class Response:
        def read(self, size):
            assert size == 262145
            return body.encode()[:size]
    response = Response()
    response.status = status
    class Connection:
        def __init__(self, host, port, timeout):
            assert (host, port, timeout) == ("192.168.1.2", 80, 0.6)
        def connect(self):
            self.sock = self
        def shutdown(self, _how):
            pass
        def request(self, method, path, headers):
            calls.append((method, path, headers))
        def getresponse(self):
            return response
        def close(self):
            calls.append("closed")
    monkeypatch.setattr(discovery.http.client, "HTTPConnection", Connection)
    result = discovery._router_candidate("192.168.1.2", 0.6)
    assert result == ({"router_url": "http://192.168.1.2", "access": expected} if expected else None)
    assert calls == [("GET", "/mappings", {"Connection": "close"}), "closed"]


@pytest.mark.parametrize("drip_headers", [False, True])
def test_candidate_absolute_deadline_interrupts_slow_headers_and_body(monkeypatch, drip_headers):
    import time
    real_connection = discovery.http.client.HTTPConnection
    stop = threading.Event()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(2)
        port = listener.getsockname()[1]
        def serve():
            try:
                with listener.accept()[0] as stream:
                    stream.settimeout(2)
                    request = stream.recv(4096)
                    assert b"GET /mappings" in request and b"Authorization" not in request
                    stream.sendall(b"HTTP/1.1 200 OK\r\nX-Slow: " if drip_headers else
                                   b"HTTP/1.1 200 OK\r\nContent-Length: 10000\r\n\r\n")
                    end = time.monotonic() + 2
                    while time.monotonic() < end and not stop.wait(0.03):
                        stream.sendall(b"x")
            except OSError:
                pass
        thread = threading.Thread(target=serve)
        thread.start()
        monkeypatch.setattr(discovery.http.client, "HTTPConnection",
                            lambda _host, _port, timeout: real_connection("127.0.0.1", port, timeout=timeout))
        begin = time.monotonic()
        try:
            assert discovery._router_candidate("192.168.1.2", 0.2) is None
            assert time.monotonic() - begin < 1
        finally:
            stop.set()
            thread.join(3)
        assert not thread.is_alive()


def test_protected_router_candidate_follows_only_exact_relative_auth_redirect(monkeypatch):
    calls = []
    class Response:
        def __init__(self, status, body=b""):
            self.status, self.body = status, body
        def getheader(self, name):
            return "/?auth_required=1" if name == "Location" else None
        def read(self, size):
            return self.body[:size]
    responses = iter([Response(303), Response(200, b'<title>ESP32 NAT Router</title><input name="login_password">')])
    class Connection:
        def __init__(self, *a, **k):
            self.sock = self
        def connect(self):
            pass
        def shutdown(self, _how):
            pass
        def request(self, method, path, headers):
            calls.append((method, path, headers))
        def getresponse(self):
            return next(responses)
        def close(self):
            pass
    monkeypatch.setattr(discovery.http.client, "HTTPConnection", Connection)
    assert discovery._router_candidate("192.168.1.42", 0.6) == {"router_url": "http://192.168.1.42", "access": "login_required"}
    assert calls == [("GET", "/mappings", {"Connection": "close"}), ("GET", "/", {"Connection": "close"})]


def test_monitor_expiry_between_login_challenge_and_password_post_sends_no_credentials(monkeypatch):
    import io
    import urllib.request

    current = True
    requests = []

    def open_request(self, request, timeout):
        nonlocal current
        requests.append(request)
        current = False  # The watcher expires after the unauthenticated GET.
        return io.BytesIO(b'<input name="login_password">')

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", open_request)
    with pytest.raises(DiscoveryError, match="Cannot read ESP32 mappings"):
        discover_camera("http://192.168.1.42", router_password="private-router-password",
                        network_ready=lambda: current)
    assert len(requests) == 1
    assert requests[0].get_method() == "GET" and requests[0].data is None
