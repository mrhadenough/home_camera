#!/usr/bin/env python3
"""Review/apply adopted service rule moves; never starts the application.

Default: move the service destination to a new router address. --to-ip explicitly
authorizes authenticated management requests to this address.
--client: replace an allowed client (the console server) address instead; the router
is reached at --router-ip.
Without --approve this only reads the router and prints an exact diff.
"""
import argparse
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from camera_console.connections import PrivateConnections  # noqa: E402
from camera_console.firewall import CameraFirewall  # noqa: E402
from camera_console.firewall_migration import ClientMigration, DestinationMigration, NothingToMigrate  # noqa: E402
from camera_console.router_firewall import FirewallError  # noqa: E402
from camera_console.router_network import private_ipv4  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / ".local/data")
    parser.add_argument("--from-ip", required=True, type=private_ipv4)
    parser.add_argument("--to-ip", required=True, type=private_ipv4,
                        help="Explicitly authorize router authentication at this private IPv4")
    parser.add_argument("--connect-ip", type=private_ipv4,
                        help="Separately authorize management transport if DHCP moved again during recovery (default: --to-ip)")
    parser.add_argument("--client", action="store_true",
                        help="Replace the allowed client address FROM with TO (for example after the server's address changed)")
    parser.add_argument("--router-ip", type=private_ipv4,
                        help="With --client: the router's current address; authorizes management requests to it")
    parser.add_argument("--approve", help="Exact SHA256 approval from the reviewed diff; authorizes adoption/application")
    parser.add_argument("--resume", action="store_true", help="Explicitly resume the journal with its original approval")
    args = parser.parse_args(argv)
    if args.resume and not args.approve:
        parser.error("--resume requires the original --approve digest")
    if args.connect_ip and not args.resume:
        parser.error("--connect-ip is reserved for explicitly approved --resume recovery")
    if args.client != bool(args.router_ip):
        parser.error("--client and --router-ip go together")
    try:
        document = json.loads((args.data_dir / "console.connections.json").read_text())
        if document["version"] != 1:
            raise FirewallError("Unsupported saved connection format.")
        values = PrivateConnections(**document["values"])
        if not values.router_url or not values.camera_ipv4:
            raise FirewallError("Saved router/camera settings are required.")
        settings = SimpleNamespace(router_url=values.router_url, camera_ipv4=values.camera_ipv4,
                                   router_password_file=None, router_hostname="", router_resolved_ipv4="",
                                   database=args.data_dir / "console.sqlite3")
        service = CameraFirewall(settings, password=values.router_password.get_secret_value())
        # Preserve .base as the existing durable policy/lock identity. Only this
        # explicit invocation's management transport uses the authorized address.
        parsed = urlsplit(service.toggle.router.base)
        address = args.connect_ip or args.router_ip or args.to_ip
        authority = address + (f":{parsed.port}" if parsed.port is not None else "")
        service.toggle.router.transport_base = urlunsplit((parsed.scheme, authority, "", "", ""))
        migration = (ClientMigration if args.client else DestinationMigration)(service)
        if args.approve:
            result = migration.apply(args.from_ip, args.to_ip, args.approve, resume=args.resume)
        else:
            proposal = migration.preview(args.from_ip, args.to_ip)
            result = {key: proposal[key] for key in ("router", "camera", "source", "target", "changes", "approval")}
            result["notice"] = "Review/adopt ONLY these service rules. Re-run with --approve DIGEST to apply. Camera Internet block stays in place."
        result["management_ipv4"] = address
        if not args.client and address != args.to_ip:
            result["warning"] = "Management moved again. This approval only repairs the ORIGINAL target; review a separate migration to the current address afterward."
        print(json.dumps(result, indent=2))
        return 0
    except NothingToMigrate:
        what = "allow" if args.client else "point at"
        print(f"Nothing to do: no camera rules {what} {args.from_ip}. No changes were made.")
        return 0
    except (FirewallError, OSError, ValueError, TypeError, KeyError):
        # Credentials and raw transport failures must not reach logs/output.
        print("Migration not completed. Verify connectivity, exact policy/approval and the private migration journal; do not clear ACLs or blindly retry.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
