"""Authenticated media and controls, using an in-memory gateway/camera only."""

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import replace
import json
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from camera_console.app import create_app
from camera_console.auth import COOKIE, hash_password
from camera_console.camera_config import CameraAccount
from camera_console.config import Settings

ORIGIN = "http://localhost:8080"
PASSWORD = "a-local-console-test-password"
MIME = 'video/mp4; codecs="avc1.640029,mp4a.40.2"'
INIT = {"type": "mse", "value": "avc1.640029,mp4a.40.2"}
WS_URL = "ws://localhost:8080/api/live/ws"


class FakeGateway:
    def __init__(self):
        self.packets = [json.dumps({"type": "mse", "value": MIME}), b"synthetic-fmp4-fragment"]
        self.connections = []
        self.sent = []
        self.fail = False

    @asynccontextmanager
    async def connect(self, uri, **kwargs):
        if self.fail:
            raise OSError("rtsp://private-user:private-password@camera.invalid/stream1")
        self.connections.append((uri, kwargs))
        packets = deque(self.packets)

        async def send(value):
            self.sent.append(json.loads(value))

        async def recv():
            if packets:
                return packets.popleft()
            await asyncio.Event().wait()

        yield SimpleNamespace(send=send, recv=recv)


@pytest.fixture
def rig(tmp_path):
    account = tmp_path / "camera.json"
    account.write_text(CameraAccount("rtsp://camera.invalid:8554/stream1", "private-user", "private-password").private_json())
    settings = Settings(ORIGIN, "admin", hash_password(PASSWORD), tmp_path / "sessions.sqlite3",
                        camera_mode="live", camera_account_file=account, media_gateway_url="http://gateway.test:1984")
    app = create_app(settings)
    gateway = FakeGateway()
    relay = app.state.media_relay
    relay.connector = gateway.connect
    relay.session_interval = 0.01
    with TestClient(app, base_url=ORIGIN) as client:
        yield client, relay, gateway, settings


def login(client):
    response = client.post("/api/login", json={"username": "admin", "password": PASSWORD}, headers={"Origin": ORIGIN})
    assert response.status_code == 200
    return {"Origin": ORIGIN, "X-CSRF-Token": response.json()["csrf_token"]}


def assert_close(ws, code):
    with pytest.raises(WebSocketDisconnect) as error:
        ws.receive_text()
    assert error.value.code == code


def test_unauthorized_stream_and_missing_foreign_origin_never_reach_gateway(rig):
    client, _, gateway, _ = rig
    with client.websocket_connect(WS_URL, headers={"Origin": ORIGIN}) as ws:
        assert_close(ws, 4401)
    login(client)
    for origin in [None, "null", "http://evil.example", "https://localhost:8080", ORIGIN + ".evil"]:
        with client.websocket_connect(WS_URL, headers={"Origin": origin} if origin else {}) as ws:
            assert_close(ws, 4403)
    assert gateway.connections == []


def test_stream_only_uses_fixed_source_and_reports_observed_codecs_without_secrets(rig):
    client, relay, gateway, _ = rig
    login(client)
    initial = client.get("/api/camera").json()
    assert initial["mode"] == "live" and initial["hardware_verified"] is False
    assert next(c for c in initial["capabilities"] if c["id"] == "live_video")["state"] == "unknown"
    with client.websocket_connect(WS_URL, headers={"Origin": ORIGIN}) as ws:
        ws.send_json(INIT)
        assert ws.receive_json() == {"type": "mse", "value": MIME}
        assert ws.receive_bytes() == b"synthetic-fmp4-fragment"
        status = client.get("/api/camera").json()
        assert status["connection"] == "online"
        assert next(c for c in status["capabilities"] if c["id"] == "audio")["state"] == "supported"
        assert "private-" not in json.dumps(status)
    assert gateway.connections[0][0] == relay.upstream
    assert relay.upstream.startswith("ws://gateway.test:1984/api/ws?src=camera_")
    assert gateway.connections[0][1]["proxy"] is None
    assert gateway.sent == [INIT]
    assert relay.camera.viewers == 0
    assert client.get("/api/health").json() == {"status": "ok", "mode": "live"}
    assert client.get("/api/system").json()["camera_configured"] is True


def test_logout_revokes_active_stream_not_just_new_handshakes(rig):
    client, relay, _, _ = rig
    headers = login(client)
    with client.websocket_connect(WS_URL, headers={"Origin": ORIGIN}) as ws:
        ws.send_json(INIT)
        ws.receive_json()
        ws.receive_bytes()
        assert client.post("/api/logout", headers=headers).status_code == 204
        assert_close(ws, 4401)
    assert relay.camera.viewers == 0


def test_expired_session_cannot_open_stream(rig):
    client, relay, gateway, _ = rig
    login(client)
    token = client.cookies.get(COOKIE)
    with relay.sessions.connect() as db:
        db.execute("UPDATE sessions SET expires=0")
    assert relay.sessions.csrf(token) is None
    with client.websocket_connect(WS_URL, headers={"Origin": ORIGIN}) as ws:
        assert_close(ws, 4401)
    assert gateway.connections == []


@pytest.mark.parametrize("message", [
    {"type": "webrtc", "value": "offer"},
    {"type": "mse", "value": "avc1.640029", "src": "rtsp://evil.example"},
    {"type": "mse", "value": "mp4a.40.2"},
    {"type": "mse", "value": "avc1.640029&src=evil"},
    {"type": "mse", "value": "x" * 1025}, [], None,
])
def test_only_bounded_codec_negotiation_is_accepted(rig, message):
    client, _, gateway, _ = rig
    login(client)
    with client.websocket_connect(WS_URL, headers={"Origin": ORIGIN}) as ws:
        ws.send_json(message)
        assert ws.receive_json()["type"] == "error"
        assert_close(ws, 1008)
    assert gateway.connections == []


def test_query_parameters_and_extra_client_commands_are_rejected(rig):
    client, _, gateway, _ = rig
    login(client)
    with client.websocket_connect(WS_URL + "?src=other", headers={"Origin": ORIGIN}) as ws:
        assert_close(ws, 4403)
    assert gateway.connections == []
    with client.websocket_connect(WS_URL, headers={"Origin": ORIGIN}) as ws:
        ws.send_json(INIT)
        ws.receive_json()
        ws.receive_bytes()
        ws.send_json({"type": "exec", "value": "not-allowed"})
        assert ws.receive_json()["type"] == "error"
        assert_close(ws, 1008)


@pytest.mark.parametrize("failure", ["connect", "upstream", "audio_only", "binary_first"])
def test_gateway_failures_are_generic_and_never_forward_credentials(rig, failure):
    client, _, gateway, _ = rig
    login(client)
    if failure == "connect":
        gateway.fail = True
    elif failure == "upstream":
        gateway.packets = [json.dumps({"type": "error", "value": "rtsp://private-user:private-password@camera.invalid"})]
    elif failure == "audio_only":
        gateway.packets = [json.dumps({"type": "mse", "value": 'video/mp4; codecs="mp4a.40.2"'})]
    else:
        gateway.packets = [b"unexpected"]
    with client.websocket_connect(WS_URL, headers={"Origin": ORIGIN}) as ws:
        error = ws.receive_json()
        assert error["type"] == "error"
        assert "private-" not in json.dumps(error)
        assert_close(ws, 1011)


def test_viewer_count_is_bounded(rig):
    client, relay, gateway, _ = rig
    login(client)
    relay.slots = asyncio.Semaphore(0)
    with client.websocket_connect(WS_URL, headers={"Origin": ORIGIN}) as ws:
        assert "Viewer limit" in ws.receive_json()["value"]
        assert_close(ws, 1013)
    assert gateway.connections == []


def test_demo_mode_has_no_stream_or_motion_even_for_authenticated_user(rig):
    _, _, _, settings = rig
    app = create_app(replace(settings, camera_mode="demo"))
    with TestClient(app, base_url=ORIGIN) as client:
        headers = login(client)
        with client.websocket_connect(WS_URL, headers={"Origin": ORIGIN}) as ws:
            assert ws.receive_json()["type"] == "error"
            assert_close(ws, 4404)
        assert client.post("/api/ptz", json={"action": "left"}, headers=headers).status_code == 503


def fake_onvif(camera):
    calls = []
    result = SimpleNamespace(model="C200C", hardware_version="V5", firmware="test-firmware",
                             ptz_supported=True, ptz_reason="ONVIF reports bounded continuous pan/tilt.")
    camera.onvif = SimpleNamespace(probe=lambda: result,
                                   move=lambda direction, duration: calls.append((direction, duration)),
                                   stop=lambda: calls.append(("stop",)))
    return calls


def test_ptz_requires_session_origin_csrf_and_validated_bounded_direction(rig):
    client, relay, _, _ = rig
    calls = fake_onvif(relay.camera)
    path = "/api/ptz"
    assert client.post(path, json={"action": "left"}, headers={"Origin": ORIGIN}).status_code == 401
    headers = login(client)
    assert client.post(path, json={"action": "left"}, headers={"Origin": ORIGIN}).status_code == 403
    assert client.post(path, json={"action": "left"}, headers={**headers, "Origin": "http://evil.example"}).status_code == 403
    for payload in [{"action": "reboot"}, {"action": "left", "duration_ms": 501},
                    {"action": "left", "duration_ms": True}, {"action": "left", "duration_ms": 99},
                    {"action": "left", "url": "http://evil.example"}]:
        assert client.post(path, json=payload, headers=headers).status_code == 422
    assert calls == []
    status = client.get("/api/camera").json()
    assert status["model"] == "C200C" and status["hardware_verified"] is False
    assert calls == []  # Discovery must never move or stop the camera.
    response = client.post(path, json={"action": "left", "duration_ms": 250}, headers=headers)
    assert response.status_code == 200 and response.json()["status"] == "accepted"
    assert calls == [("left", 250)]
    assert client.post(path, json={"action": "stop"}, headers=headers).status_code == 200
    assert calls[-1] == ("stop",)


def test_onvif_failure_does_not_disable_streaming_or_leak_details(rig):
    client, relay, _, _ = rig
    headers = login(client)
    calls = fake_onvif(relay.camera)

    def fail():
        raise OSError("private-password in raw SOAP fault")

    relay.camera.onvif.probe = fail
    status = client.get("/api/camera").json()
    assert next(c for c in status["capabilities"] if c["id"] == "ptz")["state"] == "temporarily_unavailable"
    assert "private-password" not in json.dumps(status)
    response = client.post("/api/ptz", json={"action": "left"}, headers=headers)
    assert response.status_code == 502 and "private-password" not in response.text
    assert calls == []
    with client.websocket_connect(WS_URL, headers={"Origin": ORIGIN}) as ws:
        ws.send_json(INIT)
        ws.receive_json()
        assert ws.receive_bytes() == b"synthetic-fmp4-fragment"


def test_idle_negotiation_is_closed_on_logout_before_upstream_access(rig):
    client, _, gateway, _ = rig
    headers = login(client)
    with client.websocket_connect(WS_URL, headers={"Origin": ORIGIN}) as ws:
        assert client.post("/api/logout", headers=headers).status_code == 204
        assert_close(ws, 4401)
    assert gateway.connections == []


def test_logout_cancels_pending_upstream_handshake(rig):
    client, relay, _, _ = rig
    headers = login(client)
    started, cancelled = threading.Event(), threading.Event()

    @asynccontextmanager
    async def blocked_connect(*args, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
            yield None
        finally:
            cancelled.set()

    relay.connector = blocked_connect
    with client.websocket_connect(WS_URL, headers={"Origin": ORIGIN}) as ws:
        ws.send_json(INIT)
        assert started.wait(1)
        assert client.post("/api/logout", headers=headers).status_code == 204
        assert_close(ws, 4401)
    assert cancelled.wait(1)


def test_motion_never_queues_behind_rediscovery(rig, monkeypatch):
    _, relay, _, _ = rig
    calls = fake_onvif(relay.camera)
    relay.camera.identity = relay.camera.onvif.probe()
    monkeypatch.setattr(relay.camera, "probe", lambda: pytest.fail("a movement must not wait for discovery"))
    assert relay.camera.command("left", 250)["status"] == "accepted"
    assert calls == [("left", 250)]
