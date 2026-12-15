"""Fail-closed configuration; credentials are read from files, never API input."""

from dataclasses import dataclass
import os
from pathlib import Path
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Settings:
    origin: str
    username: str
    password_hash: str
    database: Path
    session_seconds: int = 12 * 60 * 60

    def __post_init__(self) -> None:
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
        if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Non-loopback access requires HTTPS")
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
        if os.getenv("CAMERA_MODE", "demo") != "demo":
            raise ValueError("Only CAMERA_MODE=demo is implemented; no hardware adapter is available")
        return cls(
            origin=os.getenv("APP_ORIGIN", "http://localhost:8080"),
            username=os.getenv("APP_USERNAME", "admin"),
            password_hash=Path(os.environ["APP_PASSWORD_HASH_FILE"]).read_text().strip(),
            database=Path(os.getenv("APP_DATABASE", "/data/console.sqlite3")),
        )
