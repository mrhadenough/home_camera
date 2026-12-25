"""Optional one-way Slack alerts for motion. Slack is never allowed to delay capture.

The bot token goes only to slack.com API calls: never to the upload address, logs,
API responses or FFmpeg. Snapshots come from the private gateway, which already
holds the camera credentials, and are kept in memory only.
"""

import json
import logging
import os
import queue
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlencode, urlsplit, urlunsplit

from .recordings import MOTION_GAP_SECONDS

logger = logging.getLogger(__name__)
TOKEN = re.compile(r"xoxb-[A-Za-z0-9-]{10,250}")
CHANNEL = re.compile(r"[CG][A-Z0-9]{6,30}")
RETRY_SECONDS = (2, 5)
SNAPSHOT_SECONDS = 15
MAX_IMAGE_BYTES = 5 * 1024**2
# Slack error codes worth explaining. Anything else is reported as "rejected".
KNOWN_ERRORS = {
    "not_in_channel": "not_in_channel", "no_permission": "not_in_channel",
    "invalid_channel": "channel_not_found", "channel_not_found": "channel_not_found", "is_archived": "channel_not_found",
    "missing_scope": "missing_scope", "invalid_auth": "invalid_auth", "not_authed": "invalid_auth",
    "token_revoked": "invalid_auth", "token_expired": "invalid_auth", "account_inactive": "invalid_auth",
}


class SlackError(Exception):
    def __init__(self, code, retry=False):
        super().__init__(code)
        self.code = code
        self.retry = retry


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class SlackClient:
    def __init__(self, token, channel):
        self.token = token
        self.channel = channel
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)

    def _open(self, request):
        try:
            with self.opener.open(request, timeout=10) as response:
                return response.read(256 * 1024)
        except urllib.error.HTTPError as error:
            temporary = error.code == 429 or error.code >= 500
            raise SlackError("unreachable" if temporary else "rejected", retry=temporary) from None
        except OSError:  # Includes URLError and timeouts.
            raise SlackError("unreachable", retry=True) from None

    def _call(self, method, data, content_type):
        body = self._open(urllib.request.Request(f"https://slack.com/api/{method}", data=data, method="POST", headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": content_type}))
        try:
            reply = json.loads(body)
        except ValueError:
            reply = None
        if not isinstance(reply, dict):
            raise SlackError("rejected")
        if reply.get("ok") is not True:
            raise SlackError(KNOWN_ERRORS.get(str(reply.get("error")), "rejected"))
        return reply

    def _json(self, method, value):
        return self._call(method, json.dumps(value).encode(), "application/json; charset=utf-8")

    def send_text(self, text):
        self._json("chat.postMessage", {"channel": self.channel, "text": text})

    def send_image(self, text, image):
        ticket = self._call("files.getUploadURLExternal", urlencode({"filename": "motion.jpg", "length": len(image)}).encode(),
                            "application/x-www-form-urlencoded")
        url = ticket.get("upload_url")
        target = urlsplit(url) if isinstance(url, str) else None
        if target is None or target.scheme != "https" or not (target.hostname or "").endswith(".slack.com"):
            raise SlackError("rejected")
        self._open(urllib.request.Request(url, data=image, method="POST", headers={"Content-Type": "application/octet-stream"}))
        self._json("files.completeUploadExternal", {"files": [{"id": ticket.get("file_id"), "title": "Motion snapshot"}],
                                                    "channel_id": self.channel, "initial_comment": text})


def gateway_snapshot(settings, source):
    """One JPEG frame from the private gateway."""
    gateway = urlsplit(settings.media_gateway_url)
    url = urlunsplit((gateway.scheme, gateway.netloc, "/api/stream.mp4", f"src={source}&video=h264", ""))
    result = subprocess.run(
        [settings.ffmpeg_binary, "-hide_banner", "-loglevel", "error",
         "-protocol_whitelist", "http,https,tcp,tls,crypto", "-rw_timeout", "10000000", "-i", url,
         "-map", "0:v:0", "-frames:v", "1", "-vf", "scale='min(1280,iw)':-2", "-q:v", "4", "-f", "mjpeg", "pipe:1"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=SNAPSHOT_SECONDS,
        check=True, env={"PATH": os.environ.get("PATH", os.defpath)})
    if not result.stdout.startswith(b"\xff\xd8") or len(result.stdout) > MAX_IMAGE_BYTES:
        raise ValueError("No usable snapshot")
    return result.stdout


class SlackNotifier:
    def __init__(self, settings, *, source="camera", client=None, snapshot=None, clock=time.monotonic):
        token, channel = settings.slack_bot_token, settings.slack_channel_id
        self.configured = bool(TOKEN.fullmatch(token) and CHANNEL.fullmatch(channel))
        if (token or channel) and not self.configured:
            logger.warning("Slack is off: set SLACK_BOT_TOKEN (xoxb-...) and SLACK_CHANNEL_ID (C...).")
        self.client = client or SlackClient(token, channel)
        self.snapshot = snapshot or (lambda: gateway_snapshot(settings, source))
        self.clock = clock
        self.last_motion = float("-inf")
        self.last_error = None
        self.queue = queue.Queue(maxsize=3)
        self.stopping = threading.Event()
        self.lock = threading.Lock()
        self.test_lock = threading.Lock()  # TEMPORARY: Slack test button.
        self.thread = None

    def status(self):
        return {"last_error": self.last_error}

    def motion(self):
        """Called for every motion report, on the event thread: only queues work."""
        if not self.configured or self.stopping.is_set():
            return
        with self.lock:
            now = self.clock()
            quiet = now - self.last_motion > MOTION_GAP_SECONDS
            self.last_motion = now
            if not quiet:
                return
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, daemon=True, name="slack-notifier")
                self.thread.start()
        try:
            self.queue.put_nowait(int(time.time()))
        except queue.Full:
            logger.warning("A Slack motion message was skipped: earlier ones are still being sent.")

    def test(self):
        """TEMPORARY: send one message now, the way motion does. Returns the problem or None."""
        try:
            return self._deliver(int(time.time()), "Test message")
        except SlackError as error:
            return error.code
        except Exception:
            return "rejected"

    def _run(self):
        while not self.stopping.is_set():
            try:
                at = self.queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self.last_error = self._deliver(at)
            except SlackError as error:
                self.last_error = error.code
            except Exception:
                self.last_error = "rejected"
            if self.last_error:
                logger.warning("Slack motion message problem: %s", self.last_error)

    def _deliver(self, at, title="Motion detected"):
        # Slack shows this in each reader's own time zone.
        fallback = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(at))
        text = f"{title} <!date^{at}^{{date_short_pretty}} at {{time_secs}}|{fallback}>"
        try:
            image = self.snapshot()
        except Exception:
            self._send(lambda: self.client.send_text(text))
            return "no_snapshot"
        try:
            self._send(lambda: self.client.send_image(text, image))
        except SlackError as error:
            if error.retry:
                raise  # Slack is down, so text would fail too.
            self._send(lambda: self.client.send_text(text))
            return error.code
        return None

    def _send(self, send):
        for delay in (*RETRY_SECONDS, None):
            try:
                return send()
            except SlackError as error:
                if not error.retry or delay is None or self.stopping.wait(delay):
                    raise

    def stop(self):
        self.stopping.set()
        if self.thread is not None:
            self.thread.join(timeout=2)
