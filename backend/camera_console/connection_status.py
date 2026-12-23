"""Bounded, read-only diagnostics of active camera and saved router settings.

Only fixed local messages cross the HTTP boundary. Gateway wire data is used for
classification, never returned or logged. A playable transport observation is not
a claim that a browser decoded a frame or that a motor physically works.
"""

import asyncio
from copy import deepcopy
import json
import re
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict
from websockets.exceptions import InvalidStatus

from .connections import ConnectionValues
from .discovery import DiscoveryError, camera_from_mappings
from .media import CODECS, MIME, quiet_logger
from .onvif import OnvifAuthRejected, OnvifClient
from .router_firewall import FirewallError, Router
from .router_network import named_url


# Match protocol status/reason phrases, not numbers or words inside destinations
# (for example a refused TCP connection to port 401 is not an auth failure).
AUTH_FAILURE = re.compile(
    r"^\s*(?:401|403)(?=\s|$)|"
    r"\b(?:RTSP|HTTP)(?:/\d+(?:\.\d+)?)?\s+(?:401|403)\b|"
    r"\b(?:401\s+unauthori[sz]ed|403\s+forbidden)\b|"
    r"\b(?:status|code)\s*[:=]\s*(?:401|403)\b|"
    r"(?:^|:\s+)(?:unauthori[sz]ed|not[ _-]?authori[sz]ed|forbidden)(?=\s|$)", re.I,
)


FieldName = Literal["router_url", "camera_ipv4", "camera_mode", "rtsp_url", "onvif_url",
                    "camera_username", "transcode_audio", "onvif_events_origin",
                    "camera_password", "router_password"]


class ConnectionCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Literal["configuration", "discovery", "credentials", "video", "control"]
    status: Literal["ok", "error", "waiting", "unknown", "optional"]
    title: str
    detail: str
    fields: list[FieldName]


class DiscoveredEndpoints(BaseModel):
    model_config = ConfigDict(extra="forbid")
    camera_ipv4: str
    rtsp_url: str
    onvif_url: str
    onvif_events_origin: str


class ConnectionStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")
    checks: list[ConnectionCheck]
    discovered: DiscoveredEndpoints | None = None


def check(id, status, title, detail, *fields):
    return {"id": id, "status": status, "title": title, "detail": detail, "fields": list(fields)}


def mp4_boxes(packet):
    """Validate complete top-level fMP4 boxes; never interpret arbitrary wire text."""
    boxes = set()
    offset = 0
    for _ in range(256):
        if offset == len(packet):
            return boxes
        if len(packet) - offset < 8:
            return set()
        size = int.from_bytes(packet[offset:offset + 4], "big")
        kind = packet[offset + 4:offset + 8]
        header = 8
        if size == 1:
            if len(packet) - offset < 16:
                return set()
            size = int.from_bytes(packet[offset + 8:offset + 16], "big")
            header = 16
        if size <= header or size > len(packet) - offset:
            return set()
        boxes.add(kind)
        offset += size
    return set()


class ConnectionDiagnostics:
    cache_seconds = 5.0
    gateway_timeout = 1.25
    video_timeout = 3.75
    control_timeout = 1.75
    discovery_timeout = 3.0
    discovery_cache_seconds = 60.0
    absent_cache_seconds = 12.0

    def __init__(self, connections, media):
        self.connections = connections
        self.media = media
        self._cache = None
        self._expires = 0.0
        self._task = None
        self._task_key = None
        self._workers = {}
        self._discovery_cache = None

    def snapshot(self):
        # A settings save may be doing bounded router I/O under this lock. Do not
        # block the event loop or queue diagnostics behind a settings mutation.
        store = self.connections
        if not store.lock.acquire(blocking=False):
            return None
        try:
            active = store.active.model_copy(deep=True)
            saved = store.value.model_copy(deep=True)
            pending = saved.camera_key() != active.camera_key()
            # Router fields take effect immediately, not on camera recreation.
            changed = [key for key in ConnectionValues.model_fields
                       if key not in {"router_url", "camera_ipv4"}
                       and getattr(saved, key) != getattr(active, key)]
            if saved.camera_password != active.camera_password:
                changed.append("camera_password")
            revision = store.revision
        finally:
            store.lock.release()
        network = store.network.status()
        key = (revision, network["state"], network.get("observed_ipv4"))
        return key, active, pending, changed, network, saved

    @staticmethod
    def busy():
        return {"checks": [
            check("configuration", "waiting", "Active configuration", "Connection settings are changing. Retry shortly."),
            check("discovery", "unknown", "Router discovery", "Router mappings have not been checked."),
            check("credentials", "unknown", "Camera credentials", "Credentials have not been verified.",
                  "camera_username", "camera_password"),
            check("video", "waiting", "Live video", "Waiting for a current diagnostic snapshot.", "rtsp_url"),
            check("control", "unknown", "Camera control", "Control has not been checked; no movement was sent.", "onvif_url"),
        ]}

    async def close(self):
        tasks = [task for task in [self._task, *self._workers.values()] if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


    async def status(self):
        snapshot = self.snapshot()
        if snapshot is None:
            return self.busy()
        key = snapshot[0]
        if self._cache is not None and self._cache[0] == key and time.monotonic() < self._expires:
            return deepcopy(self._cache[1])
        # Single flight, even when a save invalidates the current probe. Never
        # multiply upstream connections in response to concurrent UI refreshes.
        if self._task is not None and not self._task.done() and self._task_key != key:
            return self.busy()
        if self._task is None or self._task.done():
            self._task_key = key
            self._task = asyncio.create_task(self.refresh(snapshot))
        result = await asyncio.shield(self._task)
        current = self.snapshot()
        if current is None or current[0] != key:
            return self.busy()
        return deepcopy(result)

    async def refresh(self, snapshot):
        result = await self.inspect(snapshot)
        self._cache = (snapshot[0], result)
        # Avoid repeatedly submitting a rejected account while the UI polls.
        # A settings revision or network change invalidates this cache immediately.
        cooldown = 60.0 if any(c['id'] == 'credentials' and c['status'] == 'error' for c in result['checks']) else self.cache_seconds
        self._expires = time.monotonic() + cooldown
        return result

    async def bounded_thread(self, name, function, timeout, fallback, *args):
        # Socket deadlines cannot interrupt system DNS resolution. Retain the
        # worker rather than spawning more threads if that resolution stalls.
        async def invoke():
            try:
                return await asyncio.to_thread(function, *args)
            except Exception:
                return fallback

        worker = self._workers.get(name)
        if worker is None or worker.done():
            worker = self._workers[name] = asyncio.create_task(invoke())
        try:
            return await asyncio.wait_for(asyncio.shield(worker), timeout)
        except TimeoutError:
            return fallback

    async def gateway_ready(self):
        return await self.bounded_thread("gateway", self.connections.gateway_ready, self.gateway_timeout, False)

    def control_probe(self, active):
        # Separate client: do not invalidate PTZ discovery, acquire a motor lock,
        # clear safety latches or follow any discovered service authorities.
        account = self.connections.network.account(active.account())
        client = OnvifClient(account.onvif_url, account.username, account.password)
        client.network_ready = self.connections.network.ready
        try:
            client.check_connection()
            return "ok"
        except OnvifAuthRejected:
            return "auth"
        except Exception:
            return "unknown"

    async def control(self, active):
        if not active.onvif_url:
            return "optional"
        return await self.bounded_thread("control", self.control_probe, self.control_timeout, "unknown", active)

    async def video(self):
        try:
            return await asyncio.wait_for(self.negotiate_video(), self.video_timeout)
        except InvalidStatus:
            # This is gateway HTTP authentication, NOT camera authentication.
            return "gateway"
        except TimeoutError:
            return "waiting"
        except (OSError, EOFError):
            return "unavailable"
        except Exception:
            return "unknown"

    async def negotiate_video(self):
        # The relay supplies only its fixed gateway and generation-bound source.
        # No credentials or browser-provided endpoints enter this negotiation.
        async with self.media.connector(self.media.upstream, proxy=None, open_timeout=2,
                                        close_timeout=0.25, max_size=4 * 1024 * 1024,
                                        max_queue=2, compression=None, logger=quiet_logger) as upstream:
            await upstream.send(json.dumps({"type": "mse", "value": ",".join(sorted(CODECS))}))
            mime = False
            boxes = set()
            for _ in range(8):
                if not self.connections.network.ready():
                    return "waiting"
                packet = await upstream.recv()
                if isinstance(packet, str):
                    if len(packet) > 4096:
                        return "unknown"
                    message = json.loads(packet)
                    if not isinstance(message, dict) or not isinstance(message.get("value"), str):
                        return "unknown"
                    value = message["value"]
                    if message.get("type") == "error":
                        if AUTH_FAILURE.search(value):
                            return "auth"
                        if re.search(r"\b(?:stream|source)\b[^:]*(?:not found|does not exist)", value, re.I):
                            return "gateway"
                        if re.search(r"\b(?:404|not found|refused|unreachable|no route|timeout|timed out)\b", value, re.I):
                            return "unavailable"
                        return "unknown"
                    if message.get("type") != "mse" or MIME.fullmatch(value) is None or "avc1." not in value:
                        return "unsupported"
                    mime = True
                elif isinstance(packet, bytes) and mime and 0 < len(packet) <= 4 * 1024 * 1024:
                    boxes.update(mp4_boxes(packet))
                    if {b"ftyp", b"moov", b"moof", b"mdat"} <= boxes:
                        return "live"
                else:
                    return "unknown"
            return "unknown"

    def mapping_probe(self, revision, saved):
        """Only the configured router gets credentials; no scans or mutations."""
        password = saved.router_password.get_secret_value() or None
        try:
            router = Router(saved.router_url, password=password, timeout=2,
                            connect_host=self.connections.network.hostname)
            router.network_ready = self.connections.network.ready
            page = router.page("/mappings")
            # Router.page normally raises the fixed FirewallError below. Fail
            # closed if a login page nevertheless reaches the mapping parser.
            if page.login:
                outcome = ("rejected" if password else "missing", None)
            else:
                # Policy identity is retained for firewall restoration only. Return
                # endpoints on the same effective transport used for this request,
                # never a dead DHCP address from the saved policy URL.
                origin = named_url(saved.router_url, self.connections.network.hostname) if self.connections.network.hostname else saved.router_url
                camera = camera_from_mappings(page, origin, saved.camera_ipv4)
                outcome = ("absent" if camera.connected is False else "ok", {"camera_ipv4": camera.camera_ipv4, "rtsp_url": camera.rtsp_url,
                                  "onvif_url": camera.onvif_url, "onvif_events_origin": camera.events_origin})
        except FirewallError as exc:
            # Only these exact, locally defined Router errors establish auth
            # failure. Never classify arbitrary wire text, or return it to HTTP.
            state = {
                "Router login required. Set ESP32_ROUTER_PASSWORD or use --ask-password.": "missing",
                "Router login failed or is rate-limited; check the password.": "rejected",
            }.get(str(exc), "unavailable")
            outcome = (state, None)
        except DiscoveryError as exc:
            ambiguous = str(exc) in {
                "Ambiguous device name in router mappings; use unique device names",
                "Multiple RTSP mappings found; select --camera-ipv4 or use --rtsp-url explicitly",
                "Multiple ONVIF mappings found; use explicit endpoints",
                "Multiple event mappings found; use explicit endpoints",
            }
            outcome = ("ambiguous" if ambiguous else "mapping", None)
        except Exception:
            outcome = ("unavailable", None)
        # Tag results so a retained DNS worker cannot publish an old revision's
        # endpoints or credential verdict after a save. Cache from completion.
        return revision, time.monotonic(), outcome

    async def discover(self, snapshot):
        key, _, _, _, network, saved = snapshot
        if not saved.router_url:
            return "optional", None
        if network["enabled"] and network["state"] != "ready":
            return "transport", None
        revision = key[0]
        def fresh(reply):
            # Notice a camera coming back promptly; do not log in to the router
            # that often while nothing is expected to change.
            if reply is None or reply[0] != revision:
                return False
            lifetime = self.absent_cache_seconds if reply[2][0] == "absent" else self.discovery_cache_seconds
            return time.monotonic() < reply[1] + lifetime

        if fresh(self._discovery_cache):
            return self._discovery_cache[2]
        # Consume late completions before starting another request. A timed-out
        # system DNS lookup keeps its one worker, even across settings revisions.
        worker = self._workers.get("discovery")
        reply = worker.result() if worker is not None and worker.done() and not worker.cancelled() else None
        if not fresh(reply):
            reply = await self.bounded_thread("discovery", self.mapping_probe, self.discovery_timeout,
                                              None, revision, saved)
        if reply is None or reply[0] != revision:
            return "unavailable", None
        self._discovery_cache = reply
        return reply[2]

    async def inspect(self, snapshot):
        # Mapping/auth I/O is independent of gateway + ONVIF + video work. Even
        # with stalled DNS this stays below 10s (camera <= 5.5s, router <= 3s).
        result, (state, endpoints) = await asyncio.gather(self.inspect_camera(snapshot), self.discover(snapshot))
        discovery = result["checks"][1]
        live = result["checks"][3]["status"] == "ok"
        if state == "transport":
            return result
        if state == "absent":
            # Any answer from the camera is newer evidence than the client list.
            if live or result["checks"][2]["status"] in {"ok", "error"}:
                state = "ok"
            else:
                discovery.update(status="error", title="Camera offline", fields=[], detail=(
                    "The router is working, but the camera is not connected to its Wi-Fi. "
                    "Check that the camera has power and wait a minute. If it stays offline, use the Tapo app "
                    "to connect it to the router's Wi-Fi network again."))
                result["checks"][3].update(status="waiting", fields=[],
                                           detail="Video starts automatically when the camera is back online.")
                result["checks"][4].update(fields=[], detail="Available when the camera is back online.")
                result["discovered"] = endpoints
                return result
        messages = {
            "optional": "No router is configured. Direct RTSP video does not require router discovery.",
            "ok": "Camera endpoints were detected from the configured router's mappings. Video and camera login are checked separately.",
            "missing": "Router login is required to discover the camera. Enter and save the router password; this is separate from the Camera Account.",
            "rejected": "The router rejected the saved password or is rate-limiting login. Check the router password and retry after one minute.",
            "unavailable": "The configured router's mappings could not be read. Check router power and transport; the router password has not been verified.",
            "ambiguous": "The router mappings are ambiguous. Check the camera IPv4 selector and use unique camera mappings or explicit endpoints.",
            "mapping": "No unique camera mapping could be read from the router. Check the camera IPv4 selector and RTSP TCP mapping or use explicit endpoints.",
        }
        fields = (["router_password"] if state in {"missing", "rejected"} else
                  ["camera_ipv4", "rtsp_url"] if state in {"mapping", "ambiguous"} else [])
        optional = state == "optional" or (live and state != "ok")
        detail = messages[state]
        if live and state != "ok" and state != "optional":
            detail = "Video is working; router mapping discovery is optional. " + detail
            if state == "missing":
                detail = "Video is working; router mapping discovery needs a router login only if you want to detect endpoints. No router password is required for current video."
        discovery.update(status="optional" if optional else "ok" if state == "ok" else "error",
                         detail=detail, fields=[] if optional else fields)
        if endpoints is not None:
            result["discovered"] = endpoints
        return result

    async def inspect_camera(self, snapshot):
        _, active, pending, changed, network, _ = snapshot
        configuration = check("configuration", "waiting" if pending else "ok", "Camera setup",
                              "Applying the saved camera settings. If this does not finish in a minute, run make camera-apply on the server."
                              if pending else "Camera settings are active. Unsaved edits are not tested.", *changed)
        state = network["state"]
        discovery = check("discovery", "optional" if not network["enabled"] else
                          "ok" if state == "ready" else "waiting" if state in {"starting", "changed"} else "error",
                          "Router discovery",
                          "Using saved camera addresses. Automatic router address updates are off; they are not required for video."
                          if not network["enabled"] else
                          "The router address is up to date. Camera connectivity is checked separately."
                          if state == "ready" else
                          "Updating the router address automatically. Video will retry when the update finishes."
                          if state in {"starting", "changed"} else
                          "The router could not be found automatically. Check that it is powered on and connected; the camera password has not been tested.")
        credentials = check("credentials", "unknown", "Camera account",
                            "The camera has not verified the account yet. A connection failure does not mean the password is wrong.",
                            "camera_username", "camera_password")
        video = check("video", "waiting", "Video", "Checking for video automatically…", "rtsp_url")
        control = check("control", "unknown", "Pan & tilt",
                        "Movement connection has not been checked. This does not block video.", "onvif_url")
        result = {"checks": [configuration, discovery, credentials, video, control]}
        if pending:
            # Never test the old account and attach its failures to newly saved
            # credentials. The only actionable issue is coordinated recreation.
            credentials["detail"] = "The new account will be tested after the saved settings are applied on the server."
            video["detail"] = "Waiting for the server to apply saved changes. The previous video address was not tested."
            control["detail"] = "Waiting for saved changes to be applied. No movement was sent."
            return result
        if active.camera_mode != "live":
            missing = ["camera_mode"]
            missing.extend(key for key in ("camera_username", "camera_password", "rtsp_url")
                           if not (active.camera_password.get_secret_value() if key == "camera_password" else getattr(active, key)))
            configuration.update(status="error", detail="Choose Live camera and enter the highlighted connection details below, then save.", fields=missing)
            for item in (credentials, video, control):
                item.update(status="optional", detail="Choose Live camera to connect a camera.", fields=["camera_mode"])
            return result
        if network["enabled"] and state != "ready":
            video["detail"] = "Waiting for current named router transport; no camera request was sent."
            return result
        # Run independent ONVIF and gateway readiness checks concurrently, then
        # spend at most 3.75 seconds negotiating media: total probe <= 5.5 seconds.
        ready, control_state = await asyncio.gather(self.gateway_ready(), self.control(active))
        video_state = await self.video() if ready else "gateway"
        if not ready or video_state == "gateway":
            configuration.update(status="waiting", detail="The video service is starting. If this does not finish in a minute, run make camera-apply on the server.")
            video.update(status="waiting", detail="Waiting for the video service. Do not change the camera password yet.")
        elif video_state == "live":
            video.update(status="ok", detail="The server received video. Browser playback is checked separately.")
        elif video_state == "auth":
            video.update(status="error", detail="The camera stream requires login or rejected the account. Check the local Camera Account username and password, not your Tapo cloud login.")
            video["fields"] = ["camera_username", "camera_password"]
        elif video_state == "unavailable":
            video.update(status="error", detail="The camera is not answering. If it was just turned on, wait a minute. Otherwise check its power and the router's port forward to camera port 554. The password has not been verified.")
        elif video_state == "unsupported":
            video.update(status="error", detail="The video format is not supported. Set the camera to H.264 in the Tapo app.")
        elif video_state == "waiting":
            video.update(status="waiting", detail="Still waiting for video. Retrying automatically; if this continues, check that the camera has power.")
        else:
            video.update(status="unknown", detail="No playable video was received yet. The password has not been verified.")
        if control_state == "optional":
            control.update(status="optional", detail="Movement is not configured. This is optional and does not block video.")
        elif control_state == "ok":
            control.update(status="ok", detail="The camera answered the movement connection check. No movement was sent.")
        elif control_state == "auth":
            control.update(status="error", detail="The camera rejected the movement login. Check the local Camera Account and camera clock. Video is checked separately.")
            control["fields"] = ["onvif_url", "camera_username", "camera_password"]
        else:
            control.update(status="unknown", detail="Pan & tilt could not be checked. This does not affect video.")
        if video_state == "auth" or control_state == "auth":
            credentials.update(status="error", detail="Login required or rejected. Check local Camera Account username/password, not your Tapo cloud login.")
        elif video_state == "live" or control_state == "ok":
            credentials.update(status="ok", detail="The camera accepted a request using the saved account. Video and movement are checked separately.")
        return result
