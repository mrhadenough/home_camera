"""Private camera credentials and generated gateway configuration; never API output."""

from dataclasses import asdict, dataclass
import json
import os
import tempfile
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit


@dataclass(frozen=True, repr=False)
class CameraAccount:
    rtsp_url: str
    username: str
    password: str
    onvif_url: str = ""
    transcode_audio: bool = True

    def __post_init__(self):
        if any(ord(c) < 32 or ord(c) == 127 for c in self.rtsp_url + self.onvif_url):
            raise ValueError("Invalid camera endpoint")
        parsed = urlsplit(self.rtsp_url)
        if (parsed.scheme != "rtsp" or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.path not in {"/stream1", "/stream2"} or parsed.query or parsed.fragment):
            raise ValueError("Use a credential-free RTSP endpoint ending in /stream1 or /stream2")
        parsed.port
        if (not self.username or not self.password or len(self.username) > 128 or len(self.password) > 1024
                or any(c in self.username + self.password for c in "\r\n\x00")):
            raise ValueError("Invalid local Camera Account credentials")
        if type(self.transcode_audio) is not bool:
            raise ValueError("Invalid audio conversion setting")
        if self.onvif_url:
            parsed = urlsplit(self.onvif_url)
            if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                    or parsed.username is not None or parsed.password is not None
                    or not parsed.path.startswith("/onvif/") or ".." in parsed.path
                    or parsed.query or parsed.fragment):
                raise ValueError("Use a credential-free ONVIF endpoint under /onvif/")
            parsed.port

    @classmethod
    def load(cls, path: Path):
        try:
            if path.stat().st_size > 8192:
                raise ValueError
            data = json.loads(path.read_text())
            return cls(**data)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise ValueError("Camera configuration is missing or invalid; run make camera-setup") from None

    def private_json(self):
        return json.dumps(asdict(self), ensure_ascii=True, indent=2) + "\n"

    def source(self):
        parsed = urlsplit(self.rtsp_url)
        authority = f"{quote(self.username, safe='')}:{quote(self.password, safe='')}@{parsed.netloc}"
        # go2rtc RTSP defaults to TCP/interleaved. Backchannel is explicitly off.
        return urlunsplit((parsed.scheme, authority, parsed.path, "", "backchannel=0"))


def gateway_config(account: CameraAccount | None = None, *, stream_name="camera"):
    sources = [] if account is None else [account.source()]
    if account is not None and account.transcode_audio:
        # Read from the shared internal restream, never put camera credentials in FFmpeg argv.
        sources.append(f"ffmpeg:{stream_name}#audio=aac")
    return json.dumps({
        "api": {"listen": ":1984"},
        "rtsp": {"listen": ":8554"},
        "webrtc": {"listen": ""},
        "streams": {stream_name: sources} if sources or stream_name != "camera" else {},
        # Upstream errors can contain credential-bearing RTSP URLs; do not emit them.
        "log": {"level": "disabled"},
    }, ensure_ascii=True, indent=2) + "\n"


def write_private(path: Path, text: str):
    """Atomically replace a private file; callers must finish before container recreation."""
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(descriptor, "w") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
