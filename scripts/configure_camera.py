#!/usr/bin/env python3
"""Discover the camera through its ESP32 router and authorize it privately. Never changes the firewall or moves the camera."""

import argparse
from getpass import getpass
import json
import os
from pathlib import Path
import re
import secrets
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))
from camera_console.camera_config import CameraAccount, gateway_config, write_private  # noqa: E402
from camera_console.discovery import DiscoveryError, discover_camera, port_reachable, probe_rtsp, scan_routers  # noqa: E402
from camera_console.router_network import RouterNetwork  # noqa: E402
from watch_router import compose_document, normalize_hostname, private_ipv4, read_json  # noqa: E402


def set_values(text, values):
    lines = []
    remaining = dict(values)
    for line in text.splitlines():
        match = re.match(r"^\s*(CAMERA_MODE|CAMERA_CONFIG_REVISION)\s*=", line)
        if match:
            key = match.group(1)
            if key in remaining:
                lines.append(f"{key}={remaining.pop(key)}")
        else:
            lines.append(line)
    lines.extend(f"{key}={value}" for key, value in remaining.items())
    return "\n".join(lines) + "\n"


def local_values(text):
    # Deliberately do not execute/source .env or load console/cloud credentials.
    return {key: value.strip().strip("\"'") for key, value in re.findall(
        r"^\s*(APP_UID|APP_GID|ESP32_ROUTER_URL|CAMERA_IPV4|CAMERA_CONFIG_REVISION)\s*=\s*([^\n]*)", text, re.MULTILINE)}


def previous_account(values):
    revision = values.get("CAMERA_CONFIG_REVISION", "0")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", revision):
        return None
    try:
        return CameraAccount.load(ROOT / ".local/secrets/cameras" / revision / "camera_account.json")
    except ValueError:
        return None


def endpoint_origin(url):
    try:
        parsed = urlsplit(url)
        if (parsed.scheme not in {"http", "https", "rtsp"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or any(ord(c) < 33 or ord(c) == 127 for c in url)):
            return None
        port = parsed.port
        if port == 0:
            return None
        return parsed.scheme, parsed.hostname.lower(), port if port is not None else {"http": 80, "https": 443, "rtsp": 554}[parsed.scheme]
    except ValueError:
        return None


def may_reuse_account(previous, rtsp_url, onvif_url):
    # Never silently transfer a saved password to a newly selected destination.
    return (previous is not None
            and endpoint_origin(rtsp_url) is not None
            and endpoint_origin(previous.rtsp_url) == endpoint_origin(rtsp_url)
            and (not onvif_url or (endpoint_origin(onvif_url) is not None
                                  and endpoint_origin(previous.onvif_url) == endpoint_origin(onvif_url))))


def discovery_router_transport(router_url, configured_url):
    """Use only an already authorized mapping, never authorize a new origin."""
    origin = endpoint_origin(configured_url)
    if origin is None or endpoint_origin(router_url) != origin:
        return router_url, None
    override = ROOT / ".local/router-discovery/compose.json"
    try:
        document = read_json(override)
        if document is None and not os.path.lexists(override):
            return router_url, None  # No applied override: keep static discovery unchanged.
        environment = document["services"]["api"]["environment"]
        hostname = normalize_hostname(environment["ROUTER_MDNS_HOSTNAME"])
        address = private_ipv4(environment["ROUTER_MDNS_IPV4"])
        if document != compose_document(hostname, address):
            raise ValueError
        network = RouterNetwork(SimpleNamespace(
            router_hostname=hostname, router_resolved_ipv4=address, router_url=configured_url,
            database=ROOT / ".local/data/console.sqlite3"))
        if network.path.parent.is_symlink() or not network.ready():
            raise ValueError
    except (OSError, ValueError, TypeError, KeyError):
        raise DiscoveryError(
            "Monitored router transport is invalid or not current; no request sent. "
            "Check the router watcher; saved router IP fallback is disabled.") from None
    # Host tools may have neither mDNS nor Compose extra_hosts. Pin this read-only
    # diagnostic to the validated active/observed IP, not a second DNS lookup.
    parsed = urlsplit(router_url)
    if parsed.scheme not in {"http", "https"} or parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise DiscoveryError("Invalid router origin")
    authority = address + (f":{parsed.port}" if parsed.port is not None else "")
    effective = urlunsplit((parsed.scheme, authority, parsed.path, parsed.query, parsed.fragment))
    print(f"Saved router identity: {configured_url}")
    print(f"Effective router: {effective} (monitored {hostname}; saved identity unchanged)")
    return effective, network.ready


def discovered_endpoints(args, configured, parser):
    saved = None
    saved_file = ROOT / ".local/data/console.connections.json"
    if saved_file.exists():
        try:
            # Keep host-side setup standard-library-only; the API validates the
            # full document. Read only the fields needed for read-only discovery.
            if saved_file.stat().st_size > 32768:
                raise ValueError
            document = json.loads(saved_file.read_text())
            saved = document["values"]
            if (document["version"] != 1 or not isinstance(saved, dict)
                    or not all(isinstance(saved.get(key), str) for key in ("router_url", "camera_ipv4", "router_password"))):
                raise ValueError
        except (OSError, ValueError, TypeError, KeyError):
            parser.error("Cannot read private Settings configuration")
        configured = {**configured, "ESP32_ROUTER_URL": saved["router_url"], "CAMERA_IPV4": saved["camera_ipv4"]}
    router_url = args.router_url or os.environ.get("ESP32_ROUTER_URL", configured.get("ESP32_ROUTER_URL", ""))
    if not router_url:
        if args.discover_only:
            parser.error("Set ESP32_ROUTER_URL or pass --router-url with the ESP32 address")
        router_url = input("ESP32 router address: ").strip()
    camera_ip = args.camera_ipv4 or os.environ.get("CAMERA_IPV4", configured.get("CAMERA_IPV4", ""))
    password_file = ROOT / ".local/secrets/router_password"
    try:
        # The persisted administrator password belongs only to the persisted router.
        # An environment/CLI override must not send it to another login endpoint.
        saved_origin = endpoint_origin(configured.get("ESP32_ROUTER_URL", ""))
        if saved is not None:
            router_password = (saved["router_password"] or None) if saved_origin is not None and endpoint_origin(router_url) == saved_origin else None
        elif password_file.exists() and saved_origin is not None and endpoint_origin(router_url) == saved_origin:
            if password_file.stat().st_size > 8192:
                raise ValueError
            router_password = password_file.read_text().rstrip("\r\n") or None
        else:
            router_password = None
        transport_url, network_ready = (discovery_router_transport(router_url, configured.get("ESP32_ROUTER_URL", ""))
                                        if args.discover_only else (router_url, None))
        found = discover_camera(transport_url, camera_ip, router_password,
                                **({"network_ready": network_ready} if network_ready is not None else {}))
    except (DiscoveryError, OSError, ValueError) as exc:
        if isinstance(exc, DiscoveryError):
            parser.error(str(exc))
        parser.error("Cannot read the private router password file")
    def probe(operation, url):
        if network_ready is not None and not network_ready():
            parser.error("Monitored router transport is no longer current; no probe sent and no configuration changed")
        return operation(url)

    print(f"Camera mapping found behind ESP32: {found.camera_ipv4}")
    print(f"RTSP: {found.rtsp_url}")
    status = probe(probe_rtsp, found.rtsp_url)
    messages = {
        "authentication_required": "RTSP reachable: camera requests a local Camera Account (401). This is not verified playback.",
        "description_available": "RTSP description reachable (200). Video playback is not yet verified.",
        "unreachable": "RTSP unreachable: check the mapping, camera power and authorized client firewall rules.",
        "unexpected_response": "RTSP did not return a usable description; check the camera service and mapping.",
    }
    print(messages[status])
    if found.onvif_url:
        print(f"ONVIF: {found.onvif_url}")
        print("ONVIF TCP port reachable; authentication/capabilities not yet verified." if probe(port_reachable, found.onvif_url)
              else "ONVIF TCP port unreachable; check its mapping and firewall rules.")
    else:
        print("ONVIF mapping missing: PTZ needs a separate STA TCP forward to this camera's port 2020. Disabling firewall rules does not create it.")
    if found.events_origin:
        print(f"ONVIF PullPoint: {found.events_origin}")
        print("Event TCP port reachable." if probe(port_reachable, found.events_origin)
              else "Event TCP port unreachable; motion needs its own mapping and server-only firewall exception.")
    else:
        print("No TCP1024 event mapping found. Tapo motion PullPoint may need this separate mapping; do not open camera Internet access.")
    if status in {"unreachable", "unexpected_response"}:
        parser.error("Camera RTSP connectivity is not established; no configuration changed")
    return found.rtsp_url, found.onvif_url


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--router-url", help="ESP32 address (defaults to ESP32_ROUTER_URL in .env/environment)")
    parser.add_argument("--camera-ipv4", help="Select a camera behind the ESP32 (defaults to CAMERA_IPV4)")
    parser.add_argument("--discover-only", action="store_true", help="Read mappings and check reachability; no camera credentials or file writes")
    parser.add_argument("--scan-network", metavar="CIDR", help="Read-only ESP32 candidate scan on an explicit private /24 or smaller; never copies credentials or changes settings")
    parser.add_argument("--manual", action="store_true", help="Offline manual endpoint entry instead of discovery")
    parser.add_argument("--reset-credentials", action="store_true", help="Replace an existing private Camera Account")
    parser.add_argument("--rtsp-url", help="Explicit credential-free endpoint; bypasses discovery")
    parser.add_argument("--onvif-url", help="Override ONVIF endpoint; an empty string disables PTZ")
    args = parser.parse_args()
    if args.scan_network:
        if args.manual or args.rtsp_url or args.onvif_url is not None or args.reset_credentials or args.router_url or args.camera_ipv4:
            parser.error("--scan-network is a read-only candidate scan; do not combine it with endpoint or credential overrides")
        try:
            candidates = scan_routers(args.scan_network)
        except DiscoveryError as exc:
            parser.error(str(exc))
        for candidate in candidates:
            print(f"ESP32 candidate: {candidate['router_url']} ({candidate['access']})")
        if not candidates:
            print("No ESP32 HTTP candidates found. Check router power/Wi-Fi/uplink DHCP leases; camera power alone cannot restore the NAT router.")
        print("Candidates are unverified. Confirm the router station MAC/DHCP reservation before authorizing a new destination in Settings.")
        print("No passwords, firewall changes, configuration writes or motor commands were sent.")
        return
    if args.discover_only and (args.manual or args.rtsp_url or args.onvif_url is not None):
        parser.error("--discover-only uses router mappings; do not combine it with manual endpoints")
    if os.getuid() == 0:
        parser.error("Run as your regular Linux user, not root")
    env = ROOT / ".env"
    configured = local_values(env.read_text()) if env.exists() else {}
    if args.discover_only:
        discovered_endpoints(args, configured, parser)
        print("Discovery complete. No firewall changes, camera credentials, playback requests or motor commands were sent.")
        return
    if (ROOT / ".local/data/console.connections.json").exists():
        parser.error("Connections are managed by the Settings page. Change the local Camera Account there; CLI setup would be ignored.")
    if not env.exists():
        parser.error("Run make setup first")
    for key, actual in [("APP_UID", os.getuid()), ("APP_GID", os.getgid())]:
        if os.environ.get(key, configured.get(key, "")).strip().strip("\"'") != str(actual):
            parser.error(f"{key} must match your regular user before camera configuration")
    if args.manual or args.rtsp_url:
        rtsp_url = args.rtsp_url or input("RTSP endpoint without credentials: ").strip()
        onvif_url = args.onvif_url
        if onvif_url is None:
            onvif_url = input("ONVIF endpoint (blank disables PTZ): ").strip()
    else:
        rtsp_url, onvif_url = discovered_endpoints(args, configured, parser)
        if args.onvif_url is not None:
            onvif_url = args.onvif_url
    previous = previous_account(configured)
    if may_reuse_account(previous, rtsp_url, onvif_url) and not args.reset_credentials:
        print("Reusing the saved private Camera Account. Use --reset-credentials to replace it.")
        username, password = previous.username, previous.password
    else:
        if previous is not None and not args.reset_credentials:
            print("Camera destination changed; authorize this destination explicitly. Saved credentials were not copied.")
        print("One-time authorization: use the LOCAL Camera Account from the Tapo app, not the cloud or console password. Discovery cannot retrieve its password.")
        username = input("Local Camera Account username: ").strip()
        password = getpass("Local Camera Account password: ")
        if password != getpass("Confirm Camera Account password: "):
            parser.error("Camera passwords do not match")
    try:
        account = CameraAccount(rtsp_url, username, password, onvif_url,
                                transcode_audio=previous.transcode_audio if previous is not None else True)
    except (ValueError, TypeError):
        parser.error("Invalid camera endpoints or credentials; do not include credentials in endpoint URLs")
    secret_dir = ROOT / ".local" / "secrets"
    secret_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    secret_dir.chmod(0o700)
    # Immutable generation directories keep account and gateway credentials paired,
    # even if setup is interrupted, concurrent, or Compose runs while it is saving.
    revision = secrets.token_hex(12)
    generations = secret_dir / "cameras"
    generations.mkdir(mode=0o700, exist_ok=True)
    generation = generations / revision
    generation.mkdir(mode=0o700)
    write_private(generation / "camera_account.json", account.private_json())
    write_private(generation / "go2rtc.yaml", gateway_config(account))
    write_private(env, set_values(env.read_text(), {
        "CAMERA_MODE": "live", "CAMERA_CONFIG_REVISION": revision,
    }))
    print("Private camera configuration saved. Credentials and actual playback are not yet verified; no motor commands or firewall changes were sent.")
    print("Run make up to recreate the API and media gateway with this configuration.")
    if not onvif_url:
        print("PTZ remains unavailable until an ONVIF endpoint and its firewall/mapping are configured.")


if __name__ == "__main__":
    main()
