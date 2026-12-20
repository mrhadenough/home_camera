#!/usr/bin/env python3
"""Create private local console credentials. Never asks for a camera password."""

import argparse
from getpass import getpass
import os
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from camera_console.auth import hash_password  # noqa: E402
from camera_console.camera_config import gateway_config, write_private  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reset-password", action="store_true", help="Replace the console login hash")
    args = parser.parse_args()
    if os.getuid() == 0:
        parser.error("Run as your regular Linux user, not root")
    env = ROOT / ".env"
    configured = dict(re.findall(r"^\s*(APP_UID|APP_GID)\s*=\s*([^\n]*)", env.read_text(), re.MULTILINE)) if env.exists() else {}
    for key, actual in [("APP_UID", os.getuid()), ("APP_GID", os.getgid())]:
        value = os.environ.get(key, configured.get(key, str(1000 if env.exists() else actual))).strip().strip("\"'")
        if value != str(actual):
            parser.error(f"{key} in .env/environment must be {actual} for private local file access")
    secret_dir = ROOT / ".local" / "secrets"
    data_dir = ROOT / ".local" / "data"
    for directory in [ROOT / ".local", secret_dir, data_dir, data_dir / "gateway"]:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.chmod(0o700)
    target = secret_dir / "console_password_hash"
    if target.exists() and not args.reset_password:
        print("Console credentials already exist. Use --reset-password to replace them.")
    else:
        password = getpass("Choose a NEW console password (not your Tapo password, at least 12 characters): ")
        if len(password) < 12 or len(password) > 1024:
            parser.error("Password must be 12–1024 characters")
        if password != getpass("Confirm console password: "):
            parser.error("Passwords do not match")
        with tempfile.NamedTemporaryFile(mode="w", dir=secret_dir, delete=False) as temporary:
            temporary.write(hash_password(password) + "\n")
            temporary_path = Path(temporary.name)
        temporary_path.chmod(0o600)
        temporary_path.replace(target)
        print("Console password hash saved privately. No plaintext password was saved.")
    # Optional router admin secret: an empty file means no router login is needed.
    try:
        descriptor = os.open(secret_dir / "router_password", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass  # Never overwrite an existing router credential.
    else:
        os.close(descriptor)
    # Revision 0 is an inert default; camera setup creates immutable live revisions.
    (secret_dir / "cameras").mkdir(mode=0o700, exist_ok=True)
    camera_dir = secret_dir / "cameras" / "0"
    camera_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    account_file = camera_dir / "camera_account.json"
    if not account_file.exists():
        write_private(account_file, "{}\n")
    media_file = camera_dir / "go2rtc.yaml"
    if not media_file.exists():
        write_private(media_file, gateway_config())
    if not env.exists():
        env.write_text(f"APP_UID={os.getuid()}\nAPP_GID={os.getgid()}\nAPP_ORIGIN=http://localhost:8080\nAPP_ALLOW_INSECURE_HTTP=0\nAPP_DISABLE_AUTH=0\nAPP_USERNAME=admin\nWEB_BIND=127.0.0.1\nWEB_PORT=8080\nCAMERA_MODE=demo\nCAMERA_CONFIG_REVISION=0\n")
    print("Setup complete. Run: docker compose up --build -d")
    print("Open http://localhost:8080 and sign in as the APP_USERNAME in .env (default: admin).")
    print("After resetting the password, recreate the API to reload secrets and revoke old sessions:")
    print("  docker compose up -d --force-recreate api")


if __name__ == "__main__":
    main()
