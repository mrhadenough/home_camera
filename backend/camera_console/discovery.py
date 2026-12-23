"""Read-only camera discovery through an explicitly selected ESP32 NAT router.

Multicast discovery does not cross this NAT boundary. Use its actual mappings,
not guessed ports or the camera's otherwise unreachable AP-side address.
"""

from concurrent.futures import ThreadPoolExecutor
import http.client
from dataclasses import dataclass
import ipaddress
import re
import socket
import threading
import time
from urllib.parse import urlsplit

from .router_firewall import FirewallError, Page, Router, normalize_router
from .router_network import private_ipv4


class DiscoveryError(ValueError):
    """Safe local diagnostic; never includes router responses or credentials."""


@dataclass(frozen=True)
class DiscoveredCamera:
    camera_ipv4: str
    rtsp_url: str
    onvif_url: str = ""
    events_origin: str = ""
    # Port mappings are static: they exist while the camera is unplugged. Only
    # the router's client list shows presence. None means it cannot be determined.
    connected: bool | None = None


def camera_connected(page: Page, camera_ipv4: str) -> bool | None:
    """Read the firmware's Connected Clients table, never its DHCP reservations."""
    for table in page.tables:
        if not table or table[0][:3] != ["MAC Address", "IP Address", "Device Name"]:
            continue
        rows = table[1:]
        if rows == [["No clients connected"]]:
            return False
        addresses = [row[1] for row in rows if len(row) >= 3]
        if camera_ipv4 in addresses:
            return True
        # Firmware lists at most 8 clients, and shows "-" before DHCP completes.
        return None if not addresses or len(addresses) >= 8 or "-" in addresses else False
    return None


def camera_from_mappings(page: Page, router_url: str, camera_ipv4: str = "") -> DiscoveredCamera:
    """Resolve STA/TCP forwards, matching ONVIF only to the same camera as RTSP."""
    try:
        origin = urlsplit(normalize_router(router_url))
        origin.port  # Validate even though the administration port is not a camera port.
        if camera_ipv4:
            camera_ipv4 = str(ipaddress.IPv4Address(camera_ipv4))
    except (ValueError, FirewallError):
        raise DiscoveryError("Invalid router address or camera IPv4 selector") from None
    if page.login:
        raise DiscoveryError("Router login required; save its password privately in .local/secrets/router_password")
    aliases: dict[str, set[str]] = {}
    for table in page.tables:
        for row in table[1:]:
            if len(row) < 3 or not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", row[0]):
                continue
            try:
                address = str(ipaddress.IPv4Address(row[1]))
            except ValueError:
                continue
            if row[2]:
                aliases.setdefault(row[2], set()).add(address)

    forwards: dict[tuple[str, int], set[int]] = {}
    found_table = False
    for table in page.tables:
        if not table or table[0][:5] != ["Interface", "Protocol", "Ext. Port", "Internal IP", "Int. Port"]:
            continue
        found_table = True
        for row in table[1:]:
            if len(row) < 5 or row[:2] != ["STA", "TCP"]:
                continue
            try:
                external, internal = int(row[2]), int(row[4])
                if not (1 <= external <= 65535 and 1 <= internal <= 65535):
                    raise ValueError
                target = row[3]
                if target in aliases:
                    if len(aliases[target]) != 1:
                        raise DiscoveryError("Ambiguous device name in router mappings; use unique device names")
                    target = next(iter(aliases[target]))
                target = str(ipaddress.IPv4Address(target))
            except DiscoveryError:
                raise
            except ValueError:
                raise DiscoveryError("Unsupported or malformed router port mapping") from None
            forwards.setdefault((target, internal), set()).add(external)
    if not found_table:
        raise DiscoveryError("Unsupported router mappings page; use --manual for explicit endpoints")
    candidates = [(target, ports) for (target, port), ports in forwards.items()
                  if port == 554 and (not camera_ipv4 or camera_ipv4 == target)]
    if not candidates:
        raise DiscoveryError("No camera RTSP TCP mapping found on the ESP32; add a STA forward to camera port 554")
    if len(candidates) != 1 or len(candidates[0][1]) != 1:
        raise DiscoveryError("Multiple RTSP mappings found; select --camera-ipv4 or use --rtsp-url explicitly")
    target, ports = candidates[0]
    host = origin.hostname
    authority = f"[{host}]" if ":" in host else host
    onvif_ports = forwards.get((target, 2020), set())
    if len(onvif_ports) > 1:
        raise DiscoveryError("Multiple ONVIF mappings found; use explicit endpoints")
    onvif = f"http://{authority}:{next(iter(onvif_ports))}/onvif/device_service" if onvif_ports else ""
    event_ports = forwards.get((target, 1024), set())
    if len(event_ports) > 1:
        raise DiscoveryError("Multiple event mappings found; use explicit endpoints")
    events = f"http://{authority}:{next(iter(event_ports))}" if event_ports else ""
    return DiscoveredCamera(target, f"rtsp://{authority}:{next(iter(ports))}/stream1", onvif, events,
                            camera_connected(page, target))


def discover_camera(router_url: str, camera_ipv4: str = "", router_password: str | None = None,
                    *, network_ready=None):
    try:
        router = Router(router_url, password=router_password, timeout=3)
        if network_ready is not None:
            router.network_ready = network_ready
        page = router.page("/mappings")
    except (FirewallError, ValueError):
        raise DiscoveryError("Cannot read ESP32 mappings; check its address, connectivity and private router password") from None
    return camera_from_mappings(page, router_url, camera_ipv4)


def probe_rtsp(rtsp_url: str, timeout: float = 3) -> str:
    """Unauthenticated DESCRIBE only: never PLAY, move, or transmit credentials."""
    parsed = urlsplit(rtsp_url)
    if (parsed.scheme != "rtsp" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.path not in {"/stream1", "/stream2"}
            or parsed.query or parsed.fragment or any(ord(c) < 33 or ord(c) == 127 for c in rtsp_url)):
        raise DiscoveryError("Invalid credential-free RTSP endpoint")
    try:
        deadline = time.monotonic() + timeout
        with socket.create_connection((parsed.hostname, parsed.port or 554), timeout=timeout) as stream:
            stream.sendall(f"DESCRIBE {rtsp_url} RTSP/1.0\r\nCSeq: 1\r\nAccept: application/sdp\r\n\r\n".encode("ascii"))
            data = b""
            while b"\r\n\r\n" not in data and len(data) < 16384:
                if time.monotonic() >= deadline:
                    return "unreachable"
                stream.settimeout(max(0.001, deadline - time.monotonic()))
                chunk = stream.recv(min(4096, 16384 - len(data)))
                if not chunk:
                    break
                data += chunk
            if b"\r\n\r\n" not in data:
                return "unexpected_response"
            status = data.split(b"\r\n", 1)[0]
            if re.fullmatch(rb"RTSP/1\.0 401(?: .*)?", status):
                return "authentication_required"
            if re.fullmatch(rb"RTSP/1\.0 200(?: .*)?", status):
                return "description_available"
            return "unexpected_response"
    except (OSError, UnicodeError, ValueError):
        return "unreachable"


def port_reachable(url: str, timeout: float = 3) -> bool:
    parsed = urlsplit(url)
    try:
        with socket.create_connection((parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def _router_candidate(address: str, timeout: float):
    """Unauthenticated fingerprint; only the exact relative auth redirect is allowed."""
    deadline = time.monotonic() + timeout
    connection = http.client.HTTPConnection(address, 80, timeout=timeout)
    timer = None
    try:
        connection.connect()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        stream = connection.sock
        def expire():
            # close() alone does not interrupt a socket.makefile() held by
            # HTTPResponse. Shutdown enforces the deadline even on byte drips.
            try:
                stream.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        timer = threading.Timer(remaining, expire)
        timer.daemon = True
        timer.start()
        connection.request("GET", "/mappings", headers={"Connection": "close"})
        response = connection.getresponse()
        # Protected ESP32 firmware redirects /mappings to its local login page.
        # Follow ONLY this exact relative auth route, never an arbitrary redirect.
        if response.status == 303 and response.getheader("Location") == "/?auth_required=1":
            response.read(1024)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            connection.timeout = remaining
            if connection.sock is None:
                connection.connect()
            stream = connection.sock  # Redirect may have closed/replaced the socket.
            if time.monotonic() >= deadline:
                return None
            connection.request("GET", "/", headers={"Connection": "close"})
            response = connection.getresponse()
        if response.status != 200:
            return None
        data = response.read(262145)
        if len(data) > 262144 or time.monotonic() >= deadline:
            return None
        text = data.decode("utf-8", errors="replace")
        page = Page.parse(text)
        has_mappings = any(table and table[0][:5] == ["Interface", "Protocol", "Ext. Port", "Internal IP", "Int. Port"] for table in page.tables)
        # A login form alone is not enough to identify this firmware.
        branded_login = page.login and re.search(r"<title[^>]*>[^<]*ESP32[^<]*NAT", text, re.IGNORECASE)
        if has_mappings or branded_login:
            return {"router_url": f"http://{address}", "access": "login_required" if page.login else "mappings_available"}
    except (OSError, ValueError, http.client.HTTPException):
        pass
    finally:
        if timer is not None:
            timer.cancel()
            timer.join()
        connection.close()
    return None


def scan_networks(*addresses) -> list[str]:
    """The /24s around already-known private addresses; names and public IPs are ignored."""
    found = []
    for address in addresses:
        try:
            network = str(ipaddress.IPv4Network(f"{private_ipv4(address)}/24", strict=False))
        except ValueError:
            continue
        if network not in found:
            found.append(network)
    return found


def scan_routers(network: str, timeout: float = 0.6, *, workers: int = 16):
    """Explicit, bounded RFC1918 LAN scan. Candidates are NOT trusted devices.

    This cannot traverse the ESP32's NAT to find the camera itself. No stored
    credentials, firewall writes, movement, or automatic reconfiguration occurs.
    """
    try:
        subnet = ipaddress.IPv4Network(network, strict=True)
        private = (ipaddress.IPv4Network("10.0.0.0/8"), ipaddress.IPv4Network("172.16.0.0/12"),
                   ipaddress.IPv4Network("192.168.0.0/16"))
        if subnet.prefixlen < 24 or not any(subnet.subnet_of(block) for block in private):
            raise ValueError
        if not 0.1 <= timeout <= 3:
            raise ValueError
    except (ValueError, TypeError):
        raise DiscoveryError("Scan requires an explicit RFC1918 IPv4 subnet of /24 or smaller and a 0.1–3s timeout") from None
    with ThreadPoolExecutor(max_workers=workers) as pool:
        found = pool.map(lambda host: _router_candidate(str(host), timeout), subnet.hosts())
        return [candidate for candidate in found if candidate is not None]
