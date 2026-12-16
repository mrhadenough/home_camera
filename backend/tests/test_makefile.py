"""Exercise Make orchestration without Docker or real local credentials."""

import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(shutil.which("make") is None, reason="make is not installed")


@pytest.fixture
def make_project(tmp_path):
    shutil.copyfile(ROOT / "Makefile", tmp_path / "Makefile")
    runner = tmp_path / "runner"
    runner.write_text(
        '#!/bin/sh\n'
        'printf "%s\\n" "$*" >> "$CALL_LOG"\n'
        'if [ "$1" = scripts/setup.py ]; then exit "${SETUP_EXIT:-0}"; fi\n'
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
    assert calls == ["scripts/setup.py", "compose up --build -d"]


def test_up_does_not_start_containers_if_setup_fails(make_project):
    result, calls = make_project("up", setup_exit=1)
    assert result.returncode != 0
    assert calls == ["scripts/setup.py"]


@pytest.mark.parametrize(
    ("target", "expected"),
    [("setup", ["scripts/setup.py"]), ("down", ["compose down"]),
     ("camera-discover", ["scripts/configure_camera.py --discover-only"]),
     ("camera-setup", ["scripts/setup.py", "scripts/configure_camera.py"]),
     ("camera-connect", ["scripts/setup.py", "scripts/configure_camera.py", "compose up --build -d"])],
)
def test_standalone_targets(make_project, target, expected):
    result, calls = make_project(target)
    assert result.returncode == 0, result.stderr
    assert calls == expected
