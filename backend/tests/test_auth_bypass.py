"""Passwordless console bootstrap still enforces sessions, Origin, CSRF and revocation."""

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import replace
import json
import sqlite3
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from camera_console.app import create_app
from camera_console.auth import COOKIE, hash_password
from camera_console.camera_config import CameraAccount
from camera_console.config import Settings

ORIGIN = "http://localhost:8080"


@pytest.fixture
def settings(tmp_path):
    return Settings(ORIGIN, "admin", hash_password("test-console-password"), tmp_path / "sessions.sqlite3")


def bootstrap(client):
    response = client.post("/api/session", headers={"Origin": ORIGIN})
    assert response.status_code == 200
    return response


def test_login_bypass_is_default_off_and_bootstrap_keeps_get_read_only(settings):
    assert settings.disable_auth is False
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        assert client.get("/api/session").status_code == 401
        assert client.post("/api/session", headers={"Origin": ORIGIN}).status_code == 401
        assert COOKIE not in client.cookies
    with TestClient(create_app(replace(settings, disable_auth=True)), base_url=ORIGIN) as client:
        assert client.get("/api/session").status_code == 401
        assert COOKIE not in client.cookies
        response = bootstrap(client)
        assert response.json()["auth_disabled"] is True
        cookie = client.cookies.get(COOKIE)
        csrf = response.json()["csrf_token"]
        assert client.get("/api/session").json() == response.json()
        reused = bootstrap(client)
        assert "set-cookie" not in reused.headers
        assert client.cookies.get(COOKIE) == cookie and reused.json()["csrf_token"] == csrf
        assert client.get("/api/camera").status_code == 200
        assert "HttpOnly" in response.headers["set-cookie"] and "SameSite=strict" in response.headers["set-cookie"]


@pytest.mark.parametrize("value", [None, "0", "false", "true", "yes", "", "1"])
def test_only_literal_environment_one_disables_login(settings, tmp_path, monkeypatch, value):
    secret = tmp_path / "console_hash"
    secret.write_text(settings.password_hash)
    monkeypatch.setenv("APP_PASSWORD_HASH_FILE", str(secret))
    monkeypatch.setenv("APP_ORIGIN", ORIGIN)
    monkeypatch.setenv("APP_ALLOW_INSECURE_HTTP", "0")
    monkeypatch.setenv("CAMERA_MODE", "demo")
    monkeypatch.delenv("ESP32_ROUTER_URL", raising=False)
    monkeypatch.delenv("CAMERA_IPV4", raising=False)
    if value is None:
        monkeypatch.delenv("APP_DISABLE_AUTH", raising=False)
    else:
        monkeypatch.setenv("APP_DISABLE_AUTH", value)
    assert Settings.from_env().disable_auth is (value == "1")


def test_non_boolean_settings_do_not_accidentally_bypass_login(settings):
    with pytest.raises(ValueError, match="authentication flag"):
        replace(settings, disable_auth="false")


@pytest.mark.parametrize("origin", [None, "null", "http://evil.example", ORIGIN + ".evil"])
def test_passwordless_bootstrap_rejects_missing_or_foreign_origin(settings, origin):
    with TestClient(create_app(replace(settings, disable_auth=True)), base_url=ORIGIN) as client:
        assert client.post("/api/session", headers={"Origin": origin} if origin else {}).status_code == 403
        assert COOKIE not in client.cookies


def test_passwordless_mode_still_requires_csrf_host_and_revokeable_session(settings):
    with TestClient(create_app(replace(settings, disable_auth=True)), base_url=ORIGIN) as client:
        response = bootstrap(client)
        csrf, cookie = response.json()["csrf_token"], client.cookies.get(COOKIE)
        assert client.post("/api/logout", headers={"Origin": ORIGIN}).status_code == 403
        assert client.post("/api/logout", headers={"Origin": "http://evil.example", "X-CSRF-Token": csrf}).status_code == 403
        assert client.get("/api/camera", headers={"Host": "evil.example"}).status_code == 400
        assert client.post("/api/logout", headers={"Origin": ORIGIN, "X-CSRF-Token": csrf}).status_code == 204
        client.cookies.set(COOKIE, cookie, domain="localhost.local", path="/api")
        assert client.get("/api/session").status_code == 401
        assert bootstrap(client).json()["csrf_token"] != csrf
        with sqlite3.connect(settings.database) as db:
            db.execute("UPDATE sessions SET expires=?", (time.time() - 1,))
        assert client.get("/api/session").status_code == 401


def test_switching_auth_mode_both_directions_revokes_previous_cookies(settings):
    disabled = replace(settings, disable_auth=True)
    with TestClient(create_app(disabled), base_url=ORIGIN) as client:
        bootstrap(client)
        passwordless_cookie = client.cookies.get(COOKIE)
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        client.cookies.set(COOKIE, passwordless_cookie, domain="localhost.local", path="/api")
        assert client.get("/api/session").status_code == 401
        assert client.post("/api/session", headers={"Origin": ORIGIN}).status_code == 401
        assert client.post("/api/login", json={"username": "admin", "password": "test-console-password"},
                           headers={"Origin": ORIGIN}).status_code == 200
        authenticated_cookie = client.cookies.get(COOKIE)
        assert "auth_disabled" not in client.get("/api/session").json()
    with TestClient(create_app(disabled), base_url=ORIGIN) as client:
        client.cookies.set(COOKIE, authenticated_cookie, domain="localhost.local", path="/api")
        assert client.get("/api/session").status_code == 401


def test_passwordless_live_ptz_and_websocket_keep_existing_protections(settings, tmp_path):
    account = tmp_path / "camera.json"
    account.write_text(CameraAccount("rtsp://camera.invalid:8554/stream1", "private-user", "private-password").private_json())
    app = create_app(replace(settings, disable_auth=True, camera_mode="live", camera_account_file=account))
    relay = app.state.media_relay
    relay.session_interval = 0.01
    movements = []
    relay.camera.onvif = SimpleNamespace(
        set_velocity=lambda value: None,
        probe=lambda: SimpleNamespace(model="C200C", hardware_version="5.0", firmware="fixture",
                                      ptz_supported=True, ptz_reason="fixture"),
        move=lambda direction, duration: movements.append((direction, duration)), stop=lambda: movements.append(("stop",)))
    connections = []
    @asynccontextmanager
    async def gateway(*args, **kwargs):
        connections.append(True)
        packets = deque([json.dumps({"type": "mse", "value": 'video/mp4; codecs="avc1.640029"'}), b"fixture"])
        async def send(value):
            pass
        async def recv():
            if packets:
                return packets.popleft()
            await asyncio.Event().wait()
        yield SimpleNamespace(send=send, recv=recv)
    relay.connector = gateway
    url = "ws://localhost:8080/api/live/ws"
    with TestClient(app, base_url=ORIGIN) as client:
        with client.websocket_connect(url, headers={"Origin": ORIGIN}) as ws:
            with pytest.raises(WebSocketDisconnect) as error:
                ws.receive_text()
            assert error.value.code == 4401
        csrf = bootstrap(client).json()["csrf_token"]
        assert client.get("/api/camera").status_code == 200
        headers = {"Origin": ORIGIN, "X-CSRF-Token": csrf}
        assert client.post("/api/ptz", json={"action": "left"}, headers={"Origin": ORIGIN}).status_code == 403
        assert client.post("/api/ptz", json={"action": "left"}, headers={**headers, "Origin": "http://evil.example"}).status_code == 403
        assert movements == []
        assert client.post("/api/ptz", json={"action": "left"}, headers=headers).status_code == 200
        assert movements == [("left", 250)]
        with client.websocket_connect(url, headers={"Origin": "http://evil.example"}) as ws:
            with pytest.raises(WebSocketDisconnect) as error:
                ws.receive_text()
            assert error.value.code == 4403
        assert connections == []
        with client.websocket_connect(url, headers={"Origin": ORIGIN}) as ws:
            ws.send_json({"type": "mse", "value": "avc1.640029"})
            ws.receive_json()
            assert ws.receive_bytes() == b"fixture"
            assert client.post("/api/logout", headers=headers).status_code == 204
            with pytest.raises(WebSocketDisconnect) as error:
                ws.receive_text()
            assert error.value.code == 4401
