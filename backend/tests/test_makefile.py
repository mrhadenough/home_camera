"""Exercise Make orchestration without Docker or real local credentials."""

import os
from pathlib import Path
import shutil
import subprocess

import pytest


TOOLS = f"compose run --rm --build --user {os.getuid()}:{os.getgid()} tools "
MONITOR = "scripts/install_monitoring.py --auto --trust-mdns"
ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(shutil.which("make") is None, reason="make is not installed")


@pytest.fixture
def make_project(tmp_path):
    shutil.copyfile(ROOT / "Makefile", tmp_path / "Makefile")
    runner = tmp_path / "runner"
    runner.write_text(
        '#!/bin/sh\n'
        'printf "%s\\n" "$*" >> "$CALL_LOG"\n'
        'case "$*" in *scripts/setup.py) exit "${SETUP_EXIT:-0}";; esac\n'
    )
    runner.chmod(0o700)
    env = os.environ.copy()
    for key in ("MAKEFLAGS", "MFLAGS", "MAKEOVERRIDES", "SETUP_EXIT"):
        env.pop(key, None)
    log = tmp_path / "calls"
    env["CALL_LOG"] = str(log)

    def run(*targets, setup_exit=0):
        env["SETUP_EXIT"] = str(setup_exit)
        result = subprocess.run(
            ["make", "--no-print-directory", f"PYTHON={runner}", f"COMPOSE={runner} compose", *targets],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )
        return result, log.read_text().splitlines()

    return run


@pytest.mark.parametrize("targets", [(), ("up",), ("-j4", "up")])
def test_up_runs_setup_before_starting_containers(make_project, targets):
    result, calls = make_project(*targets)
    assert result.returncode == 0, result.stderr
    assert calls == [TOOLS + "scripts/setup.py", "compose up --build -d", MONITOR]


def test_up_does_not_start_containers_if_setup_fails(make_project):
    result, calls = make_project("up", setup_exit=1)
    assert result.returncode != 0
    assert calls == [TOOLS + "scripts/setup.py"]


@pytest.mark.parametrize(
    ("target", "expected"),
    [("setup", [TOOLS + "scripts/setup.py"]), ("down", [MONITOR + " --disable", "compose down"]),
     ("stop", [MONITOR + " --disable", "compose down"]),
     ("camera-discover", [TOOLS + "scripts/configure_camera.py --discover-only"]),
     ("camera-setup", [TOOLS + "scripts/setup.py", TOOLS + "scripts/configure_camera.py"]),
     ("camera-connect", [TOOLS + "scripts/setup.py", TOOLS + "scripts/configure_camera.py", "compose up --build -d", MONITOR])],
)
def test_standalone_targets(make_project, target, expected):
    result, calls = make_project(target)
    assert result.returncode == 0, result.stderr
    assert calls == expected


@pytest.mark.parametrize("target,action", [("up", "up --build -d"), ("down", "down"), ("stop", "down"), ("camera-apply", "up -d --force-recreate api media")])
def test_normal_operations_preserve_applied_mdns_override(make_project, tmp_path, target, action):
    override = tmp_path / ".local/router-discovery/compose.json"
    override.parent.mkdir(parents=True)
    override.write_text("{}")
    result, calls = make_project(target)
    assert result.returncode == 0, result.stderr
    assert [call for call in calls if call.startswith("compose")][-1] == f"compose -f compose.yaml -f .local/router-discovery/compose.json {action}"


def test_monitor_hostname_can_be_changed(make_project):
    result, calls = make_project("stop", "MONITOR_ARGS=--hostname router.local")
    assert result.returncode == 0, result.stderr
    assert calls[0] == MONITOR + " --disable --hostname router.local"


def test_up_without_monitoring_stops_it_and_ignores_its_address(make_project, tmp_path):
    override = tmp_path / ".local/router-discovery/compose.json"
    override.parent.mkdir(parents=True)
    override.write_text("{}")
    result, calls = make_project("up", "MONITOR=off")
    assert result.returncode == 0, result.stderr
    assert calls == [TOOLS + "scripts/setup.py", MONITOR + " --disable", "compose up --build -d"]


@pytest.mark.parametrize("target", ["up", "stop"])
def test_works_without_python_on_the_host(make_project, target):
    result, calls = make_project(target, "PYTHON=no-such-python")
    assert result.returncode == 0, result.stderr
    assert not any("install_monitoring" in call for call in calls)


def test_firewall_check_runs_in_docker_and_needs_both_addresses(make_project):
    result, calls = make_project("firewall-check", "FROM=192.168.1.46", "TO=192.168.1.42")
    assert result.returncode == 0, result.stderr
    assert calls == [TOOLS + "scripts/migrate_firewall.py --from-ip 192.168.1.46 --to-ip 192.168.1.42"]


def test_firewall_check_without_addresses_only_explains(tmp_path):
    result = subprocess.run(["make", "-f", str(ROOT / "Makefile"), "COMPOSE=false", "firewall-check"],
                            cwd=tmp_path, capture_output=True, text=True, timeout=10)
    assert result.returncode != 0 and "Usage: make firewall-check" in result.stdout


def test_password_reset_reloads_the_api(make_project):
    result, calls = make_project("reset-password")
    assert result.returncode == 0, result.stderr
    assert calls == [TOOLS + "scripts/setup.py --reset-password", "compose up -d --force-recreate api"]


def test_discovery_options_replace_the_default(make_project):
    result, calls = make_project("camera-discover", "ARGS=--scan-network 192.168.1.0/24")
    assert result.returncode == 0, result.stderr
    assert calls == [TOOLS + "scripts/configure_camera.py --scan-network 192.168.1.0/24"]
