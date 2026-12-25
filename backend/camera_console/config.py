"""Fail-closed boot defaults; write-only device preferences live in connections.py."""

from dataclasses import dataclass, field
import ipaddress
import os
from pathlib import Path
from urllib.parse import urlsplit

from .router_network import mdns_hostname, private_ipv4


@dataclass(frozen=True)
class Settings:
    origin: str
    username: str
    password_hash: str
    database: Path
    session_seconds: int = 12 * 60 * 60
    allow_insecure_http: bool = False
    router_url: str = ""
    camera_ipv4: str = ""
    # Explicit trusted-name routing supplied by the deployment-host watcher.
    # The saved router URL remains the durable firewall identity.
    router_hostname: str = ""
    router_resolved_ipv4: str = ""
    router_password_file: Path | None = None
    camera_mode: str = "demo"
    camera_account_file: Path | None = None
    media_gateway_url: str = "http://media:1984"
    disable_auth: bool = False
    recording_directory: Path | None = None
    recording_max_seconds: int = 300
    recording_storage_max_bytes: int = 2 * 1024**3
    recording_min_free_bytes: int = 256 * 1024**2
    recording_retention_days: int = 7
    ffmpeg_binary: str = "ffmpeg"
    ptz_velocity: float = 1.0
    onvif_events_origin: str = ""
    onvif_events_enabled: bool = False
    motion_recording_enabled: bool = False
    # Optional motion alerts. Wrong values only leave Slack off; see notifications.py.
    slack_bot_token: str = field(default="", repr=False)
    slack_channel_id: str = ""
    # Set only where a supervisor (Compose restart policy) starts the API again.
    self_restart: bool = False

    def __post_init__(self) -> None:
        if type(self.ptz_velocity) not in (int, float) or not 0.1 <= self.ptz_velocity <= 1:
            raise ValueError("PTZ_VELOCITY must be between 0.1 and 1.0")
        if type(self.onvif_events_enabled) is not bool:
            raise ValueError("Invalid ONVIF events flag")
        if type(self.motion_recording_enabled) is not bool:
            raise ValueError("Invalid motion recording flag")
        for name, low, high in (
            ("recording_max_seconds", 1, 86400),
            ("recording_storage_max_bytes", 1024 * 1024, 1024**5),
            ("recording_min_free_bytes", 0, 1024**5),
            ("recording_retention_days", 1, 3650),
        ):
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"Invalid {name}")
        if self.recording_directory is not None:
            if not isinstance(self.recording_directory, Path) or not self.recording_directory.is_absolute() or ".." in self.recording_directory.parts:
                raise ValueError("RECORDING_DIRECTORY must be an absolute path")
        if not isinstance(self.ffmpeg_binary, str) or not self.ffmpeg_binary or any(c in self.ffmpeg_binary for c in "\r\n\x00"):
            raise ValueError("Invalid FFMPEG_BINARY")
        if type(self.disable_auth) is not bool:
            raise ValueError("Invalid console authentication flag")
        parsed = urlsplit(self.origin)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("APP_ORIGIN must be an origin without a trailing slash")
        if (
            parsed.scheme == "http"
            and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
            and not self.allow_insecure_http
        ):
            raise ValueError("Non-loopback access requires HTTPS or explicit APP_ALLOW_INSECURE_HTTP=1")
        if bool(self.router_url) != bool(self.camera_ipv4):
            raise ValueError("Set both ESP32_ROUTER_URL and CAMERA_IPV4 to enable firewall controls")
        if self.router_url:
            router = urlsplit(self.router_url)
            if (router.scheme not in {"http", "https"} or not router.hostname
                    or router.username is not None or router.password is not None
                    or router.path not in {"", "/"} or router.query or router.fragment):
                raise ValueError("ESP32_ROUTER_URL must be an HTTP(S) origin without credentials")
            router.port  # Validate malformed/out-of-range ports before any requests.
            ipaddress.IPv4Address(self.camera_ipv4)
        if self.camera_mode not in {"demo", "live"}:
            raise ValueError("CAMERA_MODE must be demo or live")
        if bool(self.router_hostname) != bool(self.router_resolved_ipv4):
            raise ValueError("Set both ROUTER_MDNS_HOSTNAME and ROUTER_MDNS_IPV4 through the host watcher")
        if self.router_hostname:
            object.__setattr__(self, "router_hostname", mdns_hostname(self.router_hostname))
            object.__setattr__(self, "router_resolved_ipv4", private_ipv4(self.router_resolved_ipv4))
        if self.camera_mode == "live" and self.camera_account_file is None:
            raise ValueError("Live mode requires CAMERA_ACCOUNT_FILE; run the local camera setup")
        gateway = urlsplit(self.media_gateway_url)
        if (gateway.scheme not in {"http", "https"} or not gateway.hostname
                or gateway.username is not None or gateway.password is not None
                or gateway.path or gateway.query or gateway.fragment):
            raise ValueError("MEDIA_GATEWAY_URL must be an HTTP(S) origin without credentials or a path")
        gateway.port
        if not isinstance(self.onvif_events_origin, str):
            raise ValueError("Invalid ONVIF_EVENTS_ORIGIN")
        if self.onvif_events_origin:
            events = urlsplit(self.onvif_events_origin)
            if (events.scheme not in {"http", "https"} or not events.hostname
                    or events.username is not None or events.password is not None
                    or events.path or events.query or events.fragment):
                raise ValueError("ONVIF_EVENTS_ORIGIN must be an HTTP(S) origin without credentials or a path")
            if events.port is not None and not 1 <= events.port <= 65535:
                raise ValueError("Invalid ONVIF_EVENTS_ORIGIN port")
        if not self.username or len(self.username) > 128:
            raise ValueError("Invalid console username")
        # Reject malformed secrets at boot, without including their contents in errors.
        try:
            algorithm, salt, digest = self.password_hash.split("$")
            if algorithm != "scrypt" or len(bytes.fromhex(salt)) != 16 or len(bytes.fromhex(digest)) != 64:
                raise ValueError
        except ValueError:
            raise ValueError("Invalid console password hash file") from None
        if not 60 <= self.session_seconds <= 86400:
            raise ValueError("Session lifetime must be between 60 and 86400 seconds")

    @property
    def secure_cookie(self) -> bool:
        return self.origin.startswith("https://")

    @classmethod
    def from_env(cls) -> "Settings":
        if os.getenv("CAMERA_MODE", "demo") not in {"demo", "live"}:
            raise ValueError("CAMERA_MODE must be demo or live")
        return cls(
            origin=os.getenv("APP_ORIGIN", "http://localhost:8080"),
            username=os.getenv("APP_USERNAME", "admin"),
            password_hash=Path(os.environ["APP_PASSWORD_HASH_FILE"]).read_text().strip(),
            database=Path(os.getenv("APP_DATABASE", "/data/console.sqlite3")),
            # Only the literal value 1 opts into unencrypted LAN access.
            allow_insecure_http=os.getenv("APP_ALLOW_INSECURE_HTTP", "0") == "1",
            # Skips console password entry only; session/CSRF/origin checks remain.
            disable_auth=os.getenv("APP_DISABLE_AUTH", "0") == "1",
            router_url=os.getenv("ESP32_ROUTER_URL", ""),
            camera_ipv4=os.getenv("CAMERA_IPV4", ""),
            router_hostname=os.getenv("ROUTER_MDNS_HOSTNAME", ""),
            router_resolved_ipv4=os.getenv("ROUTER_MDNS_IPV4", ""),
            router_password_file=Path(value) if (value := os.getenv("ESP32_ROUTER_PASSWORD_FILE")) else None,
            camera_mode=os.getenv("CAMERA_MODE", "demo"),
            camera_account_file=Path(value) if (value := os.getenv("CAMERA_ACCOUNT_FILE")) else None,
            media_gateway_url=os.getenv("MEDIA_GATEWAY_URL", "http://media:1984"),
            recording_directory=Path(value) if (value := os.getenv("RECORDING_DIRECTORY")) else None,
            recording_max_seconds=int(os.getenv("RECORDING_MAX_SECONDS", "300")),
            recording_storage_max_bytes=int(os.getenv("RECORDING_STORAGE_MAX_BYTES", str(2 * 1024**3))),
            recording_min_free_bytes=int(os.getenv("RECORDING_MIN_FREE_BYTES", str(256 * 1024**2))),
            recording_retention_days=int(os.getenv("RECORDING_RETENTION_DAYS", "7")),
            ffmpeg_binary=os.getenv("FFMPEG_BINARY", "ffmpeg"),
            ptz_velocity=float(os.getenv("PTZ_VELOCITY", "1.0")),
            onvif_events_origin=os.getenv("ONVIF_EVENTS_ORIGIN", ""),
            onvif_events_enabled=os.getenv("ONVIF_EVENTS_ENABLED", "0") == "1",
            motion_recording_enabled=os.getenv("MOTION_RECORDING_ENABLED", "0") == "1",
            slack_bot_token=os.getenv("SLACK_BOT_TOKEN", "").strip(),
            slack_channel_id=os.getenv("SLACK_CHANNEL_ID", "").strip(),
            self_restart=os.getenv("APP_SELF_RESTART", "0") == "1",
        )
