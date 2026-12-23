"""User-service installation without systemd, Docker, credentials or LAN access."""

import importlib.util
import json
from pathlib import Path
import stat
import subprocess
from types import SimpleNamespace

import pytest


@pytest.fixture
def installer(tmp_path, monkeypatch):
    path = Path(__file__).resolve().parents[2] / "scripts/install_monitoring.py"
    spec = importlib.util.spec_from_file_location("install_monitoring_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root = tmp_path / "project"
    (root / "scripts").mkdir(parents=True)
    (root / "compose.yaml").write_text("services: {}\n")
    (root / "scripts/watch_router.py").write_text("# fixture\n")
    config = tmp_path / "config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.setattr(module.sys, "platform", "linux")
    monkeypatch.setattr(module.sys, "executable", "/usr/bin/python3")
    monkeypatch.setattr(module.shutil, "which", lambda name, **kwargs: "/usr/bin/" + name)
    target = config / "systemd/user" / module.UNIT
    calls = []
    failures = {}
    def run(command, **kwargs):
        calls.append(command)
        assert kwargs["shell"] is False and kwargs["check"] is False
        assert kwargs["stdin"] == kwargs["stderr"] == subprocess.DEVNULL
        assert kwargs["timeout"] in (15, 180)
        assert kwargs["stdout"] in (subprocess.PIPE, subprocess.DEVNULL)
        action = next((name for name in ("daemon-reload", "enable", "disable", "is-active", "show") if name in command), "version")
        if isinstance(failures.get(action), Exception):
            raise failures[action]
        if "show" in command and module.UNIT in command:
            if target.is_file():
                output = f"LoadState=loaded\nFragmentPath={target}\nDropInPaths=\n".encode()
            else:
                output = b"LoadState=not-found\nFragmentPath=\nDropInPaths=\n"
        elif "loginctl" in command[0]:
            output = b"no\n"
        else:
            output = b"fixture\n"
        return SimpleNamespace(returncode=failures.get(action, 0), stdout=output)
    monkeypatch.setattr(module.subprocess, "run", run)
    return SimpleNamespace(module=module, root=root, target=target, calls=calls, failures=failures,
                           args=["--root", str(root), "--trust-mdns"])


def test_enable_is_private_idempotent_and_reports_linger_requirement(installer, capsys):
    i = installer
    assert i.module.main(i.args) == 0
    unit = i.target.read_bytes()
    inode = i.target.stat().st_ino
    assert stat.S_IMODE(i.target.stat().st_mode) == 0o600
    assert b"Restart=on-failure" in unit and b"WantedBy=default.target" in unit
    assert b"--apply --trust-mdns" in unit
    assert str(i.root).encode() in unit
    assert i.module.main(i.args) == 0
    assert i.target.read_bytes() == unit and i.target.stat().st_ino == inode
    text = capsys.readouterr().out
    assert "enabled and active" in text and "lingering is not confirmed" in text
    assert any("enable" in command and "--now" in command for command in i.calls)
    assert all("sudo" not in command and "enable-linger" not in command for command in i.calls)
    assert not (i.root / ".local").exists()


def test_disable_only_own_unit_and_retains_all_project_records(installer, capsys):
    i = installer
    assert i.module.main(i.args) == 0
    private = i.root / ".local/data/firewall"
    private.mkdir(parents=True)
    record = private / "restore.json"
    record.write_text("restoration intent")
    unit = i.target.read_bytes()
    i.calls.clear()
    assert i.module.main([*i.args, "--disable"]) == 0
    assert i.target.read_bytes() == unit
    assert record.read_text() == "restoration intent"
    assert any("disable" in command and "--now" in command for command in i.calls)
    assert not any("docker" in command[0] for command in i.calls)
    assert "Saved settings were kept" in capsys.readouterr().out


def test_no_matching_service_cannot_be_disabled(installer):
    assert installer.module.main([*installer.args, "--disable"]) == 1
    assert not installer.target.exists()
    assert not any("disable" in command for command in installer.calls)


@pytest.mark.parametrize("arguments", [[], ["--trust"], ["--trust-mdns", "--hostname", "evil.example"],
                                           ["--trust-mdns", "--hostname", "r.local;id"]])
def test_requires_explicit_trust_and_valid_hostname_before_host_calls(installer, arguments):
    with pytest.raises(SystemExit):
        installer.module.main(arguments)
    assert installer.calls == []
    assert not installer.target.exists()


@pytest.mark.parametrize("kind", ["platform", "root", "privileged"])
def test_only_regular_linux_user(installer, monkeypatch, kind):
    if kind == "platform":
        monkeypatch.setattr(installer.module.sys, "platform", "darwin")
    elif kind == "root":
        monkeypatch.setattr(installer.module.os, "getuid", lambda: 0)
    else:
        monkeypatch.setattr(installer.module.os, "geteuid", lambda: 0)
    with pytest.raises(SystemExit):
        installer.module.main(installer.args)
    assert installer.calls == []


@pytest.mark.parametrize("action", ["show", "version"])
def test_prerequisite_failure_happens_before_writes(installer, action):
    installer.failures[action] = 1
    assert installer.module.main(installer.args) == 1
    assert not installer.target.exists()


@pytest.mark.parametrize("action", ["daemon-reload", "enable", "is-active"])
def test_service_failure_never_reports_success_and_can_be_retried(installer, capsys, action):
    installer.failures[action] = subprocess.TimeoutExpired("secret private diagnostic", 15)
    assert installer.module.main(installer.args) == 1
    captured = capsys.readouterr()
    assert "secret private" not in captured.err
    assert "enabled and active" not in captured.out
    installer.failures.clear()
    assert installer.module.main(installer.args) == 0


@pytest.mark.parametrize("kind", ["unknown", "symlink", "dropin", "hardlink"])
def test_existing_conflicts_are_never_overwritten(installer, tmp_path, kind):
    i = installer
    i.target.parent.mkdir(parents=True)
    original = tmp_path / "unrelated"
    original.write_text("preserve")
    if kind == "unknown":
        i.target.write_text("other project")
    elif kind == "symlink":
        i.target.symlink_to(original)
    elif kind == "dropin":
        (i.target.parent / (i.module.UNIT + ".d")).mkdir()
    else:
        i.target.hardlink_to(original)
    assert i.module.main(i.args) == 1
    assert original.read_text() == "preserve"
    assert not any("enable" in command for command in i.calls)
    if kind == "unknown":
        assert i.target.read_text() == "other project"


def test_service_from_another_project_is_not_replaced_or_disabled(installer):
    i = installer
    assert i.module.main(i.args) == 0
    unit = i.target.read_bytes()
    other = i.root.with_name("other-project")
    (other / "scripts").mkdir(parents=True)
    (other / "scripts/watch_router.py").write_text("# fixture")
    (other / "compose.yaml").write_text("services: {}")
    for extra in ([], ["--disable"]):
        assert i.module.main(["--root", str(other), "--trust-mdns", *extra]) == 1
    assert i.target.read_bytes() == unit


@pytest.mark.parametrize("component", ["root", "config"])
def test_symlink_ancestors_are_rejected(installer, monkeypatch, component):
    i = installer
    link = i.root.parent / "linked"
    if component == "root":
        link.symlink_to(i.root, target_is_directory=True)
        args = ["--root", str(link), "--trust-mdns"]
    else:
        config = i.target.parent.parent.parent
        config.mkdir()
        link.symlink_to(config, target_is_directory=True)
        monkeypatch.setenv("XDG_CONFIG_HOME", str(link))
        args = i.args
    assert i.module.main(args) == 1
    assert not i.target.exists()


@pytest.mark.parametrize("path", ["/tmp/space here", "/tmp/a%h", "/tmp/a$USER", "/tmp/a\nExecStart=evil", "/tmp/a/../b"])
def test_unsupported_systemd_paths_rejected(installer, path):
    with pytest.raises(installer.module.InstallError):
        installer.module.safe_path(Path(path))


def test_missing_tools_do_not_write_service(installer, monkeypatch):
    monkeypatch.setattr(installer.module.shutil, "which", lambda name, **kwargs: None)
    assert installer.module.main(installer.args) == 1
    assert not installer.target.exists()


def save_router(i, url):
    path = i.root / ".local/data/console.connections.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"version": 1, "values": {"router_url": url}}))


def resolve_to(i, monkeypatch, address):
    fake = i.module.subprocess.run
    def run(command, **kwargs):
        if command[0] in {"getent", "avahi-resolve-host-name"}:
            return SimpleNamespace(returncode=0, stdout=f"{address} STREAM\n".encode())
        return fake(command, **kwargs)
    monkeypatch.setattr(i.module.subprocess, "run", run)


def test_auto_starts_when_the_name_is_the_saved_router(installer, monkeypatch):
    save_router(installer, "http://192.168.1.42")
    resolve_to(installer, monkeypatch, "192.168.1.42")
    assert installer.module.main([*installer.args, "--auto"]) == 0
    assert installer.target.is_file()


@pytest.mark.parametrize("saved", [None, "", "http://192.168.1.99"])
def test_auto_leaves_a_new_or_different_setup_alone(installer, monkeypatch, capsys, saved):
    if saved is not None:
        save_router(installer, saved)
    resolve_to(installer, monkeypatch, "192.168.1.42")
    assert installer.module.main([*installer.args, "--auto"]) == 0
    assert not installer.target.exists() and installer.calls == []
    assert "not started" in capsys.readouterr().out


def test_auto_restarts_an_installed_service_after_the_address_changed(installer, monkeypatch):
    i = installer
    assert i.module.main(i.args) == 0
    save_router(i, "http://192.168.1.46")
    resolve_to(i, monkeypatch, "192.168.1.42")
    assert i.module.main([*i.args, "--auto", "--disable"]) == 0
    i.calls.clear()
    assert i.module.main([*i.args, "--auto"]) == 0
    assert any("enable" in command for command in i.calls)


def test_auto_stop_without_a_service_does_nothing(installer):
    assert installer.module.main([*installer.args, "--auto", "--disable"]) == 0
    assert installer.calls == []


def test_auto_problem_warns_on_start_but_fails_on_stop(installer, capsys):
    i = installer
    assert i.module.main(i.args) == 0
    i.failures.update({"enable": 1, "disable": 1})
    assert i.module.main([*i.args, "--auto"]) == 0
    assert "Warning: router address monitoring is not running" in capsys.readouterr().err
    assert i.module.main([*i.args, "--auto", "--disable"]) == 1


def test_auto_skips_hosts_without_systemd(installer, monkeypatch, capsys):
    monkeypatch.setattr(installer.module.shutil, "which", lambda name, **kwargs: None)
    with pytest.raises(SystemExit) as result:
        installer.module.main([*installer.args, "--auto"])
    assert result.value.code == 0 and "skipped" in capsys.readouterr().out
