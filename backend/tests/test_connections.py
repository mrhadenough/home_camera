"""Private connection settings, with no camera or router network traffic."""

from copy import deepcopy
from dataclasses import replace
import json
import stat

from fastapi.testclient import TestClient
import pytest

from camera_console.app import create_app
from camera_console.auth import hash_password
from camera_console.camera_config import CameraAccount, write_private
from camera_console.config import Settings
from camera_console.connections import ConnectionStore
from camera_console.router_firewall import FirewallError, Rule

REAL_GATEWAY_PROBE = ConnectionStore.gateway_ready
ORIGIN = "http://localhost:8080"
PATH = "/api/settings/connections"
CAMERA = "192.168.4.2"


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setattr(ConnectionStore, "gateway_ready", lambda self: True)  # No real gateway traffic in unit tests.
    account = tmp_path / "camera.json"
    write_private(account, CameraAccount("rtsp://camera.invalid:8554/stream1", "local-user", "camera-secret",
                                        "http://camera.invalid:2020/onvif/device_service").private_json())
    secret = tmp_path / "router-password"
    write_private(secret, "router-secret\n")
    return Settings(ORIGIN, "admin", hash_password("console-password"), tmp_path / "console.sqlite3",
                    disable_auth=True, camera_mode="live", camera_account_file=account,
                    router_password_file=secret, recording_directory=tmp_path / "recordings")


@pytest.fixture
def routers(monkeypatch):
    class Network:
        def __init__(self):
            self.policies = {}
            self.reads = []
            self.passwords = {}
            self.fail = False
            self.mutations = []
            self.created = []

        def router(self, base, password=None, timeout=None):
            network = self
            policy = self.policies.setdefault(base, [[], [], [Rule(0, CAMERA, 0, "any", 0, 0)], []])
            class FakeRouter:
                def __init__(self):
                    self.base = base
                    self.password = password
                def rules(self):
                    network.reads.append((base, self.password))
                    if base in network.passwords and self.password != network.passwords[base]:
                        raise FirewallError("private router password rejected")
                    if network.fail:
                        raise FirewallError("private router-secret response")
                    return deepcopy(policy)
                def delete(self, index):
                    network.mutations.append(("delete", base, index))
                    policy[2].pop(index)
                def add(self, rule):
                    network.mutations.append(("add", base, rule))
                    policy[2].append(rule)
            router = FakeRouter()
            self.created.append(router)
            return router
    network = Network()
    monkeypatch.setattr("camera_console.firewall.Router", network.router)
    monkeypatch.setattr("camera_console.app.Router", network.router)
    return network


def headers(client):
    token = client.post("/api/session", headers={"Origin": ORIGIN}).json()["csrf_token"]
    return {"Origin": ORIGIN, "X-CSRF-Token": token}


def save(client, h, **changes):
    before = client.get(PATH).json()
    values = {**before["values"], "router_password": None, "camera_password": None, **changes}
    return client.put(PATH, json=values, headers={**h, "If-Match": str(before["revision"])})


def test_legacy_seeding_write_only_secrets_and_private_persistence(settings, monkeypatch):
    app = create_app(settings)
    with TestClient(app, base_url=ORIGIN) as client:
        h = headers(client)
        initial = client.get(PATH)
        assert initial.status_code == 200 and initial.headers["cache-control"] == "no-store"
        data = initial.json()
        assert data["camera_password_set"] and data["router_password_set"]
        assert data["values"]["camera_username"] == "local-user"
        assert not data["restart_required"] and data["revision"] == 0
        for secret in ("router-secret", "camera-secret", "console-password"):
            assert secret not in initial.text
        response = save(client, h, camera_password="replacement-secret", camera_username="new-user")
        assert response.status_code == 200
        assert response.json()["revision"] == 1 and response.json()["restart_required"]
        assert "replacement-secret" not in response.text
        private = app.state.connections.path
        assert stat.S_IMODE(private.stat().st_mode) == 0o600
        assert json.loads(private.read_text())["values"]["camera_password"] == "replacement-secret"
        gateway = app.state.connections.gateway_path
        assert stat.S_IMODE(gateway.stat().st_mode) == 0o600
        assert stat.S_IMODE(gateway.parent.stat().st_mode) == 0o700
        # Camera and stream use the old account until coordinated recreation.
        assert app.state.media_relay.camera.account.password == "camera-secret"
        assert "replacement-secret" not in gateway.read_text()
    # Persisted UI settings win over read-only mounts and environment seeds.
    settings.camera_account_file.unlink()
    settings.router_password_file.unlink()
    monkeypatch.setattr(ConnectionStore, "gateway_ready", lambda self: True)  # Simulated coordinated media recreation.
    restarted = create_app(settings)
    with TestClient(restarted, base_url=ORIGIN) as client:
        headers(client)
        assert not client.get(PATH).json()["restart_required"]
        assert restarted.state.media_relay.camera.account.username == "new-user"
        assert restarted.state.media_relay.camera.account.password == "replacement-secret"
        source = json.loads(restarted.state.connections.gateway_path.read_text())["streams"][restarted.state.connections.media_source][0]
        assert "new-user:replacement-secret@" in source


def test_null_preserves_secrets_and_empty_router_password_clears(settings):
    app = create_app(settings)
    with TestClient(app, base_url=ORIGIN) as client:
        h = headers(client)
        assert save(client, h).status_code == 200
        assert app.state.connections.value.camera_password.get_secret_value() == "camera-secret"
        assert app.state.connections.value.router_password.get_secret_value() == "router-secret"
        response = save(client, h, router_password="")
        assert response.status_code == 200 and not response.json()["router_password_set"]
        assert not response.json()["restart_required"]
        assert save(client, h, camera_password="").status_code == 422


def test_settings_require_session_exact_origin_csrf_and_revision(settings):
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        assert client.get(PATH).status_code == 401
        assert client.put(PATH, json={}, headers={"Origin": ORIGIN}).status_code == 401
        h = headers(client)
        before = client.get(PATH).json()
        values = before["values"]
        assert client.put(PATH, json=values).status_code == 403
        assert client.put(PATH, json=values, headers={"Origin": ORIGIN}).status_code == 403
        assert client.put(PATH, json=values, headers={**h, "Origin": "http://other.invalid"}).status_code == 403
        assert client.put(PATH, json=values, headers=h).status_code == 412
        assert save(client, h, camera_username="changed-user").status_code == 200
        assert client.put(PATH, json=values, headers={**h, "If-Match": "0"}).status_code == 412
        assert client.get(PATH).json()["values"]["camera_username"] == "changed-user"


@pytest.mark.parametrize("changes", [
    {"router_url": "http://router.invalid"}, {"camera_ipv4": CAMERA},
    {"router_url": "http://u:router-secret@router.invalid", "camera_ipv4": CAMERA},
    {"router_url": "http://router.invalid/admin", "camera_ipv4": CAMERA},
    {"router_url": "http://router.invalid:0", "camera_ipv4": CAMERA},
    {"router_url": "http://router.invalid:65536", "camera_ipv4": CAMERA},
    {"router_url": "http://router.invalid", "camera_ipv4": "192.168.4.0/24"},
    {"rtsp_url": "rtsp://user:camera-secret@camera.invalid/stream1"},
    {"rtsp_url": "rtsp://camera.invalid/anything"}, {"rtsp_url": "rtsp://camera.invalid:0/stream1"},
    {"onvif_url": "/onvif/device_service"}, {"onvif_url": "http://camera.invalid/admin"},
    {"onvif_url": "http://camera.invalid/onvif/%2e%2e/admin"},
    {"onvif_events_origin": "http://other.invalid:1024"},
    {"onvif_events_origin": "https://camera.invalid:1024"},
    {"onvif_events_origin": "http://camera.invalid:1024/"},
    {"camera_username": ""}, {"camera_password": "camera-secret\n"},
    {"router_password": "router-secret\r"}, {"router_password": "r" * 1025},
    {"camera_password": "c" * 1025}, {"transcode_audio": "true"},
    {"disable_auth": True}, {"recording_directory": "/tmp"}, {"camera_mode": "other"},
])
def test_invalid_connections_never_persist_or_leak(settings, changes):
    app = create_app(settings)
    with TestClient(app, base_url=ORIGIN) as client:
        h = headers(client)
        before = client.get(PATH).json()
        response = save(client, h, **changes)
        assert response.status_code == 422
        assert "camera-secret" not in response.text and "router-secret" not in response.text
        assert client.get(PATH).json() == before
        assert not app.state.connections.path.exists()


@pytest.mark.parametrize("key,url", [
    ("rtsp_url", "rtsp://other.invalid:8554/stream1"),
    ("rtsp_url", "rtsp://camera.invalid:9554/stream1"),
    ("onvif_url", "http://other.invalid:2020/onvif/device_service"),
    ("onvif_url", "https://camera.invalid:2020/onvif/device_service"),
])
def test_camera_destination_change_requires_explicit_password(settings, key, url):
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        h = headers(client)
        assert save(client, h, **{key: url}).status_code == 422
        assert save(client, h, **{key: url, "camera_password": "camera-secret"}).status_code == 200


def test_same_origin_stream_change_can_preserve_camera_password(settings):
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        h = headers(client)
        assert save(client, h, rtsp_url="rtsp://camera.invalid:8554/stream2").status_code == 200
        assert save(client, h, onvif_events_origin="http://camera.invalid:1024").status_code == 422
        assert save(client, h, onvif_events_origin="http://camera.invalid:1024", camera_password="camera-secret").status_code == 200


def test_router_password_applies_immediately_without_losing_temporary_restore(settings, routers):
    settings = replace(settings, router_url="http://router.invalid", camera_ipv4=CAMERA)
    app = create_app(settings)
    with TestClient(app, base_url=ORIGIN) as client:
        h = headers(client)
        service = app.state.firewall
        worker = service.worker
        old_router = service.toggle.router
        response = client.post("/api/camera-internet", headers=h,
                               json={"action": "allow_temporary", "duration_seconds": 180, "confirm": True})
        assert response.status_code == 200
        plan = service.read_plan()
        saved = service.snapshot.path.read_text()
        response = save(client, h, router_password="new-router-password")
        assert response.status_code == 200 and not response.json()["restart_required"]
        assert app.state.firewall is service and service.worker is worker and worker.is_alive()
        assert service.toggle.router is not old_router  # Invalidate old login cookies.
        assert service.read_plan() == plan and service.snapshot.path.read_text() == saved
        assert "new-router-password" not in saved
        assert client.post("/api/camera-internet", headers=h, json={"action": "block"}).status_code == 200
        assert routers.reads[-1] == (settings.router_url, "new-router-password")
        assert save(client, h, router_password="").status_code == 200
        assert client.get("/api/camera-internet").json()["access"] == "blocked"
        assert routers.reads[-1] == (settings.router_url, None)


def test_configure_router_in_ui_then_recreate_keeps_ui_password(settings, routers):
    app = create_app(settings)
    with TestClient(app, base_url=ORIGIN) as client:
        h = headers(client)
        response = save(client, h, router_url="http://esp32-nat-router.local", camera_ipv4=CAMERA,
                        router_password="new-router-password")
        assert response.status_code == 200 and not response.json()["restart_required"]
        assert client.get("/api/camera-internet").json()["access"] == "blocked"
        assert routers.reads[-1] == ("http://esp32-nat-router.local", "new-router-password")
        assert not routers.mutations  # Saving is not permission to open Internet access.
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        headers(client)
        client.get("/api/camera-internet")
        assert routers.reads[-1] == ("http://esp32-nat-router.local", "new-router-password")


@pytest.mark.parametrize("kind", ["temporary", "persistent", "unknown"])
@pytest.mark.parametrize("change", [
    {"camera_ipv4": "192.168.4.3"},
    {"router_url": "http://other.invalid", "router_password": "new-password"},
    {"router_url": "", "camera_ipv4": ""},
])
def test_router_identity_change_cannot_abandon_open_or_unknown_policy(settings, routers, kind, change):
    app = create_app(replace(settings, router_url="http://router.invalid", camera_ipv4=CAMERA))
    with TestClient(app, base_url=ORIGIN) as client:
        h = headers(client)
        if kind == "unknown":
            routers.fail = True
        else:
            action = {"action": "allow_" + kind, "confirm": True}
            if kind == "temporary":
                action["duration_seconds"] = 180
            assert client.post("/api/camera-internet", headers=h, json=action).status_code == 200
        before = client.get(PATH).json()
        worker = app.state.firewall.worker
        assert save(client, h, **change).status_code == 409
        assert client.get(PATH).json() == before
        assert app.state.firewall.worker is worker and worker.is_alive()
        routers.fail = False


def test_new_router_requires_reentering_saved_password(settings, routers):
    app = create_app(replace(settings, router_url="http://router.invalid", camera_ipv4=CAMERA))
    with TestClient(app, base_url=ORIGIN) as client:
        h = headers(client)
        assert save(client, h, router_url="http://other.invalid").status_code == 422
        assert save(client, h, router_url="http://other.invalid", router_password="new-password").status_code == 200
        assert client.get("/api/camera-internet").json()["access"] == "blocked"
        assert routers.reads[-1] == ("http://other.invalid", "new-password")
        assert not routers.mutations


def test_camera_free_setup_and_demo_mode_can_be_managed_without_secret_mount_changes(settings):
    settings = replace(settings, camera_mode="demo", camera_account_file=None)
    app = create_app(settings)
    with TestClient(app, base_url=ORIGIN) as client:
        h = headers(client)
        assert client.get(PATH).json()["values"]["rtsp_url"] == ""
        response = save(client, h, camera_mode="live", rtsp_url="rtsp://camera.invalid/stream1",
                        camera_username="local-user", camera_password="new-camera-password")
        assert response.status_code == 200 and response.json()["restart_required"]
        assert client.get("/api/health").json()["mode"] == "demo"
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        headers(client)
        assert client.get("/api/health").json()["mode"] == "live"
        response = save(client, headers(client), camera_mode="demo")
        assert response.status_code == 200 and response.json()["restart_required"]
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        headers(client)
        assert client.get("/api/health").json()["mode"] == "demo"
        assert all(not sources for sources in json.loads(app.state.connections.gateway_path.read_text())["streams"].values())


def test_storage_failure_is_generic_and_can_be_reloaded(settings, monkeypatch):
    app = create_app(settings)
    with TestClient(app, base_url=ORIGIN) as client:
        h = headers(client)
        before = client.get(PATH).json()
        def fail(*args):
            raise OSError("private camera-secret router-secret")
        monkeypatch.setattr("camera_console.connections.write_private", fail)
        response = save(client, h, router_password="replacement-secret")
        assert response.status_code == 503
        assert "secret" not in response.text
        assert client.get(PATH).json() == before


@pytest.mark.parametrize("document", ["null", "[]", "{}", '{"version":2}', '"camera-secret"'])
def test_bad_private_file_fails_closed_without_echoing_content(settings, document):
    path = ConnectionStore(settings).path
    path.write_text(document)
    with pytest.raises(ValueError, match="Private connection settings") as error:
        create_app(settings)
    assert "camera-secret" not in str(error.value)


def test_api_only_restart_keeps_pending_and_cannot_stream_or_record_previous_camera(settings, monkeypatch):
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        h = headers(client)
        assert save(client, h, camera_password="replacement-secret").status_code == 200
    app = create_app(settings)
    # Old media is still running with only the legacy alias, not the new marker.
    monkeypatch.setattr(app.state.connections, "gateway_ready", lambda: False)
    with TestClient(app, base_url=ORIGIN) as client:
        headers(client)
        assert client.get(PATH).json()["restart_required"]
        source = app.state.connections.media_source
        assert source.startswith("camera_") and len(source) == 39
        assert "src=" + source in app.state.media_relay.upstream
        assert "src=" + source + "&" in app.state.recordings.worker.source
        gateway = json.loads(app.state.connections.gateway_path.read_text())
        assert set(gateway["streams"]) == {source}
        assert gateway["streams"][source][-1] == f"ffmpeg:{source}#audio=aac"
        monkeypatch.setattr(app.state.connections, "gateway_ready", lambda: True)
        assert not client.get(PATH).json()["restart_required"]


@pytest.mark.parametrize("password", ["incorrect-secret", ""])
def test_bad_replacement_credentials_cannot_strand_temporary_window(settings, routers, password):
    settings = replace(settings, router_url="http://router.invalid", camera_ipv4=CAMERA)
    routers.passwords[settings.router_url] = "router-secret"
    app = create_app(settings)
    with TestClient(app, base_url=ORIGIN) as client:
        h = headers(client)
        assert client.post("/api/camera-internet", headers=h,
                           json={"action": "allow_temporary", "duration_seconds": 180, "confirm": True}).status_code == 200
        service = app.state.firewall
        old_router = service.toggle.router
        before = client.get(PATH).json()
        response = save(client, h, router_password=password)
        assert response.status_code == 502 and "incorrect-secret" not in response.text
        assert client.get(PATH).json() == before
        assert service.toggle.router is old_router and service.worker.is_alive()
        service.reconcile(recover=True)
        assert client.get("/api/camera-internet").json()["access"] == "blocked"
        assert routers.reads[-1] == (settings.router_url, "router-secret")


def test_gateway_generation_probe_is_fixed_bounded_private_and_rejects_redirects(settings, monkeypatch):
    from urllib.error import HTTPError
    monkeypatch.setattr(ConnectionStore, "gateway_ready", REAL_GATEWAY_PROBE)
    store = ConnectionStore(settings)
    store.media_source = "camera_" + "a" * 32
    calls = []
    class Response:
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
    class Opener:
        def open(self, request, timeout):
            calls.append((request, timeout))
            return Response()
    handlers = []
    def build(*args):
        handlers.extend(args)
        return Opener()
    monkeypatch.setattr("camera_console.connections.urllib.request.build_opener", build)
    assert store.gateway_ready()
    assert calls[0][0].full_url == "http://media:1984/api/streams?src=camera_" + "a" * 32
    assert calls[0][1] == 1 and not calls[0][0].data
    assert handlers[0].proxies == {}
    with pytest.raises(ValueError):
        handlers[1].redirect_request(None, None, None, None, None, None)
    def fail(*args, **kwargs):
        raise HTTPError("http://media:1984", 404, "private upstream body", {}, None)
    monkeypatch.setattr(Opener, "open", fail)
    assert not store.gateway_ready()



@pytest.mark.parametrize("password,success", [("router-private-password", True), ("wrong-password", False)])
def test_router_http_login_uses_post_body_not_url(password, success):
    from io import BytesIO
    from urllib.parse import parse_qs
    from camera_console.router_firewall import Router
    calls = []
    class Opener:
        logged_in = False
        def open(self, request, timeout):
            calls.append(request)
            if request.data:
                self.logged_in = parse_qs(request.data.decode()).get("login_password") == ["router-private-password"]
            return BytesIO(b"<html>firewall</html>" if self.logged_in else b'<input name="login_password">')
    router = Router("http://router.invalid", password=password)
    router.opener = Opener()
    if success:
        assert not router.page("/firewall").login
    else:
        with pytest.raises(FirewallError, match="login failed"):
            router.page("/firewall")
    assert [request.get_method() for request in calls] == ["GET", "POST", "GET"]
    assert parse_qs(calls[1].data.decode()) == {"login_password": [password]}
    assert all(password not in request.full_url for request in calls)


def test_legacy_cli_account_change_rotates_media_alias_before_first_ui_save(settings, monkeypatch):
    first = create_app(settings)
    source_a = first.state.connections.media_source
    assert source_a.startswith("camera_")
    assert not first.state.connections.path.exists()  # CLI provisioning remains available.
    assert create_app(settings).state.connections.media_source == source_a
    write_private(settings.camera_account_file,
                  CameraAccount("rtsp://other.invalid:8554/stream1", "user-b", "secret-b",
                                "http://other.invalid:2020/onvif/device_service").private_json())
    second = create_app(settings)
    source_b = second.state.connections.media_source
    assert source_b != source_a
    monkeypatch.setattr(second.state.connections, "gateway_ready", lambda: False)
    with TestClient(second, base_url=ORIGIN) as client:
        headers(client)
        assert client.get(PATH).json()["restart_required"]
        assert "src=" + source_b in second.state.media_relay.upstream
        assert "src=" + source_b in second.state.recordings.worker.source
        assert source_a not in second.state.media_relay.upstream
        assert source_a not in second.state.recordings.worker.source
        assert not second.state.connections.path.exists()
        monkeypatch.setattr(second.state.connections, "gateway_ready", lambda: True)
        assert not client.get(PATH).json()["restart_required"]
