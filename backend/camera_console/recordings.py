"""Opt-in single-camera manual recorder. No capture occurs at construction/startup.

Only this module builds the fixed private gateway URL. Workers never receive a
CameraAccount, request source, shell arguments, or credential-bearing URL.
Storage is private (0700), directory-fd relative, and locked to one API process.
"""

import fcntl
from dataclasses import replace
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
from contextlib import contextmanager
import subprocess
import threading
import time
import uuid
from urllib.parse import urlsplit, urlunsplit

from starlette.responses import FileResponse

ID = re.compile(r"[0-9a-f]{32}\Z")
ACTIVE = ("starting", "recording", "finalizing")
# Motion reports this close together are one motion. Keep equal to the Motion log
# (GAP_SECONDS in frontend/src/EventHistory.tsx).
MOTION_GAP_SECONDS = 10
ERROR = "Recording could not be completed. Check the gateway and storage."
INTERRUPTED = "Recording was interrupted; it is not available as a complete clip."


class RecordingError(Exception):
    def __init__(self, status=503, message="Server recording is unavailable."):
        self.status = status
        self.message = message


class WorkerError(Exception):
    pass


class RecordingFileResponse(FileResponse):
    """Close the held inode even for invalid Range headers or disconnects."""
    def __init__(self, fd, **kwargs):
        self.fd = fd
        super().__init__(f"/proc/self/fd/{fd}", **kwargs)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            os.close(self.fd)



def probe_binary(binary):
    return str(Path(binary).with_name("ffprobe")) if os.path.dirname(binary) else "ffprobe"


class FFmpegWorker:
    """Synchronous worker, run exclusively in a supervisor thread.

    go2rtc v1.10.0 internal/mp4/handlerMP4 + pkg/mp4/ParseQuery accept these
    fixed codec selectors. AAC can be provided by the existing gateway pipeline.
    Fragmented MP4 remains inspectable after a crash; no raw diagnostics escape.
    """

    def __init__(self, settings, *, source="camera"):
        if re.fullmatch(r"camera(?:_[a-f0-9]{32})?", source) is None:
            raise ValueError("Invalid internal stream name")
        self.settings = settings
        gateway = urlsplit(settings.media_gateway_url)
        self.source = urlunsplit((gateway.scheme, gateway.netloc, "/api/stream.mp4",
                                 "src=" + source + "&video=h264&audio=aac", ""))

    def available(self):
        return bool(shutil.which(self.settings.ffmpeg_binary) and
                    shutil.which(probe_binary(self.settings.ffmpeg_binary)))

    def command(self, fd, max_bytes):
        return [self.settings.ffmpeg_binary, "-hide_banner", "-loglevel", "error",
                "-protocol_whitelist", "http,https,tcp,tls,crypto", "-rw_timeout", "10000000",
                "-i", self.source, "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
                "-t", str(self.settings.recording_max_seconds), "-fs", str(max_bytes),
                "-movflags", "+empty_moov+frag_keyframe+default_base_moof",
                "-f", "mp4", f"pipe:{fd}"]

    def record(self, fd, stop, started, check, max_bytes):
        if stop.is_set():
            raise WorkerError
        process = subprocess.Popen(self.command(fd, max_bytes), stdin=subprocess.PIPE,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   pass_fds=(fd,), close_fds=True,
                                   env={k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy") and k != "SLACK_BOT_TOKEN"})
        begin = changed = time.monotonic()
        size = 0
        announced = False
        requested = False
        try:
            while process.poll() is None:
                now = time.monotonic()
                new_size = os.fstat(fd).st_size
                if new_size > size:
                    size, changed = new_size, now
                    if not announced:
                        started()
                        announced = True
                check()
                if stop.is_set() or now - begin >= self.settings.recording_max_seconds:
                    requested = True
                    try:
                        process.stdin.write(b"q\n")
                        process.stdin.flush()
                    except (OSError, BrokenPipeError):
                        pass
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        raise WorkerError from None
                    break
                if now - changed > 15:
                    raise WorkerError
                time.sleep(0.2)
            if process.returncode != 0:
                raise WorkerError
            # A buffered stream can reach FFmpeg's media-time limit faster than
            # wall time. Finalization checks actual duration to distinguish that
            # from an early EOF; neither a zero exit code nor a header is proof.
            return requested
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            process.stdin.close()

    def verify(self, fd):
        # Packet counts reject empty init segments; codec and duration checks reject
        # audio-only, incompatible, corrupt and unbounded assets. Local files only.
        result = subprocess.run(
            [probe_binary(self.settings.ffmpeg_binary), "-v", "error", "-protocol_whitelist", "file,pipe",
             "-count_packets", "-show_entries", "format=duration:stream=codec_type,codec_name,nb_read_packets",
             "-of", "json", f"/proc/self/fd/{fd}"], pass_fds=(fd,),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15, check=True)
        data = json.loads(result.stdout)
        streams = data["streams"]
        videos = [s for s in streams if s["codec_type"] == "video"]
        if len(videos) != 1 or videos[0]["codec_name"] != "h264" or int(videos[0].get("nb_read_packets", 0)) < 1:
            raise WorkerError
        if any(s["codec_type"] == "audio" and s["codec_name"] != "aac" for s in streams):
            raise WorkerError
        duration = float(data["format"]["duration"])
        if not math.isfinite(duration) or not 0 < duration <= self.settings.recording_max_seconds + 2:
            raise WorkerError
        return duration


def private_directory(path):
    """Never traverse directory symlinks, including configured ancestors."""
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            try:
                os.mkdir(part, mode=0o700, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise OSError("Recording directory must be private and owned by the API user")
        return fd
    except BaseException:
        os.close(fd)
        raise


class Recordings:
    def __init__(self, settings, worker=None, *, source="camera"):
        self.settings = settings
        self.enabled = settings.recording_directory is not None
        self.worker = worker or FFmpegWorker(settings, source=source)
        self.network_ready = lambda: True
        self.on_motion_clip = None  # Called with (id, monotonic start) when a motion clip is ready.
        self.lock = threading.RLock()
        self.directory_fd = None
        self.lock_fd = None
        self.initialized = False
        self.unavailable = False
        self.closing = False
        self.active_id = None
        self.motion_clip = False  # The active clip ends when motion does.
        self.last_motion = float("-inf")
        self.motion_stopped = False  # Stop was pressed during a motion.
        self.motion_retry_at = float("-inf")
        self.stop_event = threading.Event()
        self.shutdown_event = threading.Event()
        self.thread = None
        self.janitor = None

    @property
    def configured(self):
        return self.settings.recording_directory is not None

    @contextmanager
    def db(self):
        db = sqlite3.connect(f"/proc/self/fd/{self.directory_fd}/recordings.sqlite3", timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def initialize(self):
        if not self.configured or self.initialized or self.closing:
            return
        try:
            self.directory_fd = private_directory(self.settings.recording_directory)
            self.lock_fd = os.open(".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600, dir_fd=self.directory_fd)
            fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # SQLite sidecars must not be pre-existing symlinks either.
            for name in ("recordings.sqlite3", "recordings.sqlite3-journal", "recordings.sqlite3-wal", "recordings.sqlite3-shm"):
                try:
                    if not stat.S_ISREG(os.stat(name, dir_fd=self.directory_fd, follow_symlinks=False).st_mode):
                        raise OSError("Unsafe recording database")
                except FileNotFoundError:
                    pass
            with self.db() as db:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version not in (0, 1):
                    raise OSError("Unsupported recording database")
                db.execute("""CREATE TABLE IF NOT EXISTS recordings (
                    id TEXT PRIMARY KEY, state TEXT NOT NULL, reason TEXT NOT NULL DEFAULT 'manual',
                    started_at REAL NOT NULL, ended_at REAL, duration_seconds REAL,
                    size_bytes INTEGER NOT NULL DEFAULT 0, error TEXT)""")
                db.execute("PRAGMA user_version=1")
                db.execute("CREATE INDEX IF NOT EXISTS recordings_started ON recordings(started_at)")
            self.initialized = True
            self.reconcile()
            self.maintain()
            self.janitor = threading.Thread(target=self._maintenance, name="recording-retention", daemon=True)
            self.janitor.start()
        except Exception:
            self.unavailable = True
            self.initialized = False
            self._close_fds()

    def _close_fds(self):
        self.initialized = False
        for name in ("lock_fd", "directory_fd"):
            fd = getattr(self, name)
            if fd is not None:
                os.close(fd)
                setattr(self, name, None)

    def _open(self, id, suffix=".mp4"):
        if not ID.fullmatch(id):
            raise RecordingError(404, "Recording not found.")
        fd = os.open(id + suffix, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.directory_fd)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise OSError("Not a regular recording")
        return fd

    def _size(self, id, suffix):
        try:
            fd = self._open(id, suffix)
            try:
                return os.fstat(fd).st_size
            finally:
                os.close(fd)
        except (OSError, RecordingError):
            return 0

    def _unlink(self, id, suffix):
        if not ID.fullmatch(id):
            raise RecordingError(404, "Recording not found.")
        try:
            os.unlink(id + suffix, dir_fd=self.directory_fd)  # unlink never follows symlinks
        except FileNotFoundError:
            pass

    def _update(self, id, **fields):
        with self.db() as db:
            db.execute("UPDATE recordings SET " + ",".join(f"{key}=?" for key in fields) + " WHERE id=?",
                       (*fields.values(), id))

    def _rows(self):
        if not self.initialized:
            return []
        try:
            with self.db() as db:
                return [dict(row) for row in db.execute("SELECT * FROM recordings ORDER BY started_at DESC, id DESC")]
        except (sqlite3.Error, OSError):
            self.unavailable = True
            self.stop_event.set()
            return []

    def reconcile(self):
        # Never resume a reader, nor promote an interrupted file to ready. Partials
        # remain honest interrupted records and are subject to normal retention.
        with self.lock:
            rows = self._rows()
            for row in rows:
                id = row["id"]
                if not ID.fullmatch(id):
                    raise OSError("Invalid recording metadata")
                if row["state"] in ACTIVE:
                    self._update(id, state="interrupted", ended_at=time.time(), error=INTERRUPTED,
                                 size_bytes=self._size(id, ".part") + self._size(id, ".mp4"))
                elif row["state"] == "ready" and self._size(id, ".mp4") == 0:
                    self._update(id, state="interrupted", error=INTERRUPTED, size_bytes=0)
            known = {row["id"] for row in rows}
            # Only recorder-shaped orphan files; never touch unrelated storage.
            for name in os.listdir(self.directory_fd):
                if re.fullmatch(r"[0-9a-f]{32}\.(part|mp4)", name) and name[:32] not in known:
                    os.unlink(name, dir_fd=self.directory_fd)

    def _usage(self):
        # Include temporary output and orphan recorder assets in the budget.
        total = 0
        for name in os.listdir(self.directory_fd):
            if re.fullmatch(r"[0-9a-f]{32}\.(part|mp4)", name):
                info = os.stat(name, dir_fd=self.directory_fd, follow_symlinks=False)
                if stat.S_ISREG(info.st_mode):
                    total += info.st_size
        return total

    def _free(self):
        vfs = os.fstatvfs(self.directory_fd)
        return vfs.f_bavail * vfs.f_frsize

    def maintain(self, reserve=0):
        if not self.initialized:
            return
        with self.lock:
            now = time.time()
            for row in reversed(self._rows()):
                if row["id"] == self.active_id or row["state"] in ACTIVE:
                    continue
                if (now - row["started_at"] > self.settings.recording_retention_days * 86400 or
                        self._usage() + reserve >= self.settings.recording_storage_max_bytes or
                        self._free() < self.settings.recording_min_free_bytes + reserve):
                    self._delete(row["id"])

    def _maintenance(self):
        while not self.shutdown_event.wait(30):
            try:
                self.maintain()
            except Exception:
                self.unavailable = True
                self.stop_event.set()

    def storage(self):
        try:
            used = self._usage() if self.initialized else 0
            free = self._free() if self.initialized else None
        except OSError:
            self.unavailable = True
            self.stop_event.set()
            used, free = 0, None
        return {"configured": self.configured, "used_bytes": used,
                "max_bytes": self.settings.recording_storage_max_bytes,
                "free_bytes": free,
                "min_free_bytes": self.settings.recording_min_free_bytes,
                "retention_days": self.settings.recording_retention_days}

    def status(self):
        with self.lock:
            active = next((r for r in self._rows() if r["id"] == self.active_id), None)
            available = (self.configured and self.initialized and not self.unavailable and not self.closing
                         and self.enabled and self.settings.camera_mode == "live" and self.worker.available() and self.network_ready())
            storage = self.storage()
            available = available and not self.unavailable
            if available and not active:
                available = (storage["used_bytes"] < storage["max_bytes"] and
                             storage["free_bytes"] > storage["min_free_bytes"])
            state = (active["state"] if active else
                     "disabled" if not self.enabled or not self.configured or self.settings.camera_mode == "demo" else
                     "idle" if available else "unavailable")
            message = (f"{active['reason'].capitalize()} server recording is active." if active else
                       "Ready for manual recording." if available else
                       "Server recording is turned off in Settings." if not self.enabled else
                       "Server recording is disabled in demo mode or not configured." if state == "disabled" else
                       "Server recording is unavailable. Check tools and private storage.")
            return {"configured": self.configured, "available": available, "state": state,
                    "active": active, "message": message,
                    "max_duration_seconds": self.settings.recording_max_seconds, "storage": storage}

    def configure(self, preferences):
        """Apply under lock; an active clip keeps its original encoding policy."""
        with self.lock:
            self.enabled = preferences.recording_enabled
            values = preferences.model_dump(exclude={"recording_enabled", "ptz_velocity", "slack_notifications_enabled",
                                                     "slack_pictures_enabled", "slack_videos_enabled"})
            self.settings = replace(self.settings, **values)
            if isinstance(self.worker, FFmpegWorker):
                self.worker.settings = self.settings
            if not self.enabled:
                self.change("stop")


    def list(self, start=None, end=None, limit=100, reason=None):
        with self.lock:
            rows = self._rows()
            if self.unavailable or (self.configured and not self.initialized):
                # Failed storage is not an empty history. Keep the API/UI honest
                # instead of hiding why motion clips cannot be inspected.
                raise RecordingError(503, "Recording history is unavailable. Check private storage.")
            return {"items": [r for r in rows if (reason is None or r["reason"] == reason)
                              and (start is None or start <= r["started_at"] < end)][:limit],
                    "source": "server"}

    def motion(self):
        """Called for every motion report: starts a clip or extends the motion clip."""
        with self.lock:
            if not self.enabled or not self.settings.motion_recording_enabled or not self.settings.onvif_events_enabled or self.settings.camera_mode != "live":
                return "disabled"
            now = time.monotonic()
            quiet = now - self.last_motion > MOTION_GAP_SECONDS
            self.last_motion = now
            if quiet:
                self.motion_stopped = False
            if self.active_id or self.motion_stopped or now < self.motion_retry_at:
                return "busy"
            try:
                self.change("start", _reason="motion")
                return "started"
            except Exception:
                # Subscriber must survive recorder/tool/storage failures. Clip
                # failures remain visible in normal recorder status and history.
                return "unavailable"

    def change(self, action, *, _reason="manual"):
        if action not in ("start", "stop"):
            raise RecordingError(422, "Invalid recording action.")
        with self.lock:
            if action == "stop":
                if self.active_id:
                    self.motion_stopped = self.motion_stopped or self.motion_clip
                    self.stop_event.set()
                    self._update(self.active_id, state="finalizing")
                return self.status()
            if self.active_id:
                state = self.status()
                if state["state"] == "finalizing":
                    raise RecordingError(409, "Recording is still finalizing.")
                self.motion_clip = False  # Start was pressed: keep recording until Stop.
                return state
            if not self.enabled or self.closing or not self.initialized or self.unavailable or self.settings.camera_mode != "live" or not self.worker.available() or not self.network_ready():
                raise RecordingError()
            # Reclaim completed history before deciding whether a new clip fits.
            self.maintain(reserve=1024 * 1024)
            if not self.status()["available"] or self._free() < self.settings.recording_min_free_bytes + 1024 * 1024:
                raise RecordingError(409, "Insufficient recording storage.")
            id = uuid.uuid4().hex
            with self.db() as db:
                db.execute("INSERT INTO recordings(id,state,reason,started_at) VALUES (?, 'starting', ?, ?)", (id, _reason, time.time()))
            self.active_id = id
            self.motion_clip = _reason == "motion"
            self.stop_event = threading.Event()
            self.thread = threading.Thread(target=self._run, args=(id,), name=f"{_reason}-recording", daemon=True)
            self.thread.start()
            return self.status()

    def _check(self):
        with self.lock:
            self.maintain()
            if not self.network_ready():
                raise WorkerError
            if (self.unavailable or self._usage() >= self.settings.recording_storage_max_bytes or
                    self._free() <= self.settings.recording_min_free_bytes):
                raise WorkerError
            if self.motion_clip and time.monotonic() - self.last_motion > MOTION_GAP_SECONDS:
                self.stop_event.set()

    def _run(self, id):
        fd = None
        motion_clip = False
        started_at = time.monotonic()  # The wall clock can be stepped.
        try:
            fd = os.open(id + ".part", os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600,
                         dir_fd=self.directory_fd)

            def started():
                with self.lock:
                    if self.motion_clip:
                        self.last_motion = time.monotonic()  # Slow starts still save footage.
                    if not self.stop_event.is_set():
                        self._update(id, state="recording")

            requested = self.worker.record(fd, self.stop_event, started, self._check,
                               self.settings.recording_storage_max_bytes - self._usage())
            with self.lock:
                self._update(id, state="finalizing")
            self._check()
            os.fsync(fd)
            duration = self.worker.verify(fd)
            # Capture's termination reason is immutable: a later Stop or server
            # shutdown during verification cannot turn premature EOF into success.
            if not requested and duration < self.settings.recording_max_seconds - 0.5:
                raise WorkerError
            size = os.fstat(fd).st_size
            if size <= 0:
                raise WorkerError
            with self.lock:
                # Rename and fsync precede committing ready. A crash in between is
                # reconciled as interrupted, never silently accepted as complete.
                os.rename(id + ".part", id + ".mp4", src_dir_fd=self.directory_fd, dst_dir_fd=self.directory_fd)
                os.fsync(self.directory_fd)
                self._update(id, state="ready", ended_at=time.time(), duration_seconds=duration,
                             size_bytes=size, error=None)
                motion_clip = self.motion_clip  # False if Start was pressed: then it is a manual one.
                self.active_id = None
        except Exception:
            with self.lock:
                if self.motion_clip:
                    # Reports arrive every second; do not add a failed clip for each.
                    self.motion_retry_at = time.monotonic() + MOTION_GAP_SECONDS
                try:
                    self._update(id, state="failed", ended_at=time.time(), error=ERROR,
                                 size_bytes=self._size(id, ".part") + self._size(id, ".mp4"))
                except (sqlite3.Error, OSError):
                    # Disk/DB failure must stop capture, not leak a worker traceback
                    # or report ready. Startup reconciliation handles stale metadata.
                    self.unavailable = True
                    self.stop_event.set()
                self.active_id = None
        finally:
            if fd is not None:
                os.close(fd)
            with self.lock:
                if self.active_id == id:
                    self.active_id = None
        if motion_clip and self.on_motion_clip:
            self.on_motion_clip(id, started_at)

    def open_clip(self, id):
        """A ready clip as a private read-only descriptor; the caller closes it."""
        with self.lock:
            if self._find(id)["state"] != "ready":
                raise RecordingError(409, "Recording is not ready.")
            return self._open(id)

    def media(self, id, download=False):
        with self.lock:
            row = self._find(id)
            if row["state"] != "ready":
                raise RecordingError(409, "Recording is not ready.")
            try:
                fd = self._open(id)
            except OSError:
                raise RecordingError(404, "Recording not found.") from None
            # Hold the authorized inode through FileResponse's async Range reads;
            # deletion/rename cannot replace it with a symlink after validation.
            return RecordingFileResponse(fd, media_type="video/mp4",
                                         stat_result=os.fstat(fd), filename=id + ".mp4",
                                         content_disposition_type="attachment" if download else "inline")

    def _find(self, id):
        if not ID.fullmatch(id):
            raise RecordingError(404, "Recording not found.")
        row = next((r for r in self._rows() if r["id"] == id), None)
        if not row:
            raise RecordingError(404, "Recording not found.")
        return row

    def _delete(self, id):
        self._unlink(id, ".part")
        self._unlink(id, ".mp4")
        with self.db() as db:
            db.execute("DELETE FROM recordings WHERE id=?", (id,))

    def delete(self, id):
        with self.lock:
            row = self._find(id)
            if id == self.active_id or row["state"] in ACTIVE:
                raise RecordingError(409, "An active recording cannot be deleted.")
            self._delete(id)

    def shutdown(self):
        with self.lock:
            self.closing = True
            self.stop_event.set()
            self.shutdown_event.set()
        # FFmpeg worker has bounded I/O, stop, kill and probe waits. Do not close
        # storage underneath a worker, nor leave an owned subprocess unreaped.
        if self.thread:
            self.thread.join()
        if self.janitor:
            self.janitor.join()
        self._close_fds()
