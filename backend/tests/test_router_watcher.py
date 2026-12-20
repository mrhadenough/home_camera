"""Host watcher tests: every resolver/Docker call is mocked; no network needed."""

import importlib.util
import json
from pathlib import Path
import stat
import subprocess
from types import SimpleNamespace

import pytest

HOST = "esp32-nat-router.local"
OLD = "192.168.10.2"
NEW = "192.168.10.3"


@pytest.fixture
def watcher_module(monkeypatch):
    path = Path(__file__).resolve().parents[2] / "scripts/watch_router.py"
    spec = importlib.util.spec_from_file_location("router_watcher", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.os, "getuid", lambda: 1000)
    monkeypatch.setattr(module.subprocess, "run", lambda *a, **k: pytest.fail("Unexpected subprocess"))
    module.real_settings_guard = module.ensure_camera_settings_applied
    monkeypatch.setattr(module, "ensure_camera_settings_applied", lambda root: None)
    return module


@pytest.fixture
def clock(watcher_module, monkeypatch):
    seconds = [0]
    monkeypatch.setattr(watcher_module.time, "monotonic", lambda: seconds[0])
    monkeypatch.setattr(watcher_module, "timestamp", lambda: (
        f"2026-01-01T00:{seconds[0] // 60:02d}:{seconds[0] % 60:02d}+00:00"))
    return seconds


def controller(module, root, apply=True):
    return module.RouterWatcher(root, HOST, stale_after=20, apply=apply, trust_mdns=apply)


def docker_mock(module, monkeypatch, root, failures=None):
    calls = []
    failures = iter(failures or [])

    def run(command, **kwargs):
        assert command[:4] == ["docker", "compose", "-f", str(root / "compose.yaml")]
        assert kwargs["cwd"] == root
        assert kwargs["timeout"] == module.DOCKER_TIMEOUT
        assert kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
        assert kwargs["shell"] is False
        assert kwargs["check"] is False
        extra = command[4:-3 if "stop" in command else -4]
        if extra:
            assert len(extra) == 2 and extra[0] == "-f"
            override = Path(extra[1])
            assert override.parent == root / ".local/router-discovery"
            assert override.name in {"compose.json", "pending.json"}
            document = json.loads(override.read_text())
        else:
            document = None
        action = "stop" if "stop" in command else "up"
        assert command[-3:] == ["stop", "api", "media"] if action == "stop" else command[-4:] == ["up", "-d", "api", "media"]
        calls.append((action, document))
        result = next(failures, 0)
        if isinstance(result, Exception):
            raise result
        return SimpleNamespace(returncode=result)

    monkeypatch.setattr(module.subprocess, "run", run)
    return calls


def resolution(module, monkeypatch, *observations):
    values = iter(observations)

    def resolve(hostname):
        assert hostname == HOST
        value = next(values)
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(module, "resolve_ipv4", resolve)


@pytest.mark.parametrize("value,expected", [
    (HOST, HOST), ("ESP32-NAT-ROUTER.LOCAL.", HOST), ("a.local", "a.local"),
    ("a" * 63 + ".local", "a" * 63 + ".local"),
])
def test_normalize_hostname(watcher_module, value, expected):
    assert watcher_module.normalize_hostname(value) == expected


@pytest.mark.parametrize("value", [
    "", "router", "router.example", "router.sub.local", "r.local..", "-r.local", "r-.local",
    "a" * 64 + ".local", "r_local.local", "r.local\n", " r.local", "r.local;id",
    "--help.local", "é.local", "http://r.local", "127.0.0.1", "r.local/", "*.local",
])
def test_reject_hostname_before_subprocess(watcher_module, value):
    with pytest.raises(ValueError):
        watcher_module.resolve_ipv4(value)


@pytest.mark.parametrize("address", ["10.0.0.1", "172.16.0.1", "172.31.255.254", OLD])
def test_rfc1918(watcher_module, address):
    assert watcher_module.private_ipv4(address) == address


@pytest.mark.parametrize("address", [
    "8.8.8.8", "127.0.0.1", "169.254.1.1", "100.64.0.1", "172.15.0.1", "172.32.0.1",
    "0.0.0.0", "192.0.2.1", "224.0.0.1", "::1", "192.168.001.2", "10.0.0.1/8",
])
def test_only_rfc1918(watcher_module, address):
    with pytest.raises(ValueError):
        watcher_module.private_ipv4(address)


def resolver_mock(module, monkeypatch, answers):
    answers = iter(answers)
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        assert kwargs == {"stdout": subprocess.PIPE, "stderr": subprocess.DEVNULL,
                          "timeout": module.RESOLVER_TIMEOUT, "check": False, "shell": False}
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        code, stdout = answer
        return SimpleNamespace(returncode=code, stdout=stdout, stderr=b"password=DO-NOT-PRINT")

    monkeypatch.setattr(module.subprocess, "run", run)
    return calls


def test_getent_deduplicates_socket_types(watcher_module, monkeypatch):
    output = f"{OLD} STREAM {HOST}\n{OLD} DGRAM\n{OLD} RAW\n".encode()
    calls = resolver_mock(watcher_module, monkeypatch, [(0, output)])
    assert watcher_module.resolve_ipv4(HOST.upper() + ".") == OLD
    assert calls == [["getent", "ahostsv4", HOST]]


@pytest.mark.parametrize("failure", [
    FileNotFoundError("secret"), subprocess.TimeoutExpired("secret", 5), (2, b""), (0, b""),
])
def test_avahi_fallback(watcher_module, monkeypatch, failure):
    calls = resolver_mock(watcher_module, monkeypatch, [failure, (0, f"{HOST.upper()}.\t{OLD}\n".encode())])
    assert watcher_module.resolve_ipv4(HOST) == OLD
    assert calls == [["getent", "ahostsv4", HOST], ["avahi-resolve-host-name", "-4", HOST]]


@pytest.mark.parametrize("output", [
    f"{OLD} STREAM\n{NEW} DGRAM\n".encode(), b"8.8.8.8 STREAM\n",
    f"{OLD} STREAM\n8.8.8.8 STREAM\n".encode(), b"not-an-ip STREAM\n",
    b"192.168.1.1 BOGUS\n", b"\xff", b"x" * 8193,
])
def test_rejected_answers_never_fallback(watcher_module, monkeypatch, output):
    calls = resolver_mock(watcher_module, monkeypatch, [(0, output)])
    with pytest.raises(watcher_module.WatchError, match="Router resolution was rejected"):
        watcher_module.resolve_ipv4(HOST)
    assert len(calls) == 1


@pytest.mark.parametrize("output", [
    f"wrong.local {OLD}\n", f"{HOST} {OLD}\n{HOST} {NEW}\n", f"{HOST} 127.0.0.1\n",
])
def test_avahi_rejects_mismatch_and_ambiguity(watcher_module, monkeypatch, output):
    resolver_mock(watcher_module, monkeypatch, [(2, b""), (0, output.encode())])
    with pytest.raises(watcher_module.WatchError):
        watcher_module.resolve_ipv4(HOST)


def test_cli_defaults_and_normalization(watcher_module):
    args = watcher_module.parse_args([])
    assert (args.hostname, args.interval, args.stale_after) == (HOST, 10, 60)
    assert not args.apply and not args.once and not args.trust_mdns
    assert watcher_module.parse_args(["--hostname", HOST.upper() + "."]).hostname == HOST


@pytest.mark.parametrize("arguments", [
    ["--interval", "1"], ["--interval", "301"], ["--interval", "no"],
    ["--interval", "61"], ["--stale-after", "9"], ["--apply"], ["--hostname", "evil.com"],
])
def test_cli_rejects_invalid_arguments(watcher_module, arguments):
    with pytest.raises(SystemExit) as exc:
        watcher_module.parse_args(arguments)
    assert exc.value.code == 2


def test_cli_boundaries_and_regular_user(watcher_module, monkeypatch):
    for interval in (2, 300):
        args = watcher_module.parse_args(["--interval", str(interval), "--stale-after", str(interval)])
        assert args.interval == args.stale_after == interval
    with pytest.raises(ValueError):
        watcher_module.RouterWatcher(Path("."), HOST, apply=True)
    monkeypatch.setattr(watcher_module.os, "getuid", lambda: 0)
    with pytest.raises(SystemExit):
        watcher_module.parse_args([])


def test_monitor_once_no_writes_or_private_reads(watcher_module, monkeypatch, tmp_path, capsys):
    (tmp_path / ".env").write_text("SECRET=not-for-watcher\n")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    resolution(watcher_module, monkeypatch, OLD)
    monkeypatch.setattr(watcher_module, "read_json", lambda *a: pytest.fail("monitor read private file"))
    monkeypatch.setattr(watcher_module, "atomic_json", lambda *a: pytest.fail("monitor wrote file"))
    assert watcher_module.main(["--once", "--root", str(tmp_path)]) == 0
    document = json.loads(capsys.readouterr().out)
    assert document["state"] == "ready" and document["observed_ipv4"] == OLD
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert not (tmp_path / ".local").exists()


def test_first_migration_stops_base_before_override_then_up(watcher_module, monkeypatch, tmp_path, clock):
    (tmp_path / "compose.yaml").write_text("original compose")
    (tmp_path / ".env").write_text("saved credentials must not be read")
    resolution(watcher_module, monkeypatch, OLD)
    calls = docker_mock(watcher_module, monkeypatch, tmp_path)
    watcher = controller(watcher_module, tmp_path)
    document = watcher.poll(once=True)
    expected = watcher_module.compose_document(HOST, OLD)
    assert calls == [("stop", None), ("up", expected)]
    assert document["state"] == "ready"
    assert json.loads(watcher.override.read_text()) == expected
    assert json.loads(watcher.status_file.read_text()) == document
    assert len(watcher.status_file.read_bytes()) <= watcher_module.MAX_BYTES
    assert set(document) == {"version", "hostname", "state", "observed_ipv4", "checked_at", "changed_at", "expires_at", "message"}
    for path in (watcher.override, watcher.status_file):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert (tmp_path / "compose.yaml").read_text() == "original compose"
    assert (tmp_path / ".env").read_text() == "saved credentials must not be read"
    assert not list(tmp_path.rglob(".router-*"))


def test_watch_confirmation_and_changed_mapping_order(watcher_module, monkeypatch, tmp_path, clock):
    resolution(watcher_module, monkeypatch, OLD, OLD, NEW, NEW, NEW)
    calls = docker_mock(watcher_module, monkeypatch, tmp_path)
    watcher = controller(watcher_module, tmp_path)
    assert watcher.poll()["state"] == "unavailable"
    assert not calls and not watcher.override.exists()
    first = watcher.poll()
    assert first["state"] == "ready"
    clock[0] = 10
    assert watcher.poll()["state"] == "unavailable"
    assert len(calls) == 2
    changed = watcher.poll()
    assert changed["state"] == "ready"
    assert changed["changed_at"] != first["changed_at"]
    assert calls == [("stop", None), ("up", watcher_module.compose_document(HOST, OLD)),
                     ("stop", watcher_module.compose_document(HOST, OLD)),
                     ("up", watcher_module.compose_document(HOST, NEW))]
    clock[0] = 15
    ready = watcher.poll()
    assert ready["state"] == "ready" and ready["changed_at"] == changed["changed_at"]
    assert len(calls) == 4


def test_transient_loss_resets_confirmation_without_restart(watcher_module, monkeypatch, tmp_path, clock):
    resolution(watcher_module, monkeypatch, OLD, None, OLD, OLD, None, OLD)
    calls = docker_mock(watcher_module, monkeypatch, tmp_path)
    watcher = controller(watcher_module, tmp_path)
    assert watcher.poll()["state"] == "unavailable"
    assert watcher.poll()["state"] == "unavailable"
    assert watcher.poll()["state"] == "unavailable"
    assert calls == []
    first = watcher.poll()
    clock[0] = 10
    assert watcher.poll()["state"] == "unavailable"
    assert watcher.poll()["changed_at"] == first["changed_at"]
    assert len(calls) == 2


def test_stale_stops_once_then_same_ip_restarts_once(watcher_module, monkeypatch, tmp_path, clock):
    resolution(watcher_module, monkeypatch, OLD, None, None, None, OLD, OLD, OLD)
    calls = docker_mock(watcher_module, monkeypatch, tmp_path)
    watcher = controller(watcher_module, tmp_path)
    first = watcher.poll(once=True)
    clock[0] = 19
    assert watcher.poll()["state"] == "unavailable"
    assert len(calls) == 2
    clock[0] = 20
    assert watcher.poll()["state"] == "unavailable"
    assert calls[-1] == ("stop", watcher_module.compose_document(HOST, OLD))
    clock[0] = 40
    assert watcher.poll()["state"] == "unavailable"
    assert len(calls) == 3
    assert watcher.poll()["state"] == "unavailable"
    recovered = watcher.poll()
    assert recovered["state"] == "ready"
    assert recovered["changed_at"] == first["changed_at"]
    assert watcher.poll()["state"] == "ready"
    assert [action for action, _ in calls] == ["stop", "up", "stop", "up"]


def test_rejected_resolution_also_expires(watcher_module, monkeypatch, tmp_path, clock):
    resolution(watcher_module, monkeypatch, OLD, watcher_module.WatchError("Router resolution was rejected."))
    calls = docker_mock(watcher_module, monkeypatch, tmp_path)
    watcher = controller(watcher_module, tmp_path)
    watcher.poll(once=True)
    clock[0] = 20
    assert watcher.poll()["state"] == "error"
    assert [action for action, _ in calls] == ["stop", "up", "stop"]


def test_existing_mapping_and_change_time_survive_apply(watcher_module, monkeypatch, tmp_path, clock):
    old_time = "2025-12-01T12:30:45+00:00"
    watcher_module.atomic_json(tmp_path, "router-discovery", "compose.json", watcher_module.compose_document(HOST, OLD))
    watcher_module.atomic_json(tmp_path, "data", "router-discovery.json",
                               {"version": 1, "hostname": HOST, "changed_at": old_time})
    resolution(watcher_module, monkeypatch, OLD, NEW)
    calls = docker_mock(watcher_module, monkeypatch, tmp_path)
    watcher = controller(watcher_module, tmp_path)
    assert watcher.poll(once=True)["changed_at"] == old_time
    assert calls[0] == ("stop", watcher_module.compose_document(HOST, OLD))
    changed = watcher.poll(once=True)
    assert changed["state"] == "ready" and changed["changed_at"] != old_time


def test_restart_with_no_dns_expires_existing_override(watcher_module, monkeypatch, tmp_path, clock):
    watcher_module.atomic_json(tmp_path, "router-discovery", "compose.json", watcher_module.compose_document(HOST, OLD))
    resolution(watcher_module, monkeypatch, None, None, None)
    calls = docker_mock(watcher_module, monkeypatch, tmp_path)
    watcher = controller(watcher_module, tmp_path)
    assert watcher.poll()["state"] == "unavailable"
    clock[0] = 20
    watcher.poll()
    watcher.poll()
    assert calls == [("stop", watcher_module.compose_document(HOST, OLD))]


@pytest.mark.parametrize("failure", [
    1, FileNotFoundError("password=SECRET"), subprocess.TimeoutExpired("SECRET", 120, stderr=b"SECRET"),
])
@pytest.mark.parametrize("stage", ["stop", "up"])
def test_docker_failure_is_safe_nonzero_and_never_ready(watcher_module, monkeypatch, tmp_path, capsys, failure, stage):
    resolution(watcher_module, monkeypatch, OLD)
    docker_mock(watcher_module, monkeypatch, tmp_path, [failure] if stage == "stop" else [0, failure])
    assert watcher_module.main(["--root", str(tmp_path), "--once", "--apply", "--trust-mdns"]) == 1
    output = capsys.readouterr()
    document = json.loads(output.out)
    assert document["state"] == "error"
    assert document["message"] == "Docker Compose operation failed."
    assert "SECRET" not in output.out + output.err
    assert json.loads((tmp_path / ".local/data/router-discovery.json").read_text())["state"] == "error"
    if stage == "stop":
        assert not (tmp_path / ".local/router-discovery/compose.json").exists()


def test_failed_up_retries_and_only_then_reports_ready(watcher_module, monkeypatch, tmp_path, clock):
    resolution(watcher_module, monkeypatch, OLD, OLD, OLD, OLD)
    calls = docker_mock(watcher_module, monkeypatch, tmp_path, [0, 1, 0, 0])
    watcher = controller(watcher_module, tmp_path)
    assert watcher.poll(once=True)["state"] == "error"
    assert watcher.poll()["state"] == "ready"
    assert watcher.poll()["state"] == "ready"
    assert watcher.poll()["state"] == "ready"
    assert [action for action, _ in calls] == ["stop", "up", "stop", "up"]


def test_stale_stop_failure_retries_next_poll_not_twice(watcher_module, monkeypatch, tmp_path, clock):
    resolution(watcher_module, monkeypatch, OLD, None, None)
    calls = docker_mock(watcher_module, monkeypatch, tmp_path, [0, 0, 1, 0])
    watcher = controller(watcher_module, tmp_path)
    watcher.poll(once=True)
    clock[0] = 20
    assert watcher.poll()["state"] == "error"
    assert len(calls) == 3
    assert watcher.poll()["state"] == "unavailable"
    assert len(calls) == 4


def test_missing_resolvers_once_fails_safely(watcher_module, monkeypatch, tmp_path, capsys):
    resolver_mock(watcher_module, monkeypatch, [FileNotFoundError("SECRET"), FileNotFoundError("SECRET")])
    assert watcher_module.main(["--once", "--root", str(tmp_path)]) == 1
    output = capsys.readouterr()
    assert json.loads(output.out)["state"] == "unavailable"
    assert "SECRET" not in output.out + output.err
    assert not (tmp_path / ".local").exists()


def test_watch_loop_continues_after_failure(watcher_module, monkeypatch, tmp_path, capsys):
    resolution(watcher_module, monkeypatch, None, OLD, NEW)
    sleeps = []

    def sleep(interval):
        sleeps.append(interval)
        if len(sleeps) == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(watcher_module.time, "sleep", sleep)
    assert watcher_module.main(["--root", str(tmp_path)]) == 130
    documents = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [document["state"] for document in documents] == ["unavailable", "ready", "changed"]
    assert sleeps == [10, 10, 10]
    assert not (tmp_path / ".local").exists()


def test_override_stop_failure_preserves_previous_mapping(watcher_module, monkeypatch, tmp_path, clock):
    old = watcher_module.compose_document(HOST, OLD)
    watcher_module.atomic_json(tmp_path, "router-discovery", "compose.json", old)
    resolution(watcher_module, monkeypatch, NEW)
    calls = docker_mock(watcher_module, monkeypatch, tmp_path, [1])
    watcher = controller(watcher_module, tmp_path)
    assert watcher.poll(once=True)["state"] == "error"
    assert json.loads(watcher.override.read_text()) == old
    assert calls == [("stop", old)]


def test_atomic_replace_failure_preserves_old_file(watcher_module, monkeypatch, tmp_path):
    watcher_module.atomic_json(tmp_path, "router-discovery", "compose.json", {"old": True})
    path = tmp_path / ".local/router-discovery/compose.json"
    before = path.read_bytes()

    def fail(*args):
        raise OSError("SECRET")

    monkeypatch.setattr(watcher_module.os, "replace", fail)
    with pytest.raises(OSError):
        watcher_module.atomic_json(tmp_path, "router-discovery", "compose.json", {"new": True})
    assert path.read_bytes() == before
    assert not list(path.parent.glob(".router-*"))


def test_state_write_failure_reports_generic_error(watcher_module, monkeypatch, tmp_path):
    resolution(watcher_module, monkeypatch, OLD)
    docker_mock(watcher_module, monkeypatch, tmp_path)
    original = watcher_module.atomic_json

    def write(root, leaf, filename, document):
        if leaf == "data":
            raise OSError("SECRET")
        original(root, leaf, filename, document)

    monkeypatch.setattr(watcher_module, "atomic_json", write)
    document = controller(watcher_module, tmp_path).poll(once=True)
    assert document["state"] == "error"
    assert document["message"] == "Discovery state could not be published."
    assert "SECRET" not in json.dumps(document)


@pytest.mark.parametrize("contents", ["not-json", "x" * 8193, '{"services":{}}'])
def test_bad_override_fails_closed(watcher_module, tmp_path, contents):
    path = tmp_path / ".local/router-discovery/compose.json"
    path.parent.mkdir(parents=True)
    path.write_text(contents)
    document = controller(watcher_module, tmp_path).poll(once=True)
    assert document["state"] == "error"
    assert path.read_text() == contents


def test_symlinks_never_read_or_overwrite_credentials(watcher_module, tmp_path):
    secret = tmp_path / "credentials"
    secret.write_text("SECRET")
    directory = tmp_path / ".local/router-discovery"
    directory.mkdir(parents=True)
    (directory / "compose.json").symlink_to(secret)
    document = controller(watcher_module, tmp_path).poll(once=True)
    assert document["state"] == "error"
    assert secret.read_text() == "SECRET"
    with pytest.raises(OSError):
        watcher_module.read_json(directory / "compose.json")
    root = tmp_path / "other-root"
    (root / ".local").mkdir(parents=True)
    directory_link = root / ".local/data"
    directory_link.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(OSError):
        watcher_module.atomic_json(root, "data", "credentials", {"bad": True})
    assert secret.read_text() == "SECRET"


def test_only_one_applying_watcher_owns_the_project(watcher_module, tmp_path):
    with watcher_module.apply_lock(tmp_path):
        with pytest.raises(watcher_module.WatchError, match="already applying"):
            with watcher_module.apply_lock(tmp_path):
                pytest.fail("must not acquire a second lock")
    with watcher_module.apply_lock(tmp_path):
        pass


def test_failed_candidate_up_preserves_previous_applied_override(watcher_module, monkeypatch, tmp_path, clock):
    old = watcher_module.compose_document(HOST, OLD)
    watcher_module.atomic_json(tmp_path, "router-discovery", "compose.json", old)
    resolution(watcher_module, monkeypatch, NEW, NEW)
    calls = docker_mock(watcher_module, monkeypatch, tmp_path, [0, 1, 0, 0])
    watcher = controller(watcher_module, tmp_path)
    assert watcher.poll(once=True)["state"] == "error"
    assert json.loads(watcher.override.read_text()) == old
    assert not watcher.override.with_name("pending.json").exists()
    assert watcher.poll()["state"] == "ready"
    assert json.loads(watcher.override.read_text()) == watcher_module.compose_document(HOST, NEW)
    assert [action for action, _ in calls] == ["stop", "up", "stop", "up"]


def test_malformed_ready_state_is_reported_without_traceback(watcher_module, tmp_path):
    watcher_module.atomic_json(tmp_path, "router-discovery", "compose.json", watcher_module.compose_document(HOST, OLD))
    watcher_module.atomic_json(tmp_path, "data", "router-discovery.json",
                               {"version": 1, "hostname": HOST, "state": "ready", "observed_ipv4": OLD})
    document = controller(watcher_module, tmp_path).poll(once=True)
    assert document["state"] == "error"


def test_long_apply_does_not_refresh_the_observation_timestamp(watcher_module, monkeypatch, tmp_path, clock):
    resolution(watcher_module, monkeypatch, OLD)
    docker_mock(watcher_module, monkeypatch, tmp_path)
    watcher = controller(watcher_module, tmp_path)
    activate = watcher.activate
    def delayed(desired):
        clock[0] += 60
        activate(desired)
    monkeypatch.setattr(watcher, "activate", delayed)
    document = watcher.poll(once=True)
    assert document["checked_at"] == "2026-01-01T00:00:00+00:00"
    assert document["expires_at"] == "2026-01-01T00:00:20+00:00"


@pytest.mark.parametrize("marker", [None, {"version": 1, "pending": True}, {"version": True, "pending": False}])
def test_automatic_transport_never_applies_pending_or_unknown_camera_settings(watcher_module, monkeypatch, tmp_path, clock, marker):
    monkeypatch.setattr(watcher_module, "ensure_camera_settings_applied", watcher_module.real_settings_guard)
    if marker is not None:
        watcher_module.atomic_json(tmp_path, "data", "camera-settings-state.json", marker)
    resolution(watcher_module, monkeypatch, OLD)
    calls = docker_mock(watcher_module, monkeypatch, tmp_path)
    assert controller(watcher_module, tmp_path).poll(once=True)["state"] == "error"
    assert calls == []


def test_pending_save_racing_with_stop_cannot_be_activated(watcher_module, monkeypatch, tmp_path, clock):
    monkeypatch.setattr(watcher_module, "ensure_camera_settings_applied", watcher_module.real_settings_guard)
    watcher_module.atomic_json(tmp_path, "data", "camera-settings-state.json", {"version": 1, "pending": False})
    resolution(watcher_module, monkeypatch, OLD)
    calls = docker_mock(watcher_module, monkeypatch, tmp_path)
    watcher = controller(watcher_module, tmp_path)
    stop = watcher.stop
    def concurrent_save():
        watcher_module.atomic_json(tmp_path, "data", "camera-settings-state.json", {"version": 1, "pending": True})
        stop()
    monkeypatch.setattr(watcher, "stop", concurrent_save)
    assert watcher.poll(once=True)["state"] == "error"
    assert calls == [("stop", None)]  # Never up with pending private values.
