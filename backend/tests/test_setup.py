import importlib.util
from pathlib import Path
import stat
import sys

import pytest
from camera_console.auth import verify_password


@pytest.fixture
def setup_module(tmp_path, monkeypatch):
    path = Path(__file__).resolve().parents[2] / "scripts" / "setup.py"
    spec = importlib.util.spec_from_file_location("console_setup", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module.os, "getuid", lambda: 1000)
    monkeypatch.setattr(module.os, "getgid", lambda: 1000)
    monkeypatch.setattr(sys, "argv", [str(path)])
    return module


def test_setup_creates_private_hash_not_plaintext(setup_module, monkeypatch, capsys):
    password = "my-new-console-password"
    monkeypatch.setattr(setup_module, "getpass", lambda prompt: password)
    setup_module.main()
    root = setup_module.ROOT
    secret = root / ".local/secrets/console_password_hash"
    assert verify_password(password, secret.read_text().strip())
    assert password not in secret.read_text()
    assert stat.S_IMODE(secret.stat().st_mode) == 0o600
    assert stat.S_IMODE(secret.parent.stat().st_mode) == 0o700
    assert "APP_UID=1000" in (root / ".env").read_text()
    assert "APP_ALLOW_INSECURE_HTTP=0" in (root / ".env").read_text()
    router_secret = root / ".local/secrets/router_password"
    assert router_secret.read_text() == ""
    assert stat.S_IMODE(router_secret.stat().st_mode) == 0o600
    router_secret.write_text("existing-router-password")
    assert password not in capsys.readouterr().out
    previous = secret.read_text()
    env = root / ".env"
    env.write_text(env.read_text().replace("APP_USERNAME=admin", "APP_USERNAME=operator"))
    previous_env = env.read_text()
    with monkeypatch.context() as no_prompt:
        no_prompt.setattr(setup_module, "getpass", lambda prompt: pytest.fail("existing credentials must not prompt"))
        setup_module.main()
    assert secret.read_text() == previous
    assert env.read_text() == previous_env
    assert router_secret.read_text() == "existing-router-password"
    assert stat.S_IMODE((root / ".local/data").stat().st_mode) == 0o700
    assert stat.S_IMODE((root / ".local/data/gateway").stat().st_mode) == 0o700
    monkeypatch.setattr(sys, "argv", ["setup.py", "--reset-password"])
    setup_module.main()
    assert secret.read_text() != previous


def test_setup_rejects_short_password(setup_module, monkeypatch):
    monkeypatch.setattr(setup_module, "getpass", lambda prompt: "short")
    with pytest.raises(SystemExit):
        setup_module.main()
    assert not (setup_module.ROOT / ".local/secrets/console_password_hash").exists()


def test_existing_env_with_wrong_uid_fails_before_password_prompt(setup_module, monkeypatch):
    (setup_module.ROOT / ".env").write_text("APP_UID=1234\nAPP_GID=1000\n")
    monkeypatch.setattr(setup_module, "getpass", lambda prompt: pytest.fail("must validate ownership first"))
    with pytest.raises(SystemExit):
        setup_module.main()
    assert not (setup_module.ROOT / ".local").exists()


def test_environment_uid_override_is_checked(setup_module, monkeypatch):
    monkeypatch.setenv("APP_UID", "1234")
    with pytest.raises(SystemExit):
        setup_module.main()
