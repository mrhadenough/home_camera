"""Optional one-way Slack alerts for motion. Slack is never allowed to delay capture.

The bot token goes only to slack.com API calls: never to the upload address, logs,
API responses or FFmpeg. Text, pictures and videos are separate choices, checked
again just before each upload. Snapshots come from the private gateway, which already
holds the camera credentials. Slack copies are kept in memory only.
"""

from collections import deque
from dataclasses import dataclass, field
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
MAX_VIDEO_BYTES = 50 * 1024**2
VIDEO_SECONDS = 60  # To prepare a clip, and for each network wait of its upload.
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

    def _open(self, request, timeout=10):
        try:
            with self.opener.open(request, timeout=timeout) as response:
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

    def send_text(self, text, thread=None):
        """Returns the message ID, which pictures and replies refer to."""
        reply = self._json("chat.postMessage", {"channel": self.channel, "text": text,
                                                **({"thread_ts": thread} if thread else {})})
        if not isinstance(reply.get("ts"), str):
            raise SlackError("rejected")
        return reply["ts"]

    def _upload(self, name, data, length, timeout=10):
        ticket = self._call("files.getUploadURLExternal", urlencode({"filename": name, "length": length}).encode(),
                            "application/x-www-form-urlencoded")
        url = ticket.get("upload_url")
        target = urlsplit(url) if isinstance(url, str) else None
        if target is None or target.scheme != "https" or not (target.hostname or "").endswith(".slack.com"):
            raise SlackError("rejected")
        self._open(urllib.request.Request(url, data=data, method="POST", headers={
            "Content-Type": "application/octet-stream", "Content-Length": str(length)}), timeout)
        return ticket.get("file_id")

    def _reply_with_file(self, thread, file, title):
        self._json("files.completeUploadExternal", {"files": [{"id": file, "title": title}],
                                                    "channel_id": self.channel, "thread_ts": thread})

    def add_image(self, message, text, image):
        """Put the picture in the message itself, or in its thread if Slack refuses that."""
        file = self._upload("motion.jpg", image, len(image))
        # Sharing a file directly does not return a message ID for the thread, so
        # the text goes first and the file, private until now, is added to it.
        self._json("files.completeUploadExternal", {"files": [{"id": file, "title": "Motion snapshot"}]})
        try:
            self._json("chat.update", {"channel": self.channel, "ts": message, "text": text, "file_ids": [file]})
        except SlackError as error:
            try:
                self._json("files.delete", {"file": file})  # Leave no unused picture behind.
            except SlackError:
                pass
            if error.retry:
                raise
            self._reply_with_file(message, self._upload("motion.jpg", image, len(image)), "Motion snapshot")

    def add_video(self, message, video):
        length = os.fstat(video.fileno()).st_size
        video.seek(0)
        self._reply_with_file(message, self._upload("motion.mp4", video, length, VIDEO_SECONDS), "Motion video")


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


def silent_copy(settings, clip):
    """The clip without sound, as an in-memory file. The recording is not changed."""
    video = os.fdopen(os.memfd_create("slack-video", os.MFD_CLOEXEC), "w+b")
    try:
        subprocess.run(
            [settings.ffmpeg_binary, "-hide_banner", "-loglevel", "error", "-y", "-protocol_whitelist", "file",
             "-i", f"/proc/self/fd/{clip}", "-map", "0:v:0", "-an", "-c", "copy", "-movflags", "+faststart",
             "-f", "mp4", f"/proc/self/fd/{video.fileno()}"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=VIDEO_SECONDS,
            check=True, pass_fds=(clip, video.fileno()), env={"PATH": os.environ.get("PATH", os.defpath)})
        if not os.fstat(video.fileno()).st_size:
            raise ValueError("No usable video")
        return video
    except BaseException:
        video.close()
        raise


@dataclass(eq=False)
class Alert:
    at: int  # Wall clock, for the text.
    seen: float = 0.0  # Monotonic, to match clips.
    message: str | None = None  # Slack message ID; stays None if it was not sent.
    done: threading.Event = field(default_factory=threading.Event)


class SlackNotifier:
    def __init__(self, settings, *, source="camera", client=None, snapshot=None, clock=time.monotonic,
                 open_clip=None, prepare=None):
        token, channel = settings.slack_bot_token, settings.slack_channel_id
        self.configured = bool(TOKEN.fullmatch(token) and CHANNEL.fullmatch(channel))
        if (token or channel) and not self.configured:
            logger.warning("Slack is off: set SLACK_BOT_TOKEN (xoxb-...) and SLACK_CHANNEL_ID (C...).")
        self.client = client or SlackClient(token, channel)
        self.snapshot = snapshot or (lambda: gateway_snapshot(settings, source))
        self.open_clip = open_clip
        self.prepare = prepare or (lambda clip: silent_copy(settings, clip))
        self.clock = clock
        self.enabled = self.pictures = self.videos = False  # Set from the saved preferences.
        self.last_motion = float("-inf")
        self.last_error = None
        self.video_error = None
        self.queue = queue.Queue(maxsize=3)
        # Videos have their own thread: a slow upload must not delay the next alert.
        self.clips = queue.Queue(maxsize=3)
        self.alerts = deque(maxlen=20)  # To find the message a clip belongs to.
        self.stopping = threading.Event()
        self.lock = threading.Lock()
        self.test_lock = threading.Lock()  # TEMPORARY: Slack test button.
        self.thread = None
        self.video_thread = None

    def configure(self, preferences):
        """Turning something off also applies to messages that are still waiting."""
        with self.lock:
            self.enabled = preferences.slack_notifications_enabled
            self.pictures = self.enabled and preferences.slack_pictures_enabled
            self.videos = self.enabled and preferences.slack_videos_enabled
            if not self.enabled:
                self.alerts.clear()
                self.last_motion = float("-inf")
            if not self.videos:
                self.video_error = None

    def status(self):
        return {"last_error": self.last_error or self.video_error}

    def motion(self):
        """Called for every motion report, on the event thread: only queues work."""
        if not self.configured or self.stopping.is_set():
            return
        with self.lock:
            if not self.enabled:
                return
            now = self.clock()
            quiet = now - self.last_motion > MOTION_GAP_SECONDS
            self.last_motion = now
            if not quiet:
                return
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, daemon=True, name="slack-notifier")
                self.thread.start()
            alert = Alert(int(time.time()), now)
            self.alerts.append(alert)
        try:
            self.queue.put_nowait(alert)
        except queue.Full:
            alert.done.set()
            logger.warning("A Slack motion message was skipped: earlier ones are still being sent.")

    def clip(self, id, started_at):
        """Called on the recorder thread when a motion clip is ready: only queues work."""
        if not self.configured or self.stopping.is_set():
            return
        with self.lock:
            # A new motion may already have its own message, so go by the start time.
            alert = next((a for a in reversed(self.alerts) if a.seen <= started_at), None)
            if not self.videos or alert is None:
                return
            if self.video_thread is None:
                self.video_thread = threading.Thread(target=self._run_videos, daemon=True, name="slack-videos")
                self.video_thread.start()
        try:
            self.clips.put_nowait((alert, id))
        except queue.Full:
            logger.warning("A Slack motion video was skipped: earlier ones are still being sent.")

    def test(self):
        """TEMPORARY: send one message now, the way motion does. Returns the problem or None."""
        try:
            return self._deliver(Alert(int(time.time())), "Test message")
        except SlackError as error:
            return error.code
        except Exception:
            return "rejected"

    def _run(self):
        while not self.stopping.is_set():
            try:
                alert = self.queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                if not self.enabled:
                    continue
                self.last_error = self._deliver(alert)
            except SlackError as error:
                self.last_error = error.code
            except Exception:
                self.last_error = "rejected"
            finally:
                alert.done.set()
            if self.last_error:
                logger.warning("Slack motion message problem: %s", self.last_error)

    def _run_videos(self):
        while not self.stopping.is_set():
            try:
                alert, id = self.clips.get(timeout=0.5)
            except queue.Empty:
                continue
            while not alert.done.wait(0.5) and not self.stopping.is_set():
                pass
            if alert.message is None or not self.videos:
                continue
            try:
                self._deliver_video(alert.message, id)
                self.video_error = None
            except SlackError as error:
                self.video_error = error.code
            except Exception:
                self.video_error = "no_video"
            if self.video_error:
                logger.warning("Slack motion video problem: %s", self.video_error)

    def _deliver(self, alert, title="Motion detected"):
        # Slack shows this in each reader's own time zone.
        fallback = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(alert.at))
        text = f"{title} <!date^{alert.at}^{{date_short_pretty}} at {{time_secs}}|{fallback}>"
        alert.message = self._send(lambda: self.client.send_text(text))
        alert.done.set()
        if not self.pictures:
            return None
        try:
            image = self.snapshot()
        except Exception:
            return "no_snapshot"
        self._send(lambda: self.pictures and self.client.add_image(alert.message, text, image))
        return None

    def _deliver_video(self, message, id):
        clip = self.open_clip(id)
        try:
            if os.fstat(clip).st_size > MAX_VIDEO_BYTES:
                self._send(lambda: self.client.send_text("The video is too large for Slack. Watch it in History.", message))
                return
            video = self.prepare(clip)
        finally:
            os.close(clip)
        with video:
            self._send(lambda: self.videos and self.client.add_video(message, video))

    def _send(self, send):
        for delay in (*RETRY_SECONDS, None):
            try:
                return send()
            except SlackError as error:
                if not error.retry or delay is None or self.stopping.wait(delay):
                    raise

    def stop(self):
        self.stopping.set()
        for thread in (self.thread, self.video_thread):
            if thread is not None:
                thread.join(timeout=2)
