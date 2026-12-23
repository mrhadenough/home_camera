#!/usr/bin/env python3
"""Run the router watcher as a Linux systemd USER service.

`make up` and `make stop` call this with --auto. No credentials are used and no packages, firewall rules or lingering settings are
changed. mDNS need not be available at installation time: the watcher retries.
"""

import argparse
from contextlib import contextmanager
import importlib.util
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
UNIT = "camera-router-watch.service"
SERVICE_PATH = "/usr/local/bin:/usr/bin:/bin"
TIMEOUT = 15
ACTION_TIMEOUT = 180  # The watcher's bounded Docker shutdown can take 150 seconds.


class InstallError(Exception):
    """Fixed, public-safe installation diagnostics only."""


def safe_path(path):
    # Deliberately support a conservative subset instead of systemd's distinct
    # quoting, specifier (%) and ExecStart environment ($) expansion grammars.
    path = Path(path).absolute()
    if ".." in path.parts or not re.fullmatch(r"/[A-Za-z0-9_./-]+", str(path)):
        raise InstallError("Unsupported path; use absolute ASCII paths without spaces or special characters.")
    return path


@contextmanager
def directory_fd(path, create=False):
    """Walk every component without following symlinks, including ancestors."""
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            try:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                if create:
                    raise
                yield None
                return
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def run(command, *, capture=False, required=True, timeout=TIMEOUT):
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, shell=False, check=False, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        if required:
            raise InstallError("A required service/prerequisite command could not complete.") from None
        return None
    if required and result.returncode:
        raise InstallError("A required service/prerequisite command failed; check your user manager and prerequisites.")
    return result


def systemctl(tool, *arguments, **kwargs):
    return run([tool, "--user", "--no-pager", "--no-ask-password", *arguments], **kwargs)


def check_manager_unit(tool, target, *, require_loaded=False):
    result = systemctl(tool, "show", "--property=LoadState", "--property=FragmentPath",
                       "--property=DropInPaths", UNIT, capture=True, required=False)
    if result is None or len(result.stdout) > 8192:
        raise InstallError("Could not inspect the user service safely.")
    try:
        fields = dict(line.split("=", 1) for line in result.stdout.decode("ascii").splitlines())
    except (ValueError, UnicodeError):
        raise InstallError("Could not inspect the user service safely.") from None
    if set(fields) != {"LoadState", "FragmentPath", "DropInPaths"}:
        raise InstallError("Could not inspect the user service safely.")
    if fields == {"LoadState": "not-found", "FragmentPath": "", "DropInPaths": ""} and not require_loaded:
        return False
    if (result.returncode or fields["LoadState"] != "loaded"
            or fields["FragmentPath"] != str(target) or fields["DropInPaths"]):
        raise InstallError("Conflicting user service or drop-ins; nothing will be overwritten.")
    return True


def existing_unit(fd, expected):
    if fd is None:
        return False
    try:
        os.stat(UNIT + ".d", dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        pass
    else:
        raise InstallError("Conflicting service drop-in directory; nothing will be overwritten.")
    try:
        file_fd = os.open(UNIT, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except FileNotFoundError:
        return False
    with os.fdopen(file_fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size != len(expected)
                or stream.read(len(expected) + 1) != expected):
            raise InstallError("Conflicting service; only an exact private unit for this project and options is accepted.")
    return True


def write_unit(fd, expected):
    # Publish a complete private inode with link(), not replace(): a concurrent
    # installer or newly appearing symlink must never be overwritten.
    temporary = ".router-watch-" + secrets.token_hex(12)
    file_fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    try:
        with os.fdopen(file_fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(expected)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, UNIT, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        except FileExistsError:
            if not existing_unit(fd, expected):
                raise InstallError("Service changed during installation; retry safely.") from None
    finally:
        os.unlink(temporary, dir_fd=fd)
    os.fsync(fd)


def unit_text(root, interpreter, hostname):
    return ("# Managed by scripts/install_monitoring.py; exact contents identify ownership.\n"
            "[Unit]\nDescription=Camera console ESP32 mDNS transport watcher\n"
            "After=network-online.target\n\n[Service]\nType=simple\n"
            f"WorkingDirectory={root}\nEnvironment=PATH={SERVICE_PATH}\n"
            f"ExecStart={interpreter} {root}/scripts/watch_router.py --root {root} "
            f"--hostname {hostname} --apply --trust-mdns\n"
            "Restart=on-failure\nRestartSec=10\nTimeoutStopSec=150\n"
            "NoNewPrivileges=true\nUMask=0077\n\n[Install]\nWantedBy=default.target\n").encode("ascii")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--trust-mdns", action="store_true", required=True,
                        help="Explicitly authorize unauthenticated mDNS transport")
    parser.add_argument("--auto", action="store_true",
                        help="For make: do nothing where the service is not needed or not possible")
    parser.add_argument("--hostname", default="esp32-nat-router.local")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--disable", action="store_true", help="Stop/disable the exact installed unit; retain records")
    args = parser.parse_args(argv)
    if args.auto and (sys.platform != "linux" or not shutil.which("systemctl")):
        if not args.disable:
            print("Router address monitoring skipped: it requires Linux with systemd.")
        raise SystemExit(0)
    if sys.platform != "linux":
        parser.error("Monitoring installation requires Linux with a systemd user manager.")
    if os.getuid() == 0 or os.geteuid() != os.getuid():
        parser.error("Run as your regular Linux deployment user, not root or a privileged wrapper.")
    # Import by the installer's sibling path, never via cwd, sys.path or --root.
    # Lazy loading also permits a useful platform error before fcntl is imported.
    spec = importlib.util.spec_from_file_location("_install_router_helpers", Path(__file__).with_name("watch_router.py"))
    helpers = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helpers)
    try:
        args.hostname = helpers.normalize_hostname(args.hostname)
    except ValueError:
        parser.error("Use a single ASCII hostname under .local.")
    args.helpers = helpers
    return args


def saved_router_has_name(args, root):
    """Trust the name on first use only if it leads to the router saved in Settings."""
    try:
        document = args.helpers.read_json(root / ".local/data/console.connections.json")
        host = urlsplit(document["values"]["router_url"]).hostname
        return bool(host) and args.helpers.resolve_ipv4(args.hostname) == host
    except (args.helpers.WatchError, OSError, ValueError, TypeError, KeyError, AttributeError):
        return False


def install(args):
    root = safe_path(args.root)
    interpreter = safe_path(sys.executable)
    if not interpreter.is_file() or not os.access(interpreter, os.X_OK):
        raise InstallError("An absolute executable Python interpreter is required.")
    with directory_fd(root) as fd:
        if fd is None or not stat.S_ISREG(os.stat("compose.yaml", dir_fd=fd, follow_symlinks=False).st_mode):
            raise InstallError("Project root must contain compose.yaml and scripts/watch_router.py.")
    with directory_fd(root / "scripts") as fd:
        if fd is None or not stat.S_ISREG(os.stat("watch_router.py", dir_fd=fd, follow_symlinks=False).st_mode):
            raise InstallError("Project root must contain compose.yaml and scripts/watch_router.py.")

    config = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    if not config.is_absolute():
        raise InstallError("XDG_CONFIG_HOME must be absolute.")
    unit_dir = safe_path(config / "systemd/user")
    target = unit_dir / UNIT
    if args.auto and not os.path.lexists(target):
        if args.disable:
            return
        # Without a saved router the watcher would only stop a working console.
        if not saved_router_has_name(args, root):
            print(f"Router address monitoring not started: {args.hostname} is not the router saved in Settings. "
                  "This is normal before the camera is connected.")
            return
    tool = shutil.which("systemctl")
    if not tool:
        raise InstallError("systemctl is required; no packages were installed.")
    systemctl(tool, "show", "--property=Version", "--value")

    expected = unit_text(root, interpreter, args.hostname)
    loaded = check_manager_unit(tool, target)
    with directory_fd(unit_dir) as fd:
        present = existing_unit(fd, expected)
    if loaded and not present:
        raise InstallError("A loaded service has no matching installed unit; resolve the conflict first.")
    if args.disable:
        if not present:
            raise InstallError("No matching installed service to disable.")
        systemctl(tool, "disable", "--now", UNIT, timeout=ACTION_TIMEOUT)
        print("Router address monitoring stopped. Saved settings were kept.")
        return

    # Use a fixed service PATH, not the login shell's possibly different PATH.
    # Checking tool versions is read-only; DNS/daemon availability can recover later.
    tools = [shutil.which(name, path=SERVICE_PATH)
             for name in ("docker", "getent", "avahi-resolve-host-name")]
    if not tools[0] or not any(tools[1:]):
        raise InstallError("Docker Compose and getent or avahi-resolve-host-name must be on the service PATH.")
    run([tools[0], "compose", "version"])

    with directory_fd(unit_dir, create=True) as fd:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise InstallError("The user service directory must be owned by you and not writable by others.")
        if not existing_unit(fd, expected):
            write_unit(fd, expected)
    systemctl(tool, "daemon-reload")
    # Reload may reveal previously unloaded drop-ins or a different service.
    check_manager_unit(tool, target, require_loaded=True)
    systemctl(tool, "enable", "--now", UNIT, timeout=ACTION_TIMEOUT)
    systemctl(tool, "is-active", "--quiet", UNIT)
    print(f"Router address monitoring enabled and active for {args.hostname}.")
    loginctl = shutil.which("loginctl")
    linger = run([loginctl, "show-user", str(os.getuid()), "--property=Linger", "--value"],
                 capture=True, required=False) if loginctl else None
    if linger is None or linger.returncode or linger.stdout.strip() != b"yes":
        print("Warning: lingering is not confirmed enabled. Autostart at boot and operation after logout "
              "require an administrator to enable lingering; no lingering settings were changed.")


def main(argv=None):
    args = parse_args(argv)
    try:
        install(args)
    except (InstallError, OSError, ValueError) as exc:
        # Never echo exception text, command output, or file contents.
        message = str(exc) if isinstance(exc, InstallError) else "Installation failed: check project files and private, non-symlink service paths."
        if args.auto and not args.disable:
            # The console is already running; report this without failing `make up`.
            print(f"Warning: router address monitoring is not running. {message}", file=sys.stderr)
            return 0
        print(message, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
