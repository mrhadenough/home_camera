import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from camera_console.app import create_app
from camera_console.auth import COOKIE, hash_password, token_hash
from camera_console.config import Settings

ORIGIN = "http://localhost:8080"
PASSWORD = "test-password-not-a-camera-credential"


@pytest.fixture
def settings(tmp_path):
    return Settings(ORIGIN, "admin", hash_password(PASSWORD), tmp_path / "console.sqlite3")


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        yield client


def sign_in(client):
    response = client.post("/api/login", json={"username": "admin", "password": PASSWORD},
                           headers={"Origin": ORIGIN})
    assert response.status_code == 200
    return response.json()["csrf_token"]


@pytest.mark.parametrize("path", ["session", "camera", "recordings", "events", "system"])
def test_private_routes_need_session(client, path):
    assert client.get(f"/api/{path}").status_code == 401


def test_health_is_not_camera_health(client):
    assert client.get("/api/health").json() == {"status": "ok", "mode": "demo"}


def test_demo_does_not_claim_hardware_support(client):
    sign_in(client)
    camera = client.get("/api/camera").json()
    assert camera["hardware_verified"] is False
    assert camera["connection"] == "not_configured"
    assert all(c["state"] == "unknown" for c in camera["capabilities"])
    assert camera["firmware"] is None
    assert client.get("/api/recordings").json() == {"items": [], "source": "server"}
    assert client.get("/api/events").json()["subscription"] == "not_configured"
    assert client.get("/api/system").json()["recording_armed"] is False


def test_password_and_validation_errors_are_generic(client):
    response = client.post("/api/login", json={"username": "admin", "password": "wrong"},
                           headers={"Origin": ORIGIN})
    assert response.status_code == 401
    response = client.post("/api/login", json={"username": "admin", "password": PASSWORD, "extra": PASSWORD},
                           headers={"Origin": ORIGIN})
    assert response.status_code == 422
    assert PASSWORD not in response.text


@pytest.mark.parametrize("origin", [None, "http://evil.example", "null", ORIGIN + ".evil"])
def test_login_rejects_missing_or_foreign_origin(client, origin):
    headers = {"Origin": origin} if origin else {}
    assert client.post("/api/login", json={"username": "admin", "password": PASSWORD},
                       headers=headers).status_code == 403


def test_cookie_and_csrf_logout(client):
    csrf = sign_in(client)
    cookie = client.cookies.get(COOKIE)
    assert client.get("/api/session").json()["csrf_token"] == csrf
    assert client.post("/api/logout", headers={"Origin": ORIGIN}).status_code == 403
    assert client.post("/api/logout", headers={"Origin": "http://evil.example", "X-CSRF-Token": csrf}).status_code == 403
    assert client.post("/api/logout", headers={"Origin": ORIGIN, "X-CSRF-Token": csrf}).status_code == 204
    client.cookies.set(COOKIE, cookie)
    assert client.get("/api/session").status_code == 401


def test_session_token_is_hashed_and_relogin_rotates(client, settings):
    response = client.post("/api/login", json={"username": "admin", "password": PASSWORD}, headers={"Origin": ORIGIN})
    header = response.headers["set-cookie"]
    assert "HttpOnly" in header and "SameSite=strict" in header and "Path=/api" in header
    first = client.cookies.get(COOKIE)
    sign_in(client)
    second = client.cookies.get(COOKIE)
    assert first != second
    with sqlite3.connect(settings.database) as db:
        rows = db.execute("SELECT token_hash FROM sessions").fetchall()
    assert rows == [(token_hash(second),)]
    assert second not in settings.database.read_bytes().decode(errors="replace")


def test_expired_session_is_rejected(client, settings):
    sign_in(client)
    with sqlite3.connect(settings.database) as db:
        db.execute("UPDATE sessions SET expires=?", (time.time() - 1,))
    assert client.get("/api/session").status_code == 401


def test_sessions_survive_restart_and_password_change_revokes(settings):
    with TestClient(create_app(settings), base_url=ORIGIN) as first:
        sign_in(first)
        cookie = first.cookies.get(COOKIE)
    with TestClient(create_app(settings), base_url=ORIGIN) as restarted:
        restarted.cookies.set(COOKIE, cookie)
        assert restarted.get("/api/session").status_code == 200
    changed = Settings(ORIGIN, "admin", hash_password("a-new-console-password"), settings.database)
    with TestClient(create_app(changed), base_url=ORIGIN) as rotated:
        rotated.cookies.set(COOKIE, cookie)
        assert rotated.get("/api/session").status_code == 401


def test_rate_limit(client):
    for _ in range(10):
        assert client.post("/api/login", json={"username": "bad", "password": "bad"},
                           headers={"Origin": ORIGIN}).status_code == 401
    response = client.post("/api/login", json={"username": "admin", "password": PASSWORD}, headers={"Origin": ORIGIN})
    assert response.status_code == 429
    assert response.headers["retry-after"] == "60"


def test_unknown_host_and_unimplemented_media_are_denied(client):
    assert client.get("/api/camera", headers={"Host": "evil.example"}).status_code == 400
    for path in ["/api/media", "/api/streams", "/api/ws", "/api/recordings/../../etc/passwd", "/docs", "/openapi.json"]:
        assert client.get(path).status_code == 404


def test_no_cache(client):
    assert client.get("/api/session").headers["cache-control"] == "no-store"


def test_oversize_body_even_if_chunked(client):
    def chunks():
        yield b'{"password":"'
        yield b"s" * 17000
        yield b'"}'
    response = client.post("/api/login", content=chunks(), headers={"Origin": ORIGIN})
    assert response.status_code == 413
    assert "sss" not in response.text

def test_maximum_unicode_password_fits_request(settings):
    password = "🔒" * 1024
    configured = Settings(ORIGIN, "admin", hash_password(password), settings.database)
    with TestClient(create_app(configured), base_url=ORIGIN) as client:
        response = client.post("/api/login", json={"username": "admin", "password": password},
                               headers={"Origin": ORIGIN})
        assert response.status_code == 200




@pytest.mark.parametrize("allow_insecure_http", [False, True])
def test_https_cookie(settings, allow_insecure_http):
    secure = Settings("https://camera.example", settings.username, settings.password_hash, settings.database,
                      allow_insecure_http=allow_insecure_http)
    with TestClient(create_app(secure), base_url=secure.origin) as client:
        response = client.post("/api/login", json={"username": "admin", "password": PASSWORD},
                               headers={"Origin": secure.origin})
        assert "Secure" in response.headers["set-cookie"]
        assert client.get("/api/session").status_code == 200


@pytest.mark.parametrize("origin", ["http://192.168.1.10:8080", "https://camera.example/", "ftp://camera.example", "https://user:pass@camera.example"])
def test_invalid_origins_fail_closed(settings, origin):
    with pytest.raises(ValueError):
        Settings(origin, settings.username, settings.password_hash, settings.database)


def test_non_demo_mode_fails_closed(monkeypatch):
    monkeypatch.setenv("CAMERA_MODE", "real")
    with pytest.raises(ValueError, match="CAMERA_MODE must be demo or live"):
        Settings.from_env()


@pytest.mark.parametrize("opt_in", [None, "0", "false", "true", "", "yes", "1"])
def test_lan_http_requires_explicit_environment_opt_in(settings, monkeypatch, tmp_path, opt_in):
    secret = tmp_path / "password_hash"
    secret.write_text(settings.password_hash)
    monkeypatch.setenv("CAMERA_MODE", "demo")
    monkeypatch.setenv("APP_ORIGIN", "http://tapo-console-web-1.homeserver.local")
    monkeypatch.setenv("APP_USERNAME", settings.username)
    monkeypatch.setenv("APP_DATABASE", str(settings.database))
    monkeypatch.setenv("APP_PASSWORD_HASH_FILE", str(secret))
    if opt_in is None:
        monkeypatch.delenv("APP_ALLOW_INSECURE_HTTP", raising=False)
    else:
        monkeypatch.setenv("APP_ALLOW_INSECURE_HTTP", opt_in)
    if opt_in != "1":
        with pytest.raises(ValueError, match="Non-loopback access requires HTTPS"):
            Settings.from_env()
        return

    configured = Settings.from_env()
    assert configured.allow_insecure_http is True
    with TestClient(create_app(configured), base_url=configured.origin) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/health", headers={"Host": "evil.example"}).status_code == 400
        for origin in [None, "null", "http://evil.example", configured.origin + ":8080",
                       configured.origin.replace("http:", "https:")]:
            headers = {"Origin": origin} if origin else {}
            assert client.post("/api/login", json={"username": "admin", "password": PASSWORD},
                               headers=headers).status_code == 403
        response = client.post("/api/login", json={"username": "admin", "password": PASSWORD},
                               headers={"Origin": configured.origin})
        assert response.status_code == 200
        cookie = response.headers["set-cookie"]
        assert "HttpOnly" in cookie and "SameSite=strict" in cookie
        assert "Secure" not in cookie
        assert client.get("/api/session").status_code == 200
        csrf = response.json()["csrf_token"]
        assert client.post("/api/logout", headers={"Origin": configured.origin}).status_code == 403
        assert client.post("/api/logout", headers={"Origin": configured.origin,
                                                  "X-CSRF-Token": csrf}).status_code == 204
        assert client.get("/api/session").status_code == 401


@pytest.mark.parametrize("origin", ["https://camera.example/", "ftp://camera.example",
                                    "https://user:pass@camera.example"])
def test_http_opt_in_does_not_allow_malformed_origins(settings, origin):
    with pytest.raises(ValueError):
        Settings(origin, settings.username, settings.password_hash, settings.database,
                 allow_insecure_http=True)
