"""Named transports and monitor status; no real discovery, router or camera traffic."""

from dataclasses import replace
import json
import time

from fastapi.testclient import TestClient
import pytest

from camera_console.app import create_app
from camera_console.auth import hash_password
from camera_console.camera_config import CameraAccount, write_private
from camera_console.config import Settings
from camera_console.connections import ConnectionStore
from camera_console.firewall import CameraFirewall
from camera_console.router_firewall import Router
from camera_console.router_network import RouterNetwork, mdns_hostname, private_ipv4

HOST = "esp32-nat-router.local"
ORIGIN = "http://localhost:8080"


@pytest.fixture
def settings(tmp_path):
    account = tmp_path / "camera.json"
    write_private(account, CameraAccount("rtsp://192.168.1.46:8554/stream1", "fixture-user", "fixture-password",
                                       "http://192.168.1.46:2020/onvif/device_service").private_json())
    return Settings(ORIGIN, "admin", hash_password("fixture-console"), tmp_path / "console.sqlite3",
                    disable_auth=True, router_url="http://192.168.1.46", camera_ipv4="192.168.4.2",
                    camera_mode="live", camera_account_file=account,
                    onvif_events_origin="http://192.168.1.46:1024")


def dynamic(settings):
    return replace(settings, router_hostname=HOST, router_resolved_ipv4="192.168.1.42")


@pytest.mark.parametrize("value", ["other.example", "192.168.1.42", "http://router.local", "router.local/path",
                                   "router.local:80", "user@router.local", "-router.local", "x.y.local", "router.local..", "router\n.local"])
def test_only_explicit_local_hostnames_are_authorized(value):
    with pytest.raises(ValueError):
        mdns_hostname(value)


@pytest.mark.parametrize("value", ["127.0.0.1", "8.8.8.8", "100.127.161.1", "169.254.1.1", "0.0.0.0", "::1", 3232235818])
def test_discovery_only_accepts_literal_rfc1918_ipv4(value):
    with pytest.raises((ValueError, TypeError)):
        private_ipv4(value)


def test_host_and_address_must_be_paired(settings):
    with pytest.raises(ValueError):
        replace(settings, router_hostname=HOST)
    with pytest.raises(ValueError):
        replace(settings, router_resolved_ipv4="192.168.1.42")
    assert replace(settings, router_hostname="ESP32-NAT-ROUTER.local.", router_resolved_ipv4="192.168.1.42").router_hostname == HOST


def test_runtime_urls_change_only_router_associated_hosts(settings):
    network = RouterNetwork(dynamic(settings))
    assert network.url(settings.onvif_events_origin) == f"http://{HOST}:1024"
    assert network.url("http://direct-camera.local:2020/onvif/device_service") == "http://direct-camera.local:2020/onvif/device_service"
    assert network.url("") == ""
    source = CameraAccount.load(settings.camera_account_file)
    active = network.account(source)
    assert source.rtsp_url == "rtsp://192.168.1.46:8554/stream1"
    assert active.rtsp_url == f"rtsp://{HOST}:8554/stream1"
    assert active.onvif_url == f"http://{HOST}:2020/onvif/device_service"
    assert active.password == source.password and active.username == source.username


def test_runtime_routes_do_not_rekey_configuration_or_activate_pending_account(settings):
    initial = ConnectionStore(settings)
    initial.prepare_gateway()
    routed = ConnectionStore(dynamic(settings))
    assert routed.media_source == initial.media_source
    assert routed.active == initial.active
    assert routed.revision == initial.revision
    assert not routed.path.exists()  # No implicit connection save/credential migration.
    routed.prepare_gateway()
    config = json.loads(routed.gateway_path.read_text())
    assert HOST in config["streams"][routed.media_source][0]
    assert "192.168.1.46" not in config["streams"][routed.media_source][0]
    pending = routed.value.model_copy(update={"rtsp_url": "rtsp://pending.invalid/stream1"})
    routed.save(pending)
    routed.prepare_gateway()
    assert "pending.invalid" not in routed.gateway_path.read_text()
    assert routed.active.rtsp_url == initial.active.rtsp_url


def test_router_keeps_exact_saved_identity_and_policy_paths(settings):
    old = CameraFirewall(settings)
    named = CameraFirewall(dynamic(settings))
    assert old.plan.path == named.plan.path and old.snapshot.path == named.snapshot.path
    assert named.toggle.router.base == old.toggle.router.base == "http://192.168.1.46"
    assert named.toggle.router.transport_base == f"http://{HOST}"
    old.save_plan("temporary", time.time() + 300)
    plan = old.plan.path.read_bytes()
    assert named.read_plan()["mode"] == "temporary"
    assert old.plan.path.read_bytes() == plan
    assert named.router_lock.path == old.router_lock.path


def test_router_requests_and_password_posts_use_named_transport_not_old_ip(monkeypatch):
    router = Router("http://192.168.1.46:8080", password="fixture-password", connect_host=HOST)
    calls = []
    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def read(self, size):
            return b"<html></html>"
    def opened(request, timeout):
        calls.append(request)
        return Response()
    monkeypatch.setattr(router.opener, "open", opened)
    router.request("/mappings")
    router.request("/", form={"login_password": router.password})
    assert [request.full_url for request in calls] == [f"http://{HOST}:8080/mappings", f"http://{HOST}:8080/"]
    assert calls[0].get_header("Referer") == f"http://{HOST}:8080/"
    assert b"fixture-password" in calls[1].data
    assert all("fixture-password" not in request.full_url for request in calls)
    assert router.base == "http://192.168.1.46:8080"


def write_state(network, **changes):
    document = {"version": 1, "hostname": HOST, "state": "ready", "observed_ipv4": "192.168.1.42",
                "checked_at": time.time(), "changed_at": None, **changes}
    write_private(network.path, json.dumps(document))


def test_monitor_distinguishes_active_mapping_pending_change_and_stale_observation(settings):
    network = RouterNetwork(dynamic(settings))
    assert network.status()["state"] == "starting"
    write_state(network)
    assert network.status()["state"] == "ready"
    write_state(network, observed_ipv4="192.168.1.44")
    status = network.status()
    assert status["state"] == "changed" and status["active_ipv4"] == "192.168.1.42"
    write_state(network, checked_at=time.time() - 70)
    assert network.status()["state"] == "unavailable"
    write_state(network, checked_at=time.time() - 70, expires_at=time.time() + 100)
    assert network.status()["state"] == "ready"


@pytest.mark.parametrize("change", [{"hostname": "other.local"}, {"observed_ipv4": "8.8.8.8"},
                                    {"checked_at": True}, {"state": "raw-secret"}, {"version": True},
                                    {"expires_at": float("inf")}])
def test_monitor_rejects_malformed_or_wrong_device_state_without_echoing_details(settings, change):
    network = RouterNetwork(dynamic(settings))
    write_state(network, message="raw-secret", **change)
    result = network.status()
    assert result["state"] == "error" and "raw-secret" not in str(result)


def test_monitor_rejects_symlink_and_disabled_does_not_read_state(settings):
    network = RouterNetwork(dynamic(settings))
    network.path.symlink_to(settings.camera_account_file)
    assert network.status()["state"] == "error"
    assert RouterNetwork(settings).status()["state"] == "disabled"


def test_runtime_api_routes_camera_and_events_and_keeps_identity_locked(settings, monkeypatch):
    monkeypatch.setattr(CameraFirewall, "start", lambda self: None)
    monkeypatch.setattr(CameraFirewall, "stop", lambda self: None)
    monkeypatch.setattr(ConnectionStore, "gateway_ready", lambda self: True)
    app = create_app(dynamic(settings))
    assert app.state.media_relay.camera.account.rtsp_url == f"rtsp://{HOST}:8554/stream1"
    assert app.state.events.subscription_origin == f"http://{HOST}:1024"
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.get("/api/router-network").status_code == 401
        session = client.post("/api/session", headers={"Origin": ORIGIN}).json()
        result = client.get("/api/router-network").json()
        assert result["hostname"] == HOST and result["active_ipv4"] == "192.168.1.42"
        saved = client.get("/api/settings/connections").json()
        assert saved["values"]["router_url"] == "http://192.168.1.46"
        response = client.put("/api/settings/connections", json={**saved["values"], "router_url": "http://192.168.1.42"},
                              headers={"Origin": ORIGIN, "X-CSRF-Token": session["csrf_token"], "If-Match": str(saved["revision"])})
        assert response.status_code == 409
        assert "mDNS watcher" in response.json()["detail"]


def test_watcher_iso_times_are_normalized_for_public_api(settings):
    from datetime import datetime, timezone, timedelta
    network = RouterNetwork(dynamic(settings))
    now = datetime.now(timezone.utc)
    write_state(network, checked_at=now.isoformat(), changed_at=(now - timedelta(seconds=30)).isoformat(),
                expires_at=(now + timedelta(seconds=60)).isoformat())
    status = network.status()
    assert status["state"] == "ready" and isinstance(status["checked_at"], float)
    assert status["changed_at"] < status["checked_at"]


def test_stale_monitor_prevents_router_credentials_from_being_sent(settings, monkeypatch):
    firewall = CameraFirewall(dynamic(settings))
    router = firewall.toggle.router
    monkeypatch.setattr(router.opener, "open", lambda *a, **k: pytest.fail("must not send a stale request"))
    from camera_console.router_firewall import FirewallError
    with pytest.raises(FirewallError, match="not current"):
        router.request("/", form={"login_password": "fixture-password"})


def test_stale_monitor_prevents_onvif_requests_and_authentication(settings, monkeypatch):
    from camera_console.onvif import OnvifClient, OnvifUnavailable
    network = RouterNetwork(dynamic(settings))
    client = OnvifClient(f"http://{HOST}:2020/onvif/device_service", "fixture-user", "fixture-password")
    client.network_ready = network.ready
    monkeypatch.setattr("camera_console.onvif.http.client.HTTPConnection", lambda *a, **k: pytest.fail("must not connect"))
    with pytest.raises(OnvifUnavailable, match="not current"):
        client._exchange("/onvif/device_service", b"fixture", {}, time.monotonic() + 1)


def test_media_session_monitor_closes_stream_when_discovery_expires(settings):
    import asyncio
    from types import SimpleNamespace
    from camera_console.media import MediaRelay, MediaUnavailable
    relay = MediaRelay("http://media:1984", object(), SimpleNamespace(csrf=lambda token: "valid"), ORIGIN)
    relay.network_ready = RouterNetwork(dynamic(settings)).ready
    relay.session_interval = 0
    with pytest.raises(MediaUnavailable):
        asyncio.run(relay.monitor_session("fixture-token"))


def test_stale_monitor_blocks_new_recording_and_interrupts_active_worker(settings):
    from types import SimpleNamespace
    from camera_console.recordings import Recordings, RecordingError, WorkerError
    recorder = Recordings(replace(dynamic(settings), recording_directory=settings.database.parent / "recordings"),
                          worker=SimpleNamespace(available=lambda: True))
    recorder.network_ready = RouterNetwork(dynamic(settings)).ready
    recorder.initialize()
    try:
        assert not recorder.status()["available"]
        with pytest.raises(RecordingError):
            recorder.change("start")
        with pytest.raises(WorkerError):
            recorder._check()
    finally:
        recorder.shutdown()


def test_router_password_replacement_verifies_named_transport_without_identity_migration(settings, monkeypatch):
    monkeypatch.setattr(CameraFirewall, "start", lambda self: None)
    monkeypatch.setattr(CameraFirewall, "stop", lambda self: None)
    monkeypatch.setattr(ConnectionStore, "gateway_ready", lambda self: True)
    network = RouterNetwork(dynamic(settings))
    write_state(network)
    calls = []
    class Candidate:
        def __init__(self, base, password, timeout, *, connect_host):
            assert base == "http://192.168.1.46" and connect_host == HOST
            assert password == "replacement-fixture"
        def rules(self):
            assert self.network_ready()
            calls.append("verified")
    monkeypatch.setattr("camera_console.app.Router", Candidate)
    app = create_app(dynamic(settings))
    with TestClient(app, base_url=ORIGIN) as client:
        session = client.post("/api/session", headers={"Origin": ORIGIN}).json()
        saved = client.get("/api/settings/connections").json()
        response = client.put("/api/settings/connections", json={**saved["values"], "router_password": "replacement-fixture"},
                              headers={"Origin": ORIGIN, "X-CSRF-Token": session["csrf_token"], "If-Match": str(saved["revision"])})
        assert response.status_code == 200 and response.json()["router_password_set"]
        assert response.json()["values"]["router_url"] == "http://192.168.1.46"
        assert calls == ["verified"]


def test_failed_pending_rollback_keeps_watcher_guard_set(settings, monkeypatch):
    from camera_console import connections
    store = ConnectionStore(settings)
    monkeypatch.setattr(store, "gateway_ready", lambda: True)
    assert store.refresh_pair()
    store.save(store.value.model_copy(update={"rtsp_url": "rtsp://pending.invalid/stream1"}))
    pending_bytes = store.path.read_bytes()
    assert json.loads(store.camera_state_path.read_text())["pending"]
    original = connections.write_private
    def fail_private(path, text):
        if path == store.path:
            raise OSError("fixture write failure")
        original(path, text)
    monkeypatch.setattr(connections, "write_private", fail_private)
    with pytest.raises(OSError):
        store.save(store.active)
    assert store.path.read_bytes() == pending_bytes
    assert json.loads(store.camera_state_path.read_text())["pending"]
    monkeypatch.setattr(connections, "write_private", original)
    store.save(store.active)
    assert not json.loads(store.camera_state_path.read_text())["pending"]


def test_api_only_restart_cannot_authorize_pending_camera_until_media_matches(settings, monkeypatch):
    first = ConnectionStore(settings)
    monkeypatch.setattr(first, "gateway_ready", lambda: True)
    assert first.refresh_pair()
    first.save(first.value.model_copy(update={"rtsp_url": "rtsp://pending.invalid/stream1"}))
    restarted = ConnectionStore(settings)
    assert json.loads(restarted.camera_state_path.read_text())["pending"]
    monkeypatch.setattr(restarted, "gateway_ready", lambda: False)
    assert not restarted.refresh_pair()
    assert json.loads(restarted.camera_state_path.read_text())["pending"]
    monkeypatch.setattr(restarted, "gateway_ready", lambda: True)
    assert restarted.refresh_pair()
    assert not json.loads(restarted.camera_state_path.read_text())["pending"]
