"""Runtime preferences and discovery recovery, without real camera traffic."""
from dataclasses import replace
from types import SimpleNamespace
import os
import time

from fastapi.testclient import TestClient
import pytest

from camera_console.app import create_app
from camera_console.auth import hash_password
from camera_console.camera_config import CameraAccount
from camera_console.config import Settings
from camera_console.live_camera import LiveCamera
from camera_console.onvif import OnvifBusy

ORIGIN = "http://localhost:8080"


@pytest.fixture
def settings(tmp_path):
    account = tmp_path / "camera.json"
    account.write_text(CameraAccount("rtsp://camera.invalid/stream1", "user", "secret",
                                    onvif_url="http://camera.invalid:2020/onvif/device_service").private_json())
    return Settings(ORIGIN, "admin", hash_password("password"), tmp_path / "console.sqlite3",
                    disable_auth=True, camera_mode="live", camera_account_file=account,
                    recording_directory=tmp_path / "recordings")


def headers(client):
    csrf = client.post("/api/session", headers={"Origin": ORIGIN}).json()["csrf_token"]
    return {"Origin": ORIGIN, "X-CSRF-Token": csrf}


def save(client, values, h):
    revision = client.get("/api/settings").json()["revision"]
    return client.put("/api/settings", json=values, headers={**h, "If-Match": str(revision)})


def wait_for(check):
    deadline = time.monotonic() + 2
    while not check():
        assert time.monotonic() < deadline
        time.sleep(0.005)


def fake_events(app):
    consumer = app.state.events
    def run():
        consumer.state = "subscribed"
        consumer.wake.wait()
    consumer._run = run
    return consumer


@pytest.mark.parametrize("override, expected", [(None, 1.0), ("0.3", 0.3)])
def test_environment_velocity_defaults_to_full_speed_and_allows_override(settings, tmp_path, monkeypatch, override, expected):
    secret = tmp_path / "console-hash"
    secret.write_text(settings.password_hash)
    for key, value in {"APP_PASSWORD_HASH_FILE": str(secret), "CAMERA_MODE": "demo", "APP_ORIGIN": ORIGIN,
                       "ESP32_ROUTER_URL": "", "CAMERA_IPV4": "", "RECORDING_DIRECTORY": ""}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("PTZ_VELOCITY", raising=False)
    if override is not None:
        monkeypatch.setenv("PTZ_VELOCITY", override)
    assert Settings.from_env().ptz_velocity == expected



@pytest.mark.parametrize("origin", [
    "http://user:pass@router.invalid:1024", "http://router.invalid:1024/admin", "http://router.invalid:1024/",
    "http://router.invalid:1024?url=other", "http://router.invalid:1024#fragment", "ftp://router.invalid:1024",
    "http://router.invalid:0", "http://router.invalid:65536", None, True,
])
def test_invalid_subscription_origin_fails_closed(settings, origin):
    with pytest.raises(ValueError):
        replace(settings, onvif_events_origin=origin)


def test_explicit_subscription_origin_can_be_loaded_from_environment(settings, tmp_path, monkeypatch):
    secret = tmp_path / "console-hash"
    secret.write_text(settings.password_hash)
    for key, value in {"APP_PASSWORD_HASH_FILE": str(secret), "CAMERA_MODE": "demo", "APP_ORIGIN": ORIGIN,
                       "ESP32_ROUTER_URL": "", "CAMERA_IPV4": "", "RECORDING_DIRECTORY": "",
                       "ONVIF_EVENTS_ORIGIN": "http://router.invalid:1024"}.items():
        monkeypatch.setenv(key, value)
    assert Settings.from_env().onvif_events_origin == "http://router.invalid:1024"


def test_runtime_toggles_restart_consumer_and_persist_over_legacy_env(settings):
    app = create_app(settings)
    consumer = fake_events(app)
    with TestClient(app, base_url=ORIGIN) as client:
        h = headers(client)
        initial = client.get("/api/settings").json()
        assert initial["availability"] == {"events": True, "recording": True, "ptz": True, "slack": False}
        values = initial["values"]
        assert values["ptz_velocity"] == 1.0
        assert app.state.media_relay.camera.onvif._velocity == 1.0
        assert not values["onvif_events_enabled"] and consumer.thread is None
        values.update(onvif_events_enabled=True, motion_recording_enabled=True, ptz_velocity=0.6)
        assert save(client, values, h).status_code == 200
        wait_for(lambda: consumer.motion_listening())
        first = consumer.thread
        assert app.state.media_relay.camera.onvif._velocity == 0.6
        assert app.state.recordings.settings.motion_recording_enabled
        values.update(onvif_events_enabled=False, motion_recording_enabled=False)
        assert save(client, values, h).status_code == 200
        assert not first.is_alive() and consumer.thread is None
        values.update(onvif_events_enabled=True)
        assert save(client, values, h).status_code == 200
        wait_for(lambda: consumer.state == "subscribed")
        assert consumer.thread is not first
        values.update(recording_enabled=False, onvif_events_enabled=False, recording_retention_days=12)
        assert save(client, values, h).status_code == 200
        assert client.get("/api/recording").json()["state"] == "disabled"
        assert app.state.recordings.motion() == "disabled"
    # Saved preferences, not environment defaults, govern subsequent startups.
    app = create_app(replace(settings, onvif_events_enabled=True, motion_recording_enabled=True))
    fake_events(app)
    with TestClient(app, base_url=ORIGIN) as client:
        headers(client)
        assert client.get("/api/settings").json()["values"] == values
        assert app.state.events.thread is None


@pytest.mark.parametrize("change", [
    {"onvif_events_enabled": "1"}, {"motion_recording_enabled": True},
    {"ptz_velocity": True}, {"ptz_velocity": 1.1}, {"recording_max_seconds": 0},
    {"recording_retention_days": 0}, {"recording_storage_max_bytes": 1024},
    {"recording_min_free_bytes": -1}, {"disable_auth": True}, {"recording_directory": "/tmp"},
    {"onvif_events_origin": "http://router.invalid:1024"},
])
def test_invalid_or_deployment_settings_rejected_without_side_effects(settings, change):
    app = create_app(settings)
    with TestClient(app, base_url=ORIGIN) as client:
        h = headers(client)
        before = client.get("/api/settings").json()["values"]
        assert client.put("/api/settings", json={**before, **change}, headers=h).status_code == 422
        assert client.get("/api/settings").json()["values"] == before
        assert app.state.events.thread is None


def test_settings_require_session_origin_and_csrf(settings):
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        assert client.get("/api/settings").status_code == 401
        h = headers(client)
        values = client.get("/api/settings").json()["values"]
        assert client.put("/api/settings", json=values).status_code == 403
        assert client.put("/api/settings", json=values, headers={"Origin": ORIGIN}).status_code == 403
        assert client.put("/api/settings", json=values, headers={**h, "Origin": "http://evil.invalid"}).status_code == 403


def test_unconfigured_features_cannot_be_enabled(settings):
    with TestClient(create_app(replace(settings, camera_mode="demo", recording_directory=None)), base_url=ORIGIN) as client:
        h = headers(client)
        values = client.get("/api/settings").json()["values"]
        assert save(client, {**values, "recording_enabled": True}, h).status_code == 409
        assert save(client, {**values, "onvif_events_enabled": True}, h).status_code == 409


class Worker:
    def available(self):
        return True

    def record(self, fd, stop, started, check, max_bytes):
        os.write(fd, b"fixture media")
        started()
        stop.wait(2)
        return True

    def verify(self, fd):
        return 1


def test_changed_motion_flows_through_event_history_to_ready_recording(settings):
    import xml.etree.ElementTree as ET
    from camera_console.events import normalize, WSNT
    from camera_console.onvif import TT
    app = create_app(settings)
    app.state.recordings.worker = Worker()
    consumer = fake_events(app)
    with TestClient(app, base_url=ORIGIN) as client:
        h = headers(client)
        values = client.get("/api/settings").json()["values"]
        values.update(onvif_events_enabled=True, motion_recording_enabled=True)
        assert save(client, values, h).status_code == 200
        wait_for(consumer.motion_listening)
        assert client.get("/api/system").json()["recording_armed"]
        notification = ET.fromstring(f'''<root xmlns:w="{WSNT}" xmlns:t="{TT}">
          <w:NotificationMessage><w:Topic>RuleEngine/CellMotionDetector/Motion</w:Topic>
          <w:Message><t:Message UtcTime="2026-01-01T00:00:00Z" PropertyOperation="Changed">
          <t:Data><t:SimpleItem Name="IsMotion" Value="true"/></t:Data>
          </t:Message></w:Message></w:NotificationMessage></root>''')
        consumer._save(normalize(notification))
        assert client.get("/api/events").json()["motion_recording"]["last_result"] == "started"
        wait_for(lambda: client.get("/api/recording").json()["state"] == "recording")
        assert client.post("/api/recording", json={"action": "stop"}, headers=h).status_code == 200
        wait_for(lambda: app.state.recordings.active_id is None)
        clip = client.get("/api/recordings?reason=motion").json()["items"][0]
        assert clip["reason"] == "motion" and clip["state"] == "ready"
        assert client.get(f"/api/recordings/{clip['id']}/media").status_code == 200



def test_active_policy_guard_and_turning_recording_off_stops_clip(settings):
    app = create_app(settings)
    app.state.recordings.worker = Worker()
    with TestClient(app, base_url=ORIGIN) as client:
        h = headers(client)
        values = client.get("/api/settings").json()["values"]
        assert client.post("/api/recording", json={"action": "start"}, headers=h).status_code == 200
        assert save(client, {**values, "recording_max_seconds": 10}, h).status_code == 409
        assert client.get("/api/settings").json()["values"] == values
        values["recording_enabled"] = False
        assert save(client, values, h).status_code == 200
        wait_for(lambda: app.state.recordings.active_id is None)
        assert client.post("/api/recording", json={"action": "start"}, headers=h).status_code == 503
        assert client.get("/api/recordings").json()["items"][0]["state"] == "ready"
        values.update(recording_enabled=True, recording_max_seconds=10)
        assert save(client, values, h).status_code == 200
        assert client.get("/api/recording").json()["max_duration_seconds"] == 10

def test_stale_settings_cannot_rearm_recording(settings):
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        h = headers(client)
        before = client.get("/api/settings").json()
        off = {**before["values"], "recording_enabled": False}
        assert save(client, off, h).status_code == 200
        stale = {**before["values"], "ptz_velocity": 0.7}
        assert client.put("/api/settings", json=stale, headers={**h, "If-Match": str(before["revision"])}).status_code == 412
        assert client.put("/api/settings", json=stale, headers=h).status_code == 412
        assert client.get("/api/settings").json()["values"] == off




def test_timed_out_consumer_cannot_be_revived_by_clearing_cancel(settings):
    consumer = create_app(settings).state.events
    class Stuck:
        alive = True
        def join(self, **kwargs):
            pass
        def is_alive(self):
            return self.alive
    old = Stuck()
    consumer.thread = old
    consumer.wake.set()
    enabled = SimpleNamespace(onvif_events_enabled=True, motion_recording_enabled=False)
    with pytest.raises(RuntimeError, match="did not stop"):
        consumer.configure(enabled)
    assert consumer.wake.is_set() and not consumer.enabled
    old.alive = False
    consumer._run = lambda: consumer.wake.wait()
    consumer.configure(enabled)
    assert consumer.enabled and consumer.thread is not old and not consumer.wake.is_set()
    consumer.stop()


def test_event_initialization_failure_can_retry_without_toggling_off(settings, monkeypatch):
    app = create_app(settings)
    consumer = fake_events(app)
    with TestClient(app, base_url=ORIGIN) as client:
        h = headers(client)
        values = client.get("/api/settings").json()["values"]
        values["onvif_events_enabled"] = True
        start = consumer.start
        monkeypatch.setattr(consumer, "start", lambda: setattr(consumer, "state", "unavailable"))
        assert save(client, values, h).status_code == 503
        assert client.get("/api/events").json()["subscription"] == "unavailable"
        monkeypatch.setattr(consumer, "start", start)
        assert save(client, values, h).status_code == 200
        wait_for(lambda: consumer.state == "subscribed")



def test_failed_discovery_recovers_after_short_cache_without_moving(settings, monkeypatch):
    camera = LiveCamera(settings)
    now = [100.0]
    monkeypatch.setattr("camera_console.live_camera.time.monotonic", lambda: now[0])
    calls = []
    identity = SimpleNamespace(ptz_supported=True, ptz_reason="Supported", model="test")
    def probe():
        calls.append(True)
        if len(calls) == 1:
            raise OSError("private device error")
        return identity
    camera.onvif = SimpleNamespace(probe=probe)
    assert next(c for c in camera.status().capabilities if c.id == "ptz").state == "temporarily_unavailable"
    now[0] += 1
    camera.status()
    assert len(calls) == 1
    now[0] += 1.1
    assert next(c for c in camera.status().capabilities if c.id == "ptz").state == "supported"
    assert len(calls) == 2
    # A busy transport during a later refresh does not erase known support.
    now[0] += 31
    def busy():
        raise OnvifBusy()
    camera.onvif.probe = busy
    camera.status()
    assert camera.identity is identity and not camera.probe_failed
