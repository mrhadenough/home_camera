"""Automatic checks are bounded read-only work, never camera command replay."""

from types import SimpleNamespace
from unittest.mock import Mock
import threading

from fastapi.testclient import TestClient

from camera_console.app import create_app
from camera_console.monitoring import RecoveryMonitor


def test_poll_only_probes_and_retries_initialization():
    camera, events = Mock(), Mock()
    monitor = RecoveryMonitor(camera, events)
    monitor.poll()
    assert camera.mock_calls == [("probe", (), {}), ("fix_clock", (), {})]
    assert events.mock_calls == [("retry_start", (), {})]


def test_independent_failures_are_retried_without_exposing_secrets(caplog):
    camera = SimpleNamespace(probe=Mock(side_effect=[RuntimeError("private-camera-password"), None]))
    events = SimpleNamespace(retry_start=Mock(side_effect=[OSError("private-router-password"), None]))
    monitor = RecoveryMonitor(camera, events)
    monitor.poll()
    monitor.poll()
    assert camera.probe.call_count == events.retry_start.call_count == 2
    assert "private-" not in caplog.text


def test_demo_camera_does_not_probe_devices():
    events = Mock()
    RecoveryMonitor(object(), events).poll()
    events.retry_start.assert_called_once()


def test_worker_has_conservative_cadence_and_no_checks_after_stop():
    monitor = RecoveryMonitor(Mock(), Mock())
    waits = []
    def wait(seconds):
        waits.append(seconds)
        return len(waits) == 3
    monitor.wake.wait = wait
    monitor.poll = Mock()
    monitor.run()
    assert waits == [30, 30, 30]
    assert monitor.poll.call_count == 2


def test_start_is_idempotent_and_shutdown_joins_inflight_check():
    entered, release = threading.Event(), threading.Event()
    camera = SimpleNamespace(probe=lambda: (entered.set(), release.wait(5)))
    events = Mock()
    monitor = RecoveryMonitor(camera, events, interval=0.01)
    monitor.start()
    worker = monitor.thread
    try:
        monitor.start()
        assert monitor.thread is worker
        assert entered.wait(2)
        stopper = threading.Thread(target=monitor.stop)
        stopper.start()
        assert monitor.wake.wait(2)
        assert stopper.is_alive()
    finally:
        release.set()
        if 'stopper' in locals():
            stopper.join(2)
        monitor.stop()
    assert not stopper.is_alive()
    assert not worker.is_alive()
    assert monitor.thread is None
    events.retry_start.assert_called_once()


def test_app_owns_monitor_lifecycle(tmp_path):
    from camera_console.config import Settings
    from camera_console.auth import hash_password
    settings = Settings("http://localhost:8080", "admin", hash_password("test-console-password"), tmp_path / "console.sqlite3", disable_auth=True)
    app = create_app(settings)
    with TestClient(app, base_url=settings.origin):
        worker = app.state.recovery.thread
        assert worker.is_alive()
    assert not worker.is_alive()
    assert app.state.recovery.thread is None
