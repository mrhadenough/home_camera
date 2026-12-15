"""One operator, opaque revocable sessions; only token hashes are persisted."""

from collections import deque
from contextlib import contextmanager
import hashlib
import hmac
import secrets
import sqlite3
import threading
import time
from pathlib import Path


COOKIE = "console_session"


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1, dklen=64)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    _, salt, expected = stored.split("$")
    actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1, dklen=64)
    return hmac.compare_digest(actual, bytes.fromhex(expected))


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class LoginLimiter:
    """Global single-operator limit, not spoofable through forwarded IP headers.

    This is deliberately per process; deploy exactly one API worker. Restart clears it.
    """

    def __init__(self) -> None:
        self.attempts: deque[float] = deque()
        self.lock = threading.Lock()

    def allow(self) -> bool:
        with self.lock:
            now = time.monotonic()
            while self.attempts and self.attempts[0] <= now - 60:
                self.attempts.popleft()
            if len(self.attempts) >= 10:
                return False
            self.attempts.append(now)
            return True


class Sessions:
    def __init__(self, path: Path, lifetime: int) -> None:
        self.path = path
        self.lifetime = lifetime

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self, credential_version: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in {0, 1}:
                raise RuntimeError("Unsupported database version")
            db.execute("""CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY, csrf TEXT NOT NULL, expires REAL NOT NULL
            )""")
            db.execute("PRAGMA user_version=1")
            db.execute("DELETE FROM sessions WHERE expires <= ?", (time.time(),))
            db.execute("CREATE TABLE IF NOT EXISTS auth_config (version TEXT NOT NULL)")
            previous = db.execute("SELECT version FROM auth_config").fetchone()
            if not previous or previous[0] != credential_version:
                db.execute("DELETE FROM sessions")
                db.execute("DELETE FROM auth_config")
                db.execute("INSERT INTO auth_config VALUES (?)", (credential_version,))
        self.path.chmod(0o600)

    def create(self, previous: str | None = None) -> tuple[str, str]:
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with self.connect() as db:
            db.execute("DELETE FROM sessions WHERE expires <= ?", (time.time(),))
            if previous:
                db.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash(previous),))
            # Bound persistent session growth even for an authenticated operator.
            db.execute("""DELETE FROM sessions WHERE token_hash IN (
                SELECT token_hash FROM sessions ORDER BY expires DESC LIMIT -1 OFFSET 19
            )""")
            db.execute("INSERT INTO sessions VALUES (?, ?, ?)",
                       (token_hash(token), csrf, time.time() + self.lifetime))
        return token, csrf

    def csrf(self, token: str | None) -> str | None:
        if not token or len(token) > 128:
            return None
        with self.connect() as db:
            row = db.execute("SELECT csrf FROM sessions WHERE token_hash=? AND expires>?",
                             (token_hash(token), time.time())).fetchone()
        return row["csrf"] if row else None

    def revoke(self, token: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(token),))
