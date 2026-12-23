"""One configured camera: read-only discovery, gateway observations and bounded PTZ."""

import logging
import threading
import time

from .camera import CameraStatus, Capability, CapabilityState, DemoCamera
from .camera_config import CameraAccount
from .config import Settings
from .onvif import OnvifBusy


log = logging.getLogger(__name__)
CLOCK_TOLERANCE_SECONDS = 30
CLOCK_RETRY_SECONDS = 600


class CameraUnavailable(Exception):
    """Safe generic failure; never includes camera addresses or credentials."""


class LiveCamera:
    def __init__(self, settings: Settings, *, account: CameraAccount | None = None):
        self.account = account if account is not None else CameraAccount.load(settings.camera_account_file)
        self.onvif = None
        if self.account.onvif_url:
            from .onvif import OnvifClient
            self.onvif = OnvifClient(self.account.onvif_url, self.account.username, self.account.password,
                                     velocity=settings.ptz_velocity)
        self.lock = threading.Lock()
        self.probe_lock = threading.Lock()
        self.probe_deadline = 0.0
        self.identity = None
        self.probe_failed = False
        self.mime = ""
        self.viewers = 0
        self.clock = None
        self.clock_retry = 0.0

    def probe(self):
        if self.onvif is None:
            return
        with self.probe_lock:
            if time.monotonic() < self.probe_deadline:
                return
            try:
                self.identity = self.onvif.probe()
                self.probe_failed = False
                self.probe_deadline = time.monotonic() + 30
            except OnvifBusy:
                # A status refresh must not erase known PTZ support during a move.
                self.probe_deadline = time.monotonic() + 2
            except Exception:
                # Device/library errors must not leak XML, addresses or credentials.
                self.identity = None
                self.probe_failed = True
                self.probe_deadline = time.monotonic() + 2

    def fix_clock(self):
        """Give the camera this server's time. Without internet access it has no
        other source and starts from an old date after every power loss."""
        error = self.onvif.clock_error if self.onvif is not None and self.identity is not None else None
        if error is None:
            self.clock = None
            return
        if abs(error) <= CLOCK_TOLERANCE_SECONDS:
            self.clock = "ok"
            return
        if time.monotonic() < self.clock_retry:
            return  # Keep showing the last result; do not repeat a refused command.
        self.clock = "wrong"
        try:
            fixed = self.onvif.set_clock()
        except OnvifBusy:
            return  # The camera is moving. Try at the next check.
        except Exception:
            fixed = False
        self.clock = "ok" if fixed else "refused"
        if fixed:
            log.info("Camera clock was set from the server (it was off by %.0f seconds).", error)
        else:
            self.clock_retry = time.monotonic() + CLOCK_RETRY_SECONDS
            log.warning("Camera clock is wrong and could not be set; retrying in %s minutes.", CLOCK_RETRY_SECONDS // 60)

    def stream_open(self):
        with self.lock:
            self.viewers += 1

    def stream_close(self):
        with self.lock:
            self.viewers = max(0, self.viewers - 1)

    def seen_media(self, mime):
        with self.lock:
            self.mime = mime

    def device_field(self, name):
        value = getattr(self.identity, name, None)
        if (not isinstance(value, str) or len(value) > 128
                or self.account.password in value or any(ord(c) < 32 for c in value)):
            return None
        return value

    def status(self):
        self.probe()  # Read-only, cached; no motion or settings changes.
        with self.lock:
            mime, viewers = self.mime, self.viewers
        caps = {cap.id: cap for cap in DemoCamera().status().capabilities}

        def set_cap(id, state, reason):
            caps[id] = Capability(id=id, name=caps[id].name, state=state, reason=reason)

        video_seen = "avc1." in mime
        audio_seen = any(codec in mime for codec in ("mp4a.", "opus", "flac"))
        set_cap("live_video", CapabilityState.SUPPORTED if video_seen else CapabilityState.UNKNOWN,
                "H.264 media negotiated through the private gateway." if video_seen else
                "RTSP is configured. Start playback to verify video and codec compatibility.")
        set_cap("audio", CapabilityState.SUPPORTED if audio_seen else CapabilityState.UNKNOWN,
                "An audio track was negotiated; use Unmute in the player." if audio_seen else
                "Audio has not been negotiated; the camera microphone or codec may be unavailable.")
        set_cap("snapshot", CapabilityState.SUPPORTED if video_seen else CapabilityState.UNKNOWN,
                "Capture the current browser video frame once playback is running.")
        if self.onvif is None:
            set_cap("ptz", CapabilityState.UNKNOWN, "Configure an ONVIF endpoint and TCP 2020 mapping for pan/tilt.")
        elif self.probe_failed or self.identity is None:
            set_cap("ptz", CapabilityState.TEMPORARILY_UNAVAILABLE,
                    "ONVIF discovery failed. Check its mapping, Camera Account and camera clock.")
        else:
            set_cap("ptz", CapabilityState.SUPPORTED if self.identity.ptz_supported else CapabilityState.UNSUPPORTED,
                    self.identity.ptz_reason)
        set_cap("manual_recording", CapabilityState.UNSUPPORTED, "Configure console recording storage to enable manual capture.")
        set_cap("motion_events", CapabilityState.UNKNOWN, "Enable native ONVIF events in Settings; motion clips have a separate switch.")
        set_cap("auto_tracking", CapabilityState.UNKNOWN, "Tracking settings have not been probed; no toggle is implemented.")
        return CameraStatus(mode="live", connection="online" if viewers and video_seen else "configured",
                            hardware_verified=False, model=self.device_field("model"),
                            hardware_version=self.device_field("hardware_version"), firmware=self.device_field("firmware"), clock=self.clock,
                            capabilities=list(caps.values()),
                            message="Live camera configuration. Playback and ONVIF responses are reported separately; physical controls are not hardware-validated.")

    def command(self, action, duration_ms=250):
        if self.onvif is None:
            raise CameraUnavailable("ONVIF is not configured")
        try:
            if action == "stop":
                self.onvif.stop()
            else:
                # Do not queue a movement behind discovery: Stop must invalidate
                # pending work, not be followed by a newly-dispatched delayed step.
                if self.identity is None or not self.identity.ptz_supported:
                    raise CameraUnavailable("Bounded pan/tilt is not available")
                self.onvif.move(action, duration_ms)
        except Exception:
            self.probe_deadline = 0
            raise CameraUnavailable("Camera command could not be verified; send Stop and inspect the connection") from None
        return dict(status="accepted", action=action,
                    message="Camera accepted Stop." if action == "stop" else "Camera accepted a bounded move and Stop; position is not independently verified.")
