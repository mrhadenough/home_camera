"""Recording lifecycle/security tests: dummy workers or loopback synthetic media only."""

from dataclasses import replace
import json
import os
import fcntl
from pathlib import Path
import sqlite3
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from camera_console.app import create_app
from camera_console.auth import hash_password
from camera_console.camera_config import CameraAccount, write_private
from camera_console.config import Settings
from camera_console.recordings import FFmpegWorker, Recordings, RecordingError, WorkerError

ORIGIN = "http://localhost:8080"


class FakeWorker:
    def __init__(self):
        self.fail = False
        self.bad_verify = False
        self.entered = threading.Event()
        self.release_verify = threading.Event()
        self.release_verify.set()
        self.starts = 0

    def available(self):
        return True

    def record(self, fd, stop, started, check, max_bytes):
        self.starts += 1
        self.entered.set()
        if self.fail:
            raise WorkerError("secret upstream URL")
        os.write(fd, b"fixture-media-0123456789")
        started()
        while not stop.wait(0.01):
            check()
        return True

    def verify(self, fd):
        assert self.release_verify.wait(2)
        if self.bad_verify:
            raise WorkerError("secret probe output")
        return 1.0


@pytest.fixture
def settings(tmp_path):
    account = tmp_path / "camera.json"
    write_private(account, CameraAccount("rtsp://camera.invalid/stream1", "fixture-user", "fixture-password").private_json())
    return Settings(ORIGIN, "admin", hash_password("fixture-console"), tmp_path / "auth.sqlite3",
                    camera_mode="live", camera_account_file=account,
                    recording_directory=tmp_path / "recordings", recording_min_free_bytes=0)


@pytest.fixture
def recorder(settings):
    worker = FakeWorker()
    service = Recordings(settings, worker)
    service.initialize()
    assert service.initialized
    yield service, worker
    worker.release_verify.set()
    service.shutdown()


def finished(service, timeout=3):
    service.thread.join(timeout)
    assert not service.thread.is_alive()
    return service.list()["items"][0]


def make_ready(service, worker):
    item = service.change("start")["active"]
    assert worker.entered.wait(1)
    service.change("stop")
    assert finished(service)["state"] == "ready"
    return item["id"]


def test_manual_lifecycle_is_idempotent_and_does_not_capture_at_startup(recorder):
    service, worker = recorder
    assert service.status()["state"] == "idle" and worker.starts == 0
    first = service.change("start")["active"]
    assert service.change("start")["active"]["id"] == first["id"]
    assert worker.entered.wait(1)
    with pytest.raises(RecordingError) as error:
        service.delete(first["id"])
    assert error.value.status == 409
    worker.release_verify.clear()
    assert service.change("stop")["state"] == "finalizing"
    assert service.change("stop")["active"]["id"] == first["id"]
    with pytest.raises(RecordingError):
        service.change("start")
    worker.release_verify.set()
    ready = finished(service)
    assert ready["state"] == "ready" and ready["size_bytes"] > 0 and ready["duration_seconds"] == 1
    assert ready["ended_at"] >= ready["started_at"]
    assert worker.starts == 1 and service.status()["active"] is None
    assert not any(key in ready for key in ("path", "url", "source"))
    service.change("stop")
    assert service.status()["state"] == "idle"


@pytest.mark.parametrize("phase", ["record", "verify", "disk"])
def test_failed_workers_or_disk_pressure_never_become_ready(recorder, monkeypatch, phase):
    service, worker = recorder
    worker.fail = phase == "record"
    worker.bad_verify = phase == "verify"
    service.change("start")
    assert worker.entered.wait(1)
    if phase == "disk":
        monkeypatch.setattr(service, "_free", lambda: 0)
    else:
        service.change("stop")
    row = finished(service)
    assert row["state"] == "failed" and "secret" not in json.dumps(row)
    with pytest.raises(RecordingError):
        service.media(row["id"])


def test_terminal_state_is_atomic_and_old_cleanup_cannot_clear_a_new_recording(recorder, monkeypatch):
    service, worker = recorder
    closed, release = threading.Event(), threading.Event()
    close = os.close
    def paused_close(fd):
        if (threading.current_thread().name == "manual-recording" and not closed.is_set()
                and fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDWR):
            closed.set()
            assert release.wait(2)
        return close(fd)
    monkeypatch.setattr("camera_console.recordings.os.close", paused_close)
    worker.fail = True
    service.change("start")
    previous_thread = service.thread
    assert closed.wait(1)
    try:
        service.change("stop")
        assert service.list()["items"][0]["state"] == "failed"
        worker.fail = False
        worker.entered.clear()
        next_id = service.change("start")["active"]["id"]
        assert worker.entered.wait(1)
    finally:
        release.set()
        previous_thread.join(2)
    assert service.status()["active"]["id"] == next_id
    service.change("stop")
    assert finished(service)["state"] == "ready"



def test_clean_but_early_eof_is_not_reported_as_completed(recorder, monkeypatch):
    service, worker = recorder
    def eof(fd, *args):
        os.write(fd, b"valid-but-truncated")
        return False
    monkeypatch.setattr(worker, "record", eof)
    service.change("start")
    assert finished(service)["state"] == "failed"


def test_late_stop_during_verification_cannot_promote_early_eof(recorder, monkeypatch):
    service, worker = recorder
    probing, release = threading.Event(), threading.Event()
    def eof(fd, *args):
        os.write(fd, b"shortened-stream")
        return False
    def verify(fd):
        probing.set()
        assert release.wait(2)
        return 1.0
    monkeypatch.setattr(worker, "record", eof)
    monkeypatch.setattr(worker, "verify", verify)
    service.change("start")
    assert probing.wait(1)
    try:
        service.change("stop")  # Arrives after the process already reached EOF.
    finally:
        release.set()
    assert finished(service)["state"] == "failed"



def test_missing_tools_demo_and_unconfigured_do_not_capture(settings):
    for configured in (replace(settings, recording_directory=None), replace(settings, camera_mode="demo")):
        service = Recordings(configured, FakeWorker())
        service.initialize()
        try:
            assert service.status()["state"] == "disabled"
            with pytest.raises(RecordingError):
                service.change("start")
        finally:
            service.shutdown()
    service = Recordings(settings)
    service.initialize()
    try:
        service.worker.available = lambda: False
        assert not service.status()["available"]
        with pytest.raises(RecordingError):
            service.change("start")
    finally:
        service.shutdown()


def test_private_directory_and_database_symlinks_are_rejected(settings, tmp_path):
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    service = Recordings(replace(settings, recording_directory=link), FakeWorker())
    service.initialize()
    assert service.unavailable and not service.initialized
    settings.recording_directory.mkdir(mode=0o700)
    (settings.recording_directory / "recordings.sqlite3").symlink_to(tmp_path / "outside.sqlite3")
    service = Recordings(settings, FakeWorker())
    service.initialize()
    assert service.unavailable and not (tmp_path / "outside.sqlite3").exists()


def test_only_one_service_can_own_the_store(recorder, settings):
    first, _ = recorder
    second = Recordings(settings, FakeWorker())
    second.initialize()
    assert second.unavailable and not second.initialized
    assert first.status()["available"]
    second.shutdown()


def test_symlink_media_is_never_followed(recorder, tmp_path):
    service, worker = recorder
    id = make_ready(service, worker)
    path = service.settings.recording_directory / (id + ".mp4")
    path.unlink()
    outside = tmp_path / "secret"
    outside.write_bytes(b"not a recording")
    path.symlink_to(outside)
    with pytest.raises(RecordingError) as error:
        service.media(id)
    assert error.value.status == 404
    service.delete(id)
    assert outside.read_bytes() == b"not a recording"


def test_retention_reclaims_only_completed_owned_files(recorder):
    service, worker = recorder
    id = make_ready(service, worker)
    unrelated = service.settings.recording_directory / "keep.txt"
    unrelated.write_text("unrelated")
    with service.db() as db:
        db.execute("UPDATE recordings SET started_at=? WHERE id=?", (time.time() - 8 * 86400, id))
    service.maintain()
    assert service.list()["items"] == [] and unrelated.exists()
    assert not (service.settings.recording_directory / (id + ".mp4")).exists()


def test_reconciliation_preserves_history_but_never_resumes_interrupted_capture(recorder, settings):
    service, worker = recorder
    id = make_ready(service, worker)
    service.shutdown()
    interrupted = "b" * 32
    with sqlite3.connect(settings.recording_directory / "recordings.sqlite3") as db:
        db.execute("INSERT INTO recordings(id,state,started_at) VALUES (?, 'recording', ?)", (interrupted, time.time()))
    (settings.recording_directory / (interrupted + ".part")).write_bytes(b"partial")
    next_worker = FakeWorker()
    next_service = Recordings(settings, next_worker)
    next_service.initialize()
    try:
        rows = {r["id"]: r for r in next_service.list()["items"]}
        assert rows[id]["state"] == "ready" and rows[interrupted]["state"] == "interrupted"
        assert next_worker.starts == 0 and next_service.status()["active"] is None
    finally:
        next_service.shutdown()


def test_recording_api_auth_csrf_range_download_and_confirmed_delete(settings):
    app = create_app(settings)
    worker = FakeWorker()
    app.state.recordings.worker = worker
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.get("/api/recording").status_code == 401
        assert client.get("/api/recordings/" + "a" * 32 + "/media").status_code == 401
        csrf = client.post("/api/login", json={"username": "admin", "password": "fixture-console"}, headers={"Origin": ORIGIN}).json()["csrf_token"]
        headers = {"Origin": ORIGIN, "X-CSRF-Token": csrf}
        assert client.post("/api/recording", json={"action": "start"}, headers={"Origin": ORIGIN}).status_code == 403
        assert client.post("/api/recording", json={"action": "start"}, headers={**headers, "Origin": "http://evil.invalid"}).status_code == 403
        assert client.post("/api/recording", json={"action": "start", "url": "secret"}, headers=headers).status_code == 422
        result = client.post("/api/recording", json={"action": "start"}, headers=headers)
        assert result.status_code == 200
        id = result.json()["active"]["id"]
        assert worker.entered.wait(1)
        assert client.get(f"/api/recordings/{id}/media").status_code == 409
        assert client.post("/api/recording", json={"action": "stop"}, headers=headers).status_code == 200
        assert finished(app.state.recordings)["state"] == "ready"
        assert client.get("/api/recordings?date=not-a-date").status_code == 422
        assert client.get("/api/recordings?limit=99999").status_code == 422
        assert len(client.get("/api/recordings").json()["items"]) == 1
        part = client.get(f"/api/recordings/{id}/media", headers={"Range": "bytes=0-6"})
        assert part.status_code == 206 and part.content == b"fixture"
        assert part.headers["content-range"].startswith("bytes 0-6/")
        baseline = len(os.listdir("/proc/self/fd"))
        for value in ("bytes=99999-", "invalid-range"):
            assert client.get(f"/api/recordings/{id}/media", headers={"Range": value}).status_code in (400, 416)
        assert len(os.listdir("/proc/self/fd")) <= baseline + 1
        assert "attachment" in client.get(f"/api/recordings/{id}/download").headers["content-disposition"]
        assert client.request("DELETE", f"/api/recordings/{id}", json={"confirm": True}, headers={"Origin": ORIGIN}).status_code == 403
        assert client.request("DELETE", f"/api/recordings/{id}", json={"confirm": False}, headers=headers).status_code == 422
        assert client.request("DELETE", f"/api/recordings/{id}", json={"confirm": 1}, headers=headers).status_code == 422
        assert client.request("DELETE", f"/api/recordings/{id}", json={"confirm": True}, headers=headers).status_code == 204
        assert client.get(f"/api/recordings/{id}/media").status_code == 404
        assert client.get("/api/recordings/invalid/media").status_code == 404
        assert client.get("/api/system").json()["recording_armed"] is False


@pytest.mark.parametrize("options", [
    {"recording_directory": "relative"}, {"recording_directory": Path("relative")},
    {"recording_max_seconds": True}, {"recording_max_seconds": 0}, {"recording_storage_max_bytes": 1},
    {"recording_retention_days": 0}, {"recording_min_free_bytes": -1},
    {"ptz_velocity": float("nan")}, {"ptz_velocity": 1.1}, {"ptz_velocity": True},
    {"onvif_events_enabled": "1"},
])
def test_invalid_recording_event_and_motor_configuration_fails_closed(settings, options):
    with pytest.raises(ValueError):
        replace(settings, **options)


def test_new_flags_remain_explicit_opt_in(settings, tmp_path, monkeypatch):
    secret = tmp_path / "console-hash"
    secret.write_text(settings.password_hash)
    for key, value in {"APP_PASSWORD_HASH_FILE": str(secret), "CAMERA_MODE": "demo", "APP_ORIGIN": ORIGIN,
                       "ESP32_ROUTER_URL": "", "CAMERA_IPV4": "", "RECORDING_DIRECTORY": "", "PTZ_VELOCITY": "0.3"}.items():
        monkeypatch.setenv(key, value)
    for value in ("true", "yes", "0", ""):
        monkeypatch.setenv("ONVIF_EVENTS_ENABLED", value)
        configured = Settings.from_env()
        assert configured.onvif_events_enabled is False and configured.recording_directory is None
    monkeypatch.setenv("ONVIF_EVENTS_ENABLED", "1")
    assert Settings.from_env().onvif_events_enabled is True


def test_status_reads_fail_closed_on_database_loss(recorder, monkeypatch):
    service, _ = recorder
    def broken():
        raise sqlite3.OperationalError("secret filesystem details")
    monkeypatch.setattr(service, "db", broken)
    status = service.status()
    assert status["state"] == "unavailable" and status["available"] is False
    assert service.stop_event.is_set() and "secret" not in str(status)



def test_worker_command_is_fixed_private_gateway_and_contains_no_camera_secret(settings):
    worker = FFmpegWorker(settings)
    command = worker.command(99, 1234567)
    assert worker.source == "http://media:1984/api/stream.mp4?src=camera&video=h264&audio=aac"
    assert command[-1] == "pipe:99" and "-fs" in command
    assert "fixture-password" not in str(command) and "rtsp://" not in str(command)


@pytest.mark.skipif(not os.getenv("FFMPEG_BIN"), reason="Optional loopback FFmpeg/ffprobe recording test")
def test_real_ffmpeg_captures_synthetic_h264_aac_and_stops_at_media_limit(settings, tmp_path):
    binary = os.environ["FFMPEG_BIN"]
    settings = replace(settings, ffmpeg_binary=binary, recording_max_seconds=2)
    source = tmp_path / "synthetic.mp4"
    subprocess.run([binary, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=15", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000", "-t", "4", "-c:v", "libx264", "-preset", "ultrafast", "-g", "15", "-c:a", "aac", "-movflags", "+empty_moov+frag_keyframe+default_base_moof", str(source)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=20)
    payload = source.read_bytes()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    service = Recordings(settings)
    service.worker.source = f"http://127.0.0.1:{server.server_port}/api/stream.mp4?src=camera"
    service.initialize()
    try:
        service.change("start")
        item = finished(service, timeout=15)
        assert item["state"] == "ready", item
        assert 1.5 <= item["duration_seconds"] <= 3
        path = settings.recording_directory / (item["id"] + ".mp4")
        decoded = subprocess.run([binary, "-v", "error", "-i", str(path), "-f", "null", "-"], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=10)
        assert decoded.returncode == 0, decoded.stderr.decode()
    finally:
        service.shutdown()
        server.shutdown()
        server.server_close()
        thread.join(2)


def test_motion_opt_in_and_manual_conflicts(recorder):
    service, worker = recorder
    assert service.motion() == 'disabled'
    service.settings = replace(service.settings, motion_recording_enabled=True, onvif_events_enabled=True)
    assert service.motion() == 'started'
    assert worker.entered.wait(1)
    active = service.status()['active']
    assert active['reason'] == 'motion'
    assert 'Motion' in service.status()['message']
    assert service.motion() == 'busy'
    assert service.change('start')['active']['id'] == active['id']
    service.change('stop')
    assert finished(service)['reason'] == 'motion'
    manual = service.change('start')['active']
    assert manual['reason'] == 'manual'
    assert service.motion() == 'busy'
    service.change('stop')
    finished(service)
    assert worker.starts == 2


@pytest.mark.parametrize('changes', [dict(camera_mode='demo'), dict(onvif_events_enabled=False)])
def test_motion_requires_live_events(recorder, changes):
    service, worker = recorder
    service.settings = replace(service.settings, motion_recording_enabled=True, **changes)
    assert service.motion() == 'disabled'
    assert worker.starts == 0


def test_motion_unavailable_does_not_raise(recorder):
    service, worker = recorder
    service.settings = replace(service.settings, motion_recording_enabled=True, onvif_events_enabled=True)
    service.unavailable = True
    assert service.motion() == 'unavailable'
    assert not service.status()['available']
    assert worker.starts == 0


def test_live_subscriber_dispatches_to_bounded_recorder(recorder, monkeypatch):
    from types import SimpleNamespace
    from camera_console.events import Events, normalize
    from test_events import notice, xml

    service, worker = recorder
    service.settings = replace(service.settings, motion_recording_enabled=True, onvif_events_enabled=True)
    account = SimpleNamespace(onvif_url='http://camera.invalid/onvif', username='fixture', password='fixture')
    events = Events(service.settings, account, client=SimpleNamespace(), on_motion=service.motion)
    monkeypatch.setattr(events, '_run', lambda: None)
    events.start()
    events.thread.join(1)
    try:
        event = normalize(xml(notice()))
        events._save(event)
        assert worker.entered.wait(1)
        assert service.status()['active']['reason'] == 'motion'
        events._save(event)
        service.change('stop')
        finished(service)
        events._save(event)
        assert len(service.list()['items']) == 1
        assert worker.starts == 1
    finally:
        events.stop()


def test_motion_dropped_during_finalization(recorder):
    service, worker = recorder
    service.settings = replace(service.settings, motion_recording_enabled=True, onvif_events_enabled=True)
    service.change('start')
    assert worker.entered.wait(1)
    worker.release_verify.clear()
    service.change('stop')
    assert service.motion() == 'busy'
    assert service.status()['state'] == 'finalizing'
    worker.release_verify.set()
    finished(service)
    assert len(service.list()['items']) == 1
    assert worker.starts == 1


@pytest.fixture
def motion_recorder(recorder, monkeypatch):
    service, worker = recorder
    monkeypatch.setattr("camera_console.recordings.MOTION_GAP_SECONDS", 0.4)
    service.settings = replace(service.settings, motion_recording_enabled=True, onvif_events_enabled=True)
    return service, worker


def test_repeated_motion_extends_one_clip_until_it_is_quiet(motion_recorder):
    service, worker = motion_recorder
    assert service.motion() == 'started'
    for _ in range(8):  # Twice the quiet gap in total.
        time.sleep(0.1)
        assert service.motion() == 'busy'
    assert service.status()['active']['reason'] == 'motion'
    assert finished(service)['state'] == 'ready'
    assert worker.starts == 1
    assert service.motion() == 'started'  # Later motion is a new clip.
    finished(service)
    assert worker.starts == 2


def test_only_ready_motion_clips_are_announced(motion_recorder):
    service, worker = motion_recorder
    clips = []
    service.on_motion_clip = lambda id, started_at: clips.append((id, started_at))
    before = time.monotonic()
    service.motion()
    item = finished(service)
    assert [c[0] for c in clips] == [item["id"]] and before <= clips[0][1] <= time.monotonic()
    fd = service.open_clip(item["id"])
    assert os.read(fd, 7) == b"fixture"
    os.close(fd)
    service.change("start")  # Manual.
    service.change("stop")
    finished(service)
    service.motion()
    service.change("start")  # Taken over by hand.
    service.change("stop")
    finished(service)
    worker.fail = True
    time.sleep(0.45)
    service.motion()
    assert finished(service)["state"] == "failed"
    with pytest.raises(RecordingError):
        service.open_clip(service.list()["items"][0]["id"])
    assert len(clips) == 1


def test_motion_beyond_the_maximum_length_continues_in_a_new_clip(motion_recorder):
    service, worker = motion_recorder
    service.motion()
    assert worker.entered.wait(1)
    service.stop_event.set()  # As the worker's own length limit ends the clip.
    finished(service)
    assert service.motion() == 'started'


def test_stopping_a_motion_clip_ignores_the_rest_of_that_motion(motion_recorder):
    service, worker = motion_recorder
    service.motion()
    assert worker.entered.wait(1)
    service.change('stop')
    finished(service)
    for _ in range(6):
        assert service.motion() == 'busy'
        time.sleep(0.1)
    assert worker.starts == 1
    time.sleep(0.45)
    assert service.motion() == 'started'


def test_failed_motion_clip_is_not_retried_on_every_report(motion_recorder):
    service, worker = motion_recorder
    worker.fail = True
    service.motion()
    assert finished(service)['state'] == 'failed'
    assert service.motion() == 'busy'
    time.sleep(0.45)
    assert service.motion() == 'started'
    finished(service)


def test_manual_recordings_do_not_stop_when_motion_ends(motion_recorder):
    service, worker = motion_recorder
    service.change('start')
    time.sleep(0.6)
    assert service.status()['active']
    service.change('stop')
    finished(service)
    # Start pressed during a motion clip keeps it running until Stop.
    service.motion()
    service.change('start')
    time.sleep(0.6)
    assert service.status()['active']
    service.change('stop')
    finished(service)


def test_motion_flag_is_default_off_and_strict(settings):
    assert settings.motion_recording_enabled is False
    with pytest.raises(ValueError, match='motion recording flag'):
        replace(settings, motion_recording_enabled='1')


def test_failed_recording_database_is_not_reported_as_empty_history(recorder):
    service, _ = recorder
    with service.db() as db:
        db.execute("DROP TABLE recordings")
    with pytest.raises(RecordingError) as error:
        service.list()
    assert error.value.status == 503
    assert service.unavailable
    assert "private storage" in error.value.message


def test_uninitialized_recording_storage_is_not_reported_as_empty_history(settings):
    service = Recordings(settings, FakeWorker())
    with pytest.raises(RecordingError) as error:
        service.list()
    assert error.value.status == 503
