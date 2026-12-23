"""One-step setup: find the camera through its router, save, and apply. No real network."""

from dataclasses import replace
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from camera_console import app as app_module
from camera_console.app import create_app
from camera_console.connections import ConnectionStore
from camera_console.discovery import camera_from_mappings, scan_networks
from camera_console.router_firewall import FirewallError, Page, Rule
from test_connections import CAMERA, ORIGIN, headers, settings  # noqa: F401 - shared fixture

CONNECT = "/api/settings/connect"
FIND = "/api/settings/find-router"
SETTINGS = "/api/settings/connections"
ROUTER = "http://192.168.1.42"
NO_CLIENTS = [["No clients connected"]]
ACCOUNT = {"camera_username": "local-user", "camera_password": "new-camera-secret"}


def page(clients=None, forwards=None, reservations=((CAMERA, "C200C"),)):
    result = Page()
    result.tables = [
        [["MAC Address", "IP Address", "Device Name", "Action"],
         *(clients if clients is not None else [["58:D8:12:26:A5:DD", CAMERA, "C200C", "Select"]])],
        [["MAC Address", "IP Address", "Name", "Action"],
         *[["58:D8:12:26:A5:DD", ip, name, "Delete"] for ip, name in reservations]],
        [["Interface", "Protocol", "Ext. Port", "Internal IP", "Int. Port", "Action"],
         *(forwards if forwards is not None else [
             ["STA", "TCP", "8554", CAMERA, "554"], ["STA", "TCP", "2020", CAMERA, "2020"],
             ["STA", "TCP", "1024", CAMERA, "1024"]])],
    ]
    return result


@pytest.mark.parametrize("clients,expected", [
    (None, True),
    (NO_CLIENTS, False),  # A reservation or port mapping is not a connected camera.
    ([["AA:BB:CC:DD:EE:FF", "192.168.4.9", "other", "Select"]], False),
    ([["58:D8:12:26:A5:DD", "-", "C200C", "Select"]], None),  # Joined, DHCP not finished.
    ([], None),
])
def test_discovery_reports_whether_camera_is_actually_on_router_wifi(clients, expected):
    assert camera_from_mappings(page(clients), ROUTER).connected is expected


def test_presence_is_unknown_without_the_firmware_client_table():
    result = page()
    del result.tables[0]
    assert camera_from_mappings(result, ROUTER).connected is None


@pytest.fixture
def rig(settings, monkeypatch):  # noqa: F811
    router = Mock()
    router.page.return_value = page()
    router.rules.return_value = [[], [], [Rule(0, CAMERA, 0, "any", 0, 0)], []]
    routers = Mock(return_value=router)
    monkeypatch.setattr("camera_console.app.Router", routers)
    monkeypatch.setattr("camera_console.firewall.Router", lambda base, **kw: Mock(base=base, rules=router.rules))
    restart = Mock()
    monkeypatch.setattr(app_module, "restart_process", restart)
    demo = replace(settings, camera_mode="demo", camera_account_file=None, router_password_file=None, self_restart=True)
    return Mock(settings=demo, live=replace(settings, self_restart=True), router=router, routers=routers, restart=restart)


def connect(client, h, **values):
    revision = client.get(SETTINGS).json()["revision"]
    return client.post(CONNECT, json=values, headers={**h, "If-Match": str(revision)})


def test_connects_without_camera_ip_ports_or_mode_and_applies_itself(rig):
    app = create_app(rig.settings)
    with TestClient(app, base_url=ORIGIN) as client:
        h = headers(client)
        response = connect(client, h, router_url="192.168.1.42", router_password="router-secret", **ACCOUNT)
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["applying"] and data["restart_required"]
        assert data["values"] == {
            "router_url": ROUTER, "camera_ipv4": CAMERA, "camera_mode": "live",
            "rtsp_url": "rtsp://192.168.1.42:8554/stream1",
            "onvif_url": "http://192.168.1.42:2020/onvif/device_service",
            "onvif_events_origin": "http://192.168.1.42:1024",
            "camera_username": "local-user", "transcode_audio": True}
        assert "secret" not in response.text
        rig.restart.assert_called_once_with()
        rig.router.add.assert_not_called()
        rig.router.delete.assert_not_called()


def test_offline_camera_can_still_be_configured(rig):
    rig.router.page.return_value = page(NO_CLIENTS)
    with TestClient(create_app(rig.settings), base_url=ORIGIN) as client:
        assert connect(client, headers(client), router_url=ROUTER, router_password="x", **ACCOUNT).status_code == 200


def test_unchanged_camera_does_not_restart(rig):
    with TestClient(create_app(rig.settings), base_url=ORIGIN) as client:
        assert connect(client, headers(client), router_url=ROUTER, router_password="x", **ACCOUNT).status_code == 200
    rig.restart.reset_mock()
    with TestClient(create_app(rig.settings), base_url=ORIGIN) as client:
        # Blank passwords keep the saved ones when the destination is unchanged.
        response = connect(client, headers(client), router_url=ROUTER, camera_username="local-user")
        assert response.status_code == 200 and not response.json()["applying"]
        rig.restart.assert_not_called()


def test_without_supervised_restart_the_pending_state_is_reported(rig):
    with TestClient(create_app(replace(rig.settings, self_restart=False)), base_url=ORIGIN) as client:
        data = connect(client, headers(client), router_url=ROUTER, router_password="x", **ACCOUNT).json()
        assert data["restart_required"] and not data["applying"]
        rig.restart.assert_not_called()


@pytest.mark.parametrize("error,status,text", [
    ("Router login required. Set ESP32_ROUTER_PASSWORD or use --ask-password.", 422, "Enter the router password"),
    ("Router login failed or is rate-limited; check the password.", 422, "did not accept"),
    ("Router request failed: private wire text", 502, "did not respond"),
])
def test_router_failures_say_what_to_fix_and_save_nothing(rig, error, status, text):
    rig.router.page.side_effect = FirewallError(error)
    app = create_app(rig.settings)
    with TestClient(app, base_url=ORIGIN) as client:
        response = connect(client, headers(client), router_url=ROUTER, router_password="private-pass", **ACCOUNT)
        assert response.status_code == status and text in response.json()["detail"]
        assert "private" not in response.text
        assert not app.state.connections.path.exists()
        rig.restart.assert_not_called()


def test_several_cameras_ask_for_a_choice(rig):
    rig.router.page.return_value = page(forwards=[["STA", "TCP", "8554", CAMERA, "554"], ["STA", "TCP", "8555", "192.168.4.3", "554"]])
    with TestClient(create_app(rig.settings), base_url=ORIGIN) as client:
        h = headers(client)
        response = connect(client, h, router_url=ROUTER, router_password="x", **ACCOUNT)
        assert response.status_code == 422 and "More than one" in response.json()["detail"]
        response = connect(client, h, router_url=ROUTER, router_password="x", camera_ipv4="192.168.4.3", **ACCOUNT)
        assert response.status_code == 200 and response.json()["values"]["rtsp_url"].endswith(":8555/stream1")


def test_missing_mapping_is_explained(rig):
    rig.router.page.return_value = page(forwards=[])
    with TestClient(create_app(rig.settings), base_url=ORIGIN) as client:
        response = connect(client, headers(client), router_url=ROUTER, router_password="x", **ACCOUNT)
        assert response.status_code == 422 and "port 554" in response.json()["detail"]


@pytest.mark.parametrize("missing", ["camera_username", "camera_password"])
def test_first_setup_needs_the_camera_account(rig, missing):
    with TestClient(create_app(rig.settings), base_url=ORIGIN) as client:
        account = {**ACCOUNT, missing: None if missing == "camera_password" else ""}
        response = connect(client, headers(client), router_url=ROUTER, router_password="x", **account)
        assert response.status_code == 422 and "Camera Account" in response.json()["detail"]


def test_saved_passwords_are_never_sent_to_a_new_router(rig):
    with TestClient(create_app(rig.settings), base_url=ORIGIN) as client:
        assert connect(client, headers(client), router_url=ROUTER, router_password="old", **ACCOUNT).status_code == 200
        rig.routers.reset_mock()
        h = headers(client)
        response = connect(client, h, router_url="http://192.168.1.99", **ACCOUNT)
        assert response.status_code == 422 and "router password" in response.json()["detail"]
        rig.routers.assert_not_called()
        response = connect(client, h, router_url="http://192.168.1.99", router_password="new", camera_username="local-user")
        assert response.status_code == 422 and "camera password" in response.json()["detail"]


def test_active_recording_is_not_interrupted(rig, monkeypatch):
    app = create_app(rig.settings)
    with TestClient(app, base_url=ORIGIN) as client:
        h = headers(client)
        app.state.recordings.active_id = "a" * 32
        try:
            response = connect(client, h, router_url=ROUTER, router_password="x", **ACCOUNT)
        finally:
            app.state.recordings.active_id = None
        assert response.status_code == 409 and "recording" in response.json()["detail"]
        rig.restart.assert_not_called()


@pytest.mark.parametrize("path", [CONNECT, FIND])
def test_setup_actions_require_session_origin_and_csrf(rig, path):
    with TestClient(create_app(rig.settings), base_url=ORIGIN) as client:
        assert client.post(path, json={}, headers={"Origin": ORIGIN}).status_code == 401
        h = headers(client)
        assert client.post(path, json={}, headers={"Origin": ORIGIN}).status_code == 403
        assert client.post(path, json={}, headers={**h, "Origin": "http://other.invalid"}).status_code == 403
        rig.routers.assert_not_called()


def test_connect_requires_current_revision(rig):
    with TestClient(create_app(rig.settings), base_url=ORIGIN) as client:
        response = client.post(CONNECT, json={"router_url": ROUTER, **ACCOUNT}, headers={**headers(client), "If-Match": "9"})
        assert response.status_code == 412
        rig.routers.assert_not_called()


def test_scan_networks_are_private_24s_only():
    assert scan_networks("192.168.1.46", None, "8.8.8.8", "127.0.0.1", "homeserver.local", "192.168.1.9", "10.1.2.3") == [
        "192.168.1.0/24", "10.1.2.0/24"]


def test_find_router_scans_near_the_known_address_without_credentials(rig, monkeypatch):
    scan = Mock(return_value=[{"router_url": ROUTER, "access": "login_required"}])
    monkeypatch.setattr("camera_console.app.scan_routers", scan)
    with TestClient(create_app(rig.settings), base_url=ORIGIN) as client:
        h = headers(client)
        response = client.post(FIND, json={"near": "http://192.168.1.46"}, headers=h)
        assert response.status_code == 200 and response.json() == {"routers": [ROUTER]}
        scan.assert_called_once_with("192.168.1.0/24", workers=64)
        rig.routers.assert_not_called()
        response = client.post(FIND, json={}, headers=h)
        assert response.status_code == 422 and "address" in response.json()["detail"]
        assert client.post(FIND, json={"near": "http://8.8.8.8"}, headers=h).status_code == 422
        assert scan.call_count == 1


@pytest.mark.parametrize("status,reloads", [(404, True), (500, False), (None, False)])
def test_gateway_is_reloaded_only_when_running_with_an_old_camera(settings, monkeypatch, status, reloads):  # noqa: F811
    from urllib.error import HTTPError, URLError
    store = ConnectionStore(settings)
    calls = []

    class Opener:
        def open(self, request, timeout):
            calls.append((request.get_method(), request.full_url))
            if request.get_method() == "POST":
                return Mock(__enter__=Mock(), __exit__=Mock(return_value=False))
            raise HTTPError(request.full_url, status, "", {}, None) if status else URLError("down")
    monkeypatch.setattr("camera_console.connections.urllib.request.build_opener", lambda *a: Opener())
    store.reload_gateway()
    assert [url for method, url in calls if method == "POST"] == (["http://media:1984/api/restart"] if reloads else [])
