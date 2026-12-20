"""Private setup and router discovery; tests never contact real devices."""

import importlib.util
import json
from pathlib import Path
import stat
import sys
from urllib.parse import quote

import pytest

from camera_console.camera_config import CameraAccount, gateway_config, write_private


@pytest.mark.parametrize("endpoint", [
    "http://camera.invalid/stream1", "rtsp://user:password@camera.invalid/stream1",
    "rtsp://camera.invalid/stream1?source=other", "rtsp://camera.invalid/stream1#exec=bad",
    "rtsp://camera.invalid/other", "rtsp://camera.invalid:99999/stream1",
])
def test_invalid_rtsp_targets_are_rejected(endpoint):
    with pytest.raises(ValueError):
        CameraAccount(endpoint, "camera-user", "camera-password")


@pytest.mark.parametrize("endpoint", [
    "http://user:password@camera.invalid:2020/onvif/device_service",
    "http://camera.invalid:2020/admin", "http://camera.invalid:2020/onvif/../admin",
    "http://camera.invalid:2020/onvif/device_service?url=other", "ftp://camera.invalid/onvif/device_service",
])
def test_invalid_onvif_targets_are_rejected(endpoint):
    with pytest.raises(ValueError):
        CameraAccount("rtsp://camera.invalid/stream1", "camera-user", "camera-password", endpoint)


def test_credentials_are_encoded_only_in_private_gateway_config(tmp_path):
    password = 'a-password@with:#/ spaces " &'
    account = CameraAccount("rtsp://camera.invalid:8554/stream1", "user@example", password)
    config = json.loads(gateway_config(account))
    source = config["streams"]["camera"][0]
    assert quote(password, safe="") in source
    assert "user%40example@" not in source  # Username precedes the password, not a second authority.
    assert source.startswith("rtsp://user%40example:") and source.endswith("#backchannel=0")
    assert config["streams"]["camera"][1] == "ffmpeg:camera#audio=aac"
    assert config["log"]["level"] == "disabled"
    assert config["webrtc"]["listen"] == ""
    assert password not in repr(account)
    path = tmp_path / "private" / "account.json"
    write_private(path, account.private_json())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert CameraAccount.load(path).password == password
    write_private(path, account.private_json())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(gateway_config())["streams"] == {}


def test_secret_load_errors_are_generic(tmp_path):
    path = tmp_path / "account.json"
    path.write_text('{"password":"do-not-leak"}')
    with pytest.raises(ValueError) as error:
        CameraAccount.load(path)
    assert "do-not-leak" not in str(error.value)
    path.write_text("x" * 8193)
    with pytest.raises(ValueError, match="run make camera-setup"):
        CameraAccount.load(path)


@pytest.fixture
def configure(tmp_path, monkeypatch):
    path = Path(__file__).resolve().parents[2] / "scripts/configure_camera.py"
    spec = importlib.util.spec_from_file_location("configure_camera", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module.os, "getuid", lambda: 1000)
    monkeypatch.setattr(module.os, "getgid", lambda: 1000)
    monkeypatch.setattr(sys, "argv", [str(path), "--manual"])
    monkeypatch.delenv("APP_UID", raising=False)
    monkeypatch.delenv("ESP32_ROUTER_URL", raising=False)
    monkeypatch.delenv("CAMERA_IPV4", raising=False)
    monkeypatch.setattr(module, "discover_camera", lambda *a: pytest.fail("manual setup must stay offline"))
    monkeypatch.delenv("APP_GID", raising=False)
    (tmp_path / ".env").write_text("APP_UID=1000\nAPP_GID=1000\nAPP_USERNAME=operator\nWEB_BIND=127.0.0.1\n")
    answers = iter(["rtsp://camera.invalid:8554/stream1", "http://camera.invalid:2020/onvif/device_service", "camera-user"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    monkeypatch.setattr(module, "getpass", lambda prompt: "private-camera-password")
    return module


def active_generation(root):
    values = dict(line.split("=", 1) for line in (root / ".env").read_text().splitlines() if "=" in line)
    return root / ".local/secrets/cameras" / values["CAMERA_CONFIG_REVISION"]



def test_configure_camera_creates_private_files_preserves_env_and_rotates_revision(configure, monkeypatch, capsys):
    configure.main()
    root = configure.ROOT
    generation = active_generation(root)
    account = generation / "camera_account.json"
    media = generation / "go2rtc.yaml"
    for path in (account, media):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    saved = CameraAccount.load(account)
    assert saved.username == "camera-user" and saved.password == "private-camera-password"
    assert json.loads(media.read_text())["streams"]["camera"][0] == saved.source()
    env = root / ".env"
    previous_env = env.read_text()
    assert "APP_USERNAME=operator" in previous_env and "WEB_BIND=127.0.0.1" in previous_env
    assert "CAMERA_MODE=live" in previous_env
    assert "private-camera-password" not in previous_env + capsys.readouterr().out
    answers = iter(["rtsp://camera.invalid:8554/stream2", "", "camera-user"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    configure.main()
    assert "CAMERA_CONFIG_REVISION=" in env.read_text()
    assert env.read_text() != previous_env
    assert env.read_text().count("CAMERA_MODE=") == 1
    assert env.read_text().count("CAMERA_CONFIG_REVISION=") == 1
    assert CameraAccount.load(active_generation(root) / "camera_account.json").onvif_url == ""
    assert CameraAccount.load(account).rtsp_url.endswith("/stream1")  # Old generation is immutable.
    assert json.loads(media.read_text())["streams"]["camera"][0] == saved.source()


def test_bad_uid_fails_before_requesting_camera_password(configure, monkeypatch):
    (configure.ROOT / ".env").write_text("APP_UID=1234\nAPP_GID=1000\n")
    monkeypatch.setattr(configure, "getpass", lambda prompt: pytest.fail("must validate user first"))
    with pytest.raises(SystemExit):
        configure.main()
    assert not list(configure.ROOT.glob(".local/secrets/cameras/*"))


def test_mismatched_camera_passwords_do_not_overwrite_configuration(configure, monkeypatch):
    passwords = iter(["camera-password", "not-matching"])
    monkeypatch.setattr(configure, "getpass", lambda prompt: next(passwords))
    before = (configure.ROOT / ".env").read_text()
    with pytest.raises(SystemExit):
        configure.main()
    assert (configure.ROOT / ".env").read_text() == before
    assert not list(configure.ROOT.glob(".local/secrets/cameras/*"))


def test_interrupted_rotation_never_promotes_a_partial_generation(configure, monkeypatch):
    before = (configure.ROOT / ".env").read_text()
    save = configure.write_private

    def fail_gateway(path, text):
        if path.name == "go2rtc.yaml":
            raise OSError("simulated full disk")
        save(path, text)

    monkeypatch.setattr(configure, "write_private", fail_gateway)
    with pytest.raises(OSError):
        configure.main()
    assert (configure.ROOT / ".env").read_text() == before
    assert "CAMERA_MODE=live" not in before


def fake_discovery(configure, monkeypatch, status="authentication_required"):
    from camera_console.discovery import DiscoveredCamera
    monkeypatch.setattr(sys, "argv", ["configure_camera.py"])
    env = configure.ROOT / ".env"
    env.write_text(env.read_text() + "ESP32_ROUTER_URL=http://router.local\nCAMERA_IPV4=192.168.4.2\n")
    calls = []
    def discover(router, camera, password):
        calls.append((router, camera, password))
        return DiscoveredCamera("192.168.4.2", "rtsp://router.local:8554/stream1")
    monkeypatch.setattr(configure, "discover_camera", discover)
    monkeypatch.setattr(configure, "probe_rtsp", lambda url: status)
    monkeypatch.setattr(configure, "port_reachable", lambda url: pytest.fail("no ONVIF mapping to probe"))
    return calls


def test_discovery_only_needs_no_camera_credentials_and_changes_no_files(configure, monkeypatch, capsys):
    calls = fake_discovery(configure, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["configure_camera.py", "--discover-only"])
    monkeypatch.setattr("builtins.input", lambda prompt: pytest.fail("no prompts"))
    monkeypatch.setattr(configure, "getpass", lambda prompt: pytest.fail("no credentials"))
    before = (configure.ROOT / ".env").read_bytes()
    configure.main()
    assert calls == [("http://router.local", "192.168.4.2", None)]
    assert (configure.ROOT / ".env").read_bytes() == before
    assert not (configure.ROOT / ".local").exists()
    output = capsys.readouterr().out
    assert "401" in output and "not verified playback" in output
    assert "ONVIF mapping missing" in output


def test_default_discovery_prompts_only_for_credentials_once_then_reuses_private_account(configure, monkeypatch, capsys):
    fake_discovery(configure, monkeypatch)
    prompts = []
    def username(prompt):
        prompts.append(prompt)
        return "camera-user"
    monkeypatch.setattr("builtins.input", username)
    configure.main()
    saved = CameraAccount.load(active_generation(configure.ROOT) / "camera_account.json")
    assert saved.rtsp_url == "rtsp://router.local:8554/stream1" and saved.onvif_url == ""
    assert prompts == ["Local Camera Account username: "]
    monkeypatch.setattr("builtins.input", lambda prompt: pytest.fail("reuse does not prompt"))
    monkeypatch.setattr(configure, "getpass", lambda prompt: pytest.fail("reuse does not request password"))
    configure.main()
    assert CameraAccount.load(active_generation(configure.ROOT) / "camera_account.json").password == saved.password
    assert saved.password not in capsys.readouterr().out


def test_discovery_failure_does_not_prompt_or_promote_configuration(configure, monkeypatch):
    fake_discovery(configure, monkeypatch, status="unreachable")
    before = (configure.ROOT / ".env").read_bytes()
    monkeypatch.setattr(configure, "getpass", lambda prompt: pytest.fail("check connectivity first"))
    with pytest.raises(SystemExit):
        configure.main()
    assert (configure.ROOT / ".env").read_bytes() == before
    assert not (configure.ROOT / ".local").exists()


def test_reset_credentials_explicitly_replaces_saved_account(configure, monkeypatch):
    configure.main()
    monkeypatch.setattr(sys, "argv", ["configure_camera.py", "--manual", "--reset-credentials"])
    answers = iter(["rtsp://camera.invalid:8554/stream1", "", "new-user"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    monkeypatch.setattr(configure, "getpass", lambda prompt: "new-private-password")
    configure.main()
    saved = CameraAccount.load(active_generation(configure.ROOT) / "camera_account.json")
    assert saved.username == "new-user" and saved.password == "new-private-password"


def test_discovery_honors_explicit_router_and_camera_selection(configure, monkeypatch):
    calls = fake_discovery(configure, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["configure_camera.py", "--discover-only", "--router-url", "http://explicit.local", "--camera-ipv4", "192.168.4.3"])
    configure.main()
    assert calls == [("http://explicit.local", "192.168.4.3", None)]


def test_revision_traversal_is_not_loaded(configure):
    assert configure.previous_account({"CAMERA_CONFIG_REVISION": "../../other"}) is None


@pytest.mark.parametrize("rtsp,onvif,expected", [
    ("rtsp://camera.invalid:8554/stream2", "", True),
    ("rtsp://other.invalid:8554/stream1", "", False),
    ("rtsp://camera.invalid:9554/stream1", "", False),
    ("rtsp://camera.invalid:8554/stream1", "http://other.invalid:2020/onvif/device_service", False),
    ("rtsp://camera.invalid:8554/stream1", "http://camera.invalid:2020/onvif/device_service", True),
])
def test_saved_camera_password_is_scoped_to_existing_destinations(configure, rtsp, onvif, expected):
    previous = CameraAccount("rtsp://camera.invalid:8554/stream1", "old-user", "old-private-password",
                             "http://camera.invalid:2020/onvif/device_service")
    assert configure.may_reuse_account(previous, rtsp, onvif) is expected


def test_changing_camera_destination_requests_fresh_authorization(configure, monkeypatch):
    configure.main()
    answers = iter(["rtsp://other.invalid:8554/stream1", "", "new-user"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    monkeypatch.setattr(configure, "getpass", lambda prompt: "new-private-password")
    configure.main()
    saved = CameraAccount.load(active_generation(configure.ROOT) / "camera_account.json")
    assert saved.username == "new-user" and saved.password == "new-private-password"


@pytest.mark.parametrize("override", ["none", "cli", "environment"])
def test_private_router_password_is_never_sent_to_an_overridden_router(configure, monkeypatch, override):
    calls = fake_discovery(configure, monkeypatch)
    password_file = configure.ROOT / ".local/secrets/router_password"
    write_private(password_file, "private-router-password\n")
    monkeypatch.setattr(sys, "argv", ["configure_camera.py", "--discover-only"])
    if override == "cli":
        monkeypatch.setattr(sys, "argv", ["configure_camera.py", "--discover-only", "--router-url", "http://other.local"])
    elif override == "environment":
        monkeypatch.setenv("ESP32_ROUTER_URL", "http://other.local")
    configure.main()
    expected_router = "http://router.local" if override == "none" else "http://other.local"
    expected_password = "private-router-password" if override == "none" else None
    assert calls == [(expected_router, "192.168.4.2", expected_password)]


def test_credential_origin_never_aliases_explicit_port_zero_to_default(configure):
    assert configure.endpoint_origin("http://router.local:0") is None
    assert configure.endpoint_origin("rtsp://camera.local:0") is None
    assert configure.endpoint_origin("http://router.local") == configure.endpoint_origin("http://router.local:80")
    assert configure.endpoint_origin("rtsp://camera.local") == configure.endpoint_origin("rtsp://camera.local:554")


@pytest.mark.parametrize("override", ["none", "cli", "environment"])
def test_discovery_uses_ui_router_password_only_for_saved_origin(configure, monkeypatch, override):
    calls = fake_discovery(configure, monkeypatch)
    write_private(configure.ROOT / ".local/data/console.connections.json", json.dumps({
        "version": 1, "revision": 1, "generation": "",
        "values": {"router_url": "http://saved.local", "camera_ipv4": "192.168.4.3", "router_password": "ui-router-password"},
    }))
    monkeypatch.setattr(sys, "argv", ["configure_camera.py", "--discover-only"])
    if override == "cli":
        monkeypatch.setattr(sys, "argv", ["configure_camera.py", "--discover-only", "--router-url", "http://other.local"])
    elif override == "environment":
        monkeypatch.setenv("ESP32_ROUTER_URL", "http://other.local")
    configure.main()
    expected = ("http://saved.local", "192.168.4.3", "ui-router-password") if override == "none" else ("http://other.local", "192.168.4.3", None)
    assert calls == [expected]


def test_legacy_provisioning_refuses_to_silently_overwrite_ui_connections(configure, monkeypatch):
    write_private(configure.ROOT / ".local/data/console.connections.json", "{}")
    before = (configure.ROOT / ".env").read_text()
    monkeypatch.setattr(configure, "getpass", lambda *a: pytest.fail("must use Settings"))
    with pytest.raises(SystemExit):
        configure.main()
    assert (configure.ROOT / ".env").read_text() == before
    assert not list(configure.ROOT.glob(".local/secrets/cameras/*"))


@pytest.mark.parametrize("found", [[], [{"router_url": "http://192.168.1.47", "access": "mappings_available"}]])
def test_lan_scan_is_read_only_even_with_private_settings_present(configure, monkeypatch, capsys, found):
    write_private(configure.ROOT / ".local/data/console.connections.json", '{"private":"not-for-scanning"}')
    before = {p: p.read_bytes() for p in configure.ROOT.rglob("*") if p.is_file()}
    monkeypatch.setattr(sys, "argv", ["configure_camera.py", "--scan-network", "192.168.1.0/24"])
    def scan(network):
        assert network == "192.168.1.0/24"
        return found
    monkeypatch.setattr(configure, "scan_routers", scan)
    monkeypatch.setattr(configure, "discover_camera", lambda *a: pytest.fail("must not authorize or send saved secrets"))
    configure.main()
    text = capsys.readouterr().out
    assert "No passwords" in text and "unverified" in text
    assert "not-for-scanning" not in text
    assert before == {p: p.read_bytes() for p in configure.ROOT.rglob("*") if p.is_file()}


@pytest.mark.parametrize("extra", [["--manual"], ["--router-url", "http://other.local"], ["--reset-credentials"]])
def test_scan_rejects_configuration_mutation_flags(configure, monkeypatch, extra):
    monkeypatch.setattr(sys, "argv", ["configure_camera.py", "--scan-network", "192.168.1.0/24", *extra])
    monkeypatch.setattr(configure, "scan_routers", lambda *a: pytest.fail("validate before scanning"))
    with pytest.raises(SystemExit):
        configure.main()
