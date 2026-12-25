from contextlib import asynccontextmanager
from dataclasses import replace
import asyncio
from typing import Literal
import hmac
from datetime import date as CalendarDate, datetime, timezone
import logging
import os
import signal

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request, Response, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware
from urllib.parse import urlsplit

from .auth import COOKIE, LoginLimiter, Sessions, token_hash, verify_password
from .boundary import BodyLimitMiddleware
from .camera import CameraAdapter, CameraStatus, CapabilityState, DemoCamera
from .config import Settings
from .firewall import CameraFirewall
from .router_firewall import FirewallError, Router, normalize_router
from .discovery import DiscoveryError, camera_from_mappings, scan_networks, scan_routers
from .live_camera import CameraUnavailable, LiveCamera
from .media import MediaRelay
from .recordings import RecordingError, Recordings
from .events import Events
from .features import FeatureSettings, FeatureStore
from .connections import ConnectionStore, ConnectionUpdate, origin
from .connection_status import ConnectionDiagnostics, ConnectionStatus
from .monitoring import RecoveryMonitor
from .notifications import SlackNotifier


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)


class PTZRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["left", "right", "up", "down", "stop"]
    duration_ms: int = Field(default=250, ge=100, le=500, strict=True)



class RecordingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["start", "stop"]


class DeleteRecordingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: bool = Field(strict=True)

    @model_validator(mode="after")
    def confirmed(self):
        if not self.confirm:
            raise ValueError("Explicit confirmation is required")
        return self



class InternetAccessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["allow_temporary", "allow_persistent", "block"]
    duration_seconds: int | None = Field(default=None, ge=30, le=3600, strict=True)
    confirm: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def validate_action(self):
        if self.action != "block" and not self.confirm:
            raise ValueError("Explicit confirmation is required to enable Internet access")
        if (self.action == "allow_temporary") != (self.duration_seconds is not None):
            raise ValueError("A duration is required only for temporary access")
        return self



class ConnectRequest(BaseModel):
    """What a person knows. Camera address, ports and mode are discovered."""
    model_config = ConfigDict(extra="forbid")
    router_url: str = Field(default="", max_length=2048)
    router_password: SecretStr | None = Field(default=None, max_length=1024, repr=False)
    camera_username: str = Field(default="", max_length=128)
    camera_password: SecretStr | None = Field(default=None, max_length=1024, repr=False)
    camera_ipv4: str = Field(default="", max_length=15)  # Only to choose between several cameras.
    transcode_audio: bool | None = None


class FindRouterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    near: str = Field(default="", max_length=2048)


def restart_process():
    """Graceful exit; the supervisor starts the API again with the saved settings."""
    os.kill(os.getpid(), signal.SIGTERM)


def host_of(value):
    try:
        return urlsplit(value if "://" in value else "http://" + value).hostname
    except ValueError:
        return None


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    connections = ConnectionStore(settings)
    settings = connections.active.effective(settings)
    settings = replace(settings, onvif_events_origin=connections.network.url(settings.onvif_events_origin))
    sessions = Sessions(settings.database, settings.session_seconds)
    limiter = LoginLimiter()
    preferences = FeatureStore(sessions, settings)
    camera: CameraAdapter = (LiveCamera(settings, account=connections.network.account(connections.active.account()))
                             if settings.camera_mode == "live" else DemoCamera())
    media = MediaRelay(settings.media_gateway_url, camera if settings.camera_mode == "live" else None,
                       sessions, settings.origin)

    media.network_ready = connections.network.ready
    if isinstance(camera, LiveCamera) and camera.onvif:
        camera.onvif.network_ready = connections.network.ready
    media.set_source(connections.media_source)
    diagnostics = ConnectionDiagnostics(connections, media)
    firewall = CameraFirewall(settings, password=connections.value.router_password.get_secret_value())
    recordings = Recordings(settings, source=connections.media_source)
    recordings.network_ready = connections.network.ready
    notifier = SlackNotifier(settings, source=connections.media_source, open_clip=recordings.open_clip)
    recordings.on_motion_clip = notifier.clip
    events = Events(settings, camera.account if isinstance(camera, LiveCamera) else None,
                    on_motion=recordings.motion, on_alert=notifier.motion)
    events.network_ready = connections.network.ready
    recovery = RecoveryMonitor(camera, events)
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        sessions.initialize(token_hash(f"{settings.username}:{settings.password_hash}:disable_auth={settings.disable_auth}"))
        preferences.initialize()
        await asyncio.to_thread(connections.prepare_gateway)
        recordings.configure(preferences.value)
        if isinstance(camera, LiveCamera) and camera.onvif:
            camera.onvif.set_velocity(preferences.value.ptz_velocity)
        if settings.disable_auth:
            logging.getLogger(__name__).warning(
                "Console login is DISABLED. Anyone reaching this origin can view/control the camera and change firewall rules."
            )
        await asyncio.to_thread(firewall.start)
        await asyncio.to_thread(recordings.initialize)
        notifier.configure(preferences.value)
        await asyncio.to_thread(events.configure, preferences.value)
        await asyncio.to_thread(events.start)
        async def pair_camera():
            attempt = 0
            while not connections.paired:
                try:
                    await asyncio.to_thread(connections.refresh_pair)
                except (OSError, ValueError):
                    logging.getLogger(__name__).warning("Camera pairing marker could not be updated; automatic router cutover remains paused.")
                if not connections.paired:
                    # Media may still be running with the previous camera. Give a
                    # reload time to finish before deciding that it needs another.
                    if attempt % 10 == 0:
                        await asyncio.to_thread(connections.reload_gateway)
                    attempt += 1
                    await asyncio.sleep(1)
        pair_task = asyncio.create_task(pair_camera())
        recovery.start()
        try:
            yield
        finally:
            await diagnostics.close()
            pair_task.cancel()
            await asyncio.gather(pair_task, return_exceptions=True)
            await asyncio.to_thread(recovery.stop)
            await asyncio.to_thread(events.stop)
            await asyncio.to_thread(notifier.stop)
            await asyncio.to_thread(recordings.shutdown)
            await asyncio.to_thread(firewall.stop)
    app = FastAPI(title="Tapo Console", version="0.1.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.media_relay = media
    app.state.recordings = recordings
    app.state.events = events
    app.state.notifier = notifier
    app.state.recovery = recovery
    app.state.connections = connections
    app.state.connection_diagnostics = diagnostics
    app.state.firewall = firewall
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[urlsplit(settings.origin).hostname])
    app.add_middleware(BodyLimitMiddleware)

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        # No CORS: browser mutations must carry the configured exact origin.
        if request.method not in {"GET", "HEAD", "OPTIONS"} and request.headers.get("origin") != settings.origin:
            response = JSONResponse({"detail": "Origin not allowed"}, status_code=403)
        elif request.method == "POST" and request.url.path == "/api/login" and not limiter.allow():
            response = JSONResponse({"detail": "Too many login attempts. Try again in one minute."},
                                    status_code=429, headers={"Retry-After": "60"})
        else:
            response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(RecordingError)
    async def recording_error(request: Request, error: RecordingError):
        return JSONResponse({"detail": error.message}, status_code=error.status)


    @app.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, error: RequestValidationError):
        # Default validation details include submitted values; never echo passwords.
        return JSONResponse({"detail": "Invalid request"}, status_code=422)

    def authenticated(request: Request) -> str:
        csrf = sessions.csrf(request.cookies.get(COOKIE))
        if csrf is None:
            raise HTTPException(401, "Sign in required")
        return csrf

    def mutation(request: Request, csrf: str = Depends(authenticated)) -> str:
        if not hmac.compare_digest(request.headers.get("x-csrf-token", "").encode(), csrf.encode()):
            raise HTTPException(403, "CSRF token missing or invalid")
        return csrf

    def feature_payload():
        return {"values": preferences.value.model_dump(), "revision": preferences.revision,
                "availability": {"recording": recordings.configured and settings.camera_mode == "live",
                                 "events": events.configured,
                                 "slack": notifier.configured and events.configured,
                                 "ptz": isinstance(camera, LiveCamera) and camera.onvif is not None}}

    @app.get("/api/settings", dependencies=[Depends(authenticated)])
    def feature_settings():
        with preferences.lock:
            return feature_payload()

    @app.put("/api/settings", dependencies=[Depends(mutation)])
    def change_feature_settings(payload: FeatureSettings, if_match: str | None = Header(default=None)):
        with preferences.lock:
            if if_match != str(preferences.revision):
                raise HTTPException(412, "Settings changed; reload before saving")
            previous = preferences.value
            # Reject changes that would alter an in-flight clip's verification
            # policy. Event/recording toggles remain usable, including disarming.
            policy = ("recording_max_seconds", "recording_storage_max_bytes",
                      "recording_min_free_bytes", "recording_retention_days")
            with recordings.lock:
                if recordings.active_id and any(getattr(payload, k) != getattr(previous, k) for k in policy):
                    raise HTTPException(409, "Stop recording before changing storage or clip limits")
                availability = feature_payload()["availability"]
                for field, capability in (("recording_enabled", "recording"), ("onvif_events_enabled", "events"),
                                          ("slack_notifications_enabled", "slack")):
                    if getattr(payload, field) and not getattr(previous, field) and not availability[capability]:
                        raise HTTPException(409, "This feature requires camera or storage setup on the server")
                preferences.save(payload)
                recordings.configure(payload)
                notifier.configure(payload)
            if isinstance(camera, LiveCamera) and camera.onvif:
                camera.onvif.set_velocity(payload.ptz_velocity)
            try:
                events.configure(payload)
            except RuntimeError:
                raise HTTPException(503, "Event settings could not be applied; reload settings and check event status") from None
            if events.enabled and events.thread is None:
                raise HTTPException(503, "Event subscription could not start; check private event storage")
            return feature_payload()


    @app.get("/api/router-network", dependencies=[Depends(authenticated)])
    def router_network():
        return connections.network.status()


    @app.get("/api/settings/connection-status", response_model=ConnectionStatus, response_model_exclude_none=True,
             dependencies=[Depends(authenticated)])
    async def connection_status():
        return await diagnostics.status()


    @app.get("/api/settings/connections", dependencies=[Depends(authenticated)])
    def connection_settings():
        with connections.lock:
            return connections.payload()

    @app.put("/api/settings/connections", dependencies=[Depends(mutation)])
    def change_connections(payload: ConnectionUpdate, if_match: str | None = Header(default=None)):
        return save_connections(payload, if_match)

    @app.post("/api/settings/find-router", dependencies=[Depends(mutation)])
    def find_router(payload: FindRouterRequest):
        # Person-initiated, unauthenticated and limited to private /24s next to
        # addresses already known here. Results are suggestions, not trusted devices.
        network = connections.network.status()
        networks = scan_networks(host_of(payload.near), host_of(connections.value.router_url),
                                 network["observed_ipv4"], host_of(settings.origin))[:2]
        if not networks:
            raise HTTPException(422, "The console does not know your network yet. Enter the router address, for example 192.168.1.42")
        return {"routers": [found["router_url"] for block in networks for found in scan_routers(block, workers=64)]}

    @app.post("/api/settings/connect", dependencies=[Depends(mutation)])
    def connect_camera(payload: ConnectRequest, background: BackgroundTasks, if_match: str | None = Header(default=None)):
        with connections.lock:
            if if_match != str(connections.revision):
                raise HTTPException(412, "Connection settings changed; reload before saving")
            previous = connections.value
            managed = connections.network.hostname
            try:
                router_url = previous.router_url if managed or not payload.router_url.strip() else normalize_router(payload.router_url.strip())
                new_router = origin(router_url) != origin(previous.router_url)
            except (FirewallError, ValueError):
                raise HTTPException(422, "Enter a valid router address, for example 192.168.1.42") from None
            if not router_url:
                raise HTTPException(422, "Enter the router address")
            saved_password = previous.router_password.get_secret_value()
            if new_router and saved_password and payload.router_password is None:
                raise HTTPException(422, "Enter the router password for the new address")
            if not payload.camera_username.strip() or (payload.camera_password is None and not previous.camera_password.get_secret_value()):
                raise HTTPException(422, "Enter the Camera Account username and password from the Tapo app")
            password = payload.router_password.get_secret_value() if payload.router_password is not None else saved_password
            router = Router(router_url, password=password or None, timeout=3, connect_host=managed or None)
            router.network_ready = connections.network.ready
            try:
                page = router.page("/mappings")
            except FirewallError as error:
                # Classify only the fixed local messages; never return wire text.
                text = str(error)
                if text.startswith("Router login required"):
                    raise HTTPException(422, "Enter the router password") from None
                if text.startswith("Router login failed"):
                    raise HTTPException(422, "The router did not accept this password. Check it and try again in a minute") from None
                raise HTTPException(502, "The router did not respond. Check its address and that it has power") from None
            try:
                try:
                    found = camera_from_mappings(page, router_url, payload.camera_ipv4.strip())
                except DiscoveryError:
                    # Several cameras: keep using the one already chosen on this router.
                    if payload.camera_ipv4.strip() or new_router or not previous.camera_ipv4:
                        raise
                    found = camera_from_mappings(page, router_url, previous.camera_ipv4)
            except DiscoveryError as error:
                text = str(error)
                raise HTTPException(422, "More than one camera was found. Enter the camera IP address under More options"
                                    if text.startswith("Multiple RTSP") else
                                    "No camera was found. On the router's Mappings page, forward a port to camera port 554"
                                    if text.startswith("No camera RTSP") else
                                    "The router's port mappings could not be understood. Check its Mappings page") from None
            stream = "/stream2" if previous.rtsp_url.endswith("/stream2") else "/stream1"
            update = ConnectionUpdate(
                router_url=router_url, camera_ipv4=found.camera_ipv4, camera_mode="live",
                rtsp_url=found.rtsp_url.removesuffix("/stream1") + stream, onvif_url=found.onvif_url,
                onvif_events_origin=found.events_origin if found.onvif_url else "",
                camera_username=payload.camera_username.strip(),
                transcode_audio=previous.transcode_audio if payload.transcode_audio is None else payload.transcode_audio,
                router_password=payload.router_password, camera_password=payload.camera_password)
            try:
                value = connections.resolve(update)
            except ValueError:
                raise HTTPException(422, "The camera address changed. Enter the camera password again to use it") from None
            changed = value.camera_key() != connections.active.camera_key()
            if changed and settings.self_restart and recordings.active_id:
                raise HTTPException(409, "Stop the current recording first, then connect again")
            result = save_connections(update, if_match)
            applying = changed and settings.self_restart
            if applying:
                background.add_task(restart_process)
            return {**result, "applying": applying}

    def save_connections(payload: ConnectionUpdate, if_match: str | None):
        nonlocal firewall
        with connections.lock:
            if if_match != str(connections.revision):
                raise HTTPException(412, "Connection settings changed; reload before saving")
            try:
                value = connections.resolve(payload)
            except ValueError:
                raise HTTPException(422, "Invalid connection settings; re-enter credentials when changing destinations") from None
            previous = connections.value
            if connections.network.hostname and value.router_url != previous.router_url:
                raise HTTPException(409, "The router address is followed automatically. To change it here, first run: make up MONITOR=off")
            identity_changed = (value.router_url, value.camera_ipv4) != (previous.router_url, previous.camera_ipv4)
            if identity_changed and firewall.configured:
                # Never abandon an outstanding restoration window or an unknown policy.
                try:
                    with firewall.locked():
                        blocked = firewall.status_locked()["access"] == "blocked"
                except (FirewallError, OSError, ValueError, TypeError, KeyError):
                    blocked = False
                if not blocked:
                    raise HTTPException(409, "Block and verify the current camera before changing router or camera IPv4")
            replacement = (CameraFirewall(value.effective(settings), password=value.router_password.get_secret_value())
                           if identity_changed else None)
            password_changed = value.router_password != previous.router_password
            candidate = None
            if not identity_changed and firewall.configured and password_changed:
                route = {"connect_host": settings.router_hostname} if settings.router_hostname else {}
                candidate = Router(value.router_url, password=value.router_password.get_secret_value() or None, timeout=2, **route)
                candidate.network_ready = connections.network.ready
                # Do not discard working authentication while a restore deadline
                # depends on it. Verify the replacement using read-only requests.
                try:
                    with firewall.locked():
                        candidate.rules()
                except (FirewallError, OSError, ValueError, TypeError, KeyError):
                    raise HTTPException(502, "Router credentials could not be verified; settings were not saved") from None
            if replacement is not None and replacement.configured:
                try:
                    replacement.toggle.router.rules()
                except (FirewallError, OSError, ValueError, TypeError, KeyError):
                    raise HTTPException(502, "Router connection could not be verified; settings were not saved") from None
            try:
                if identity_changed:
                    firewall.stop()
                # Same-router credential replacement keeps restoration plans and the
                # worker alive, but replaces its cookie jar: no old login survives.
                with firewall.guard:
                    connections.save(value)
                    if candidate is not None:
                        firewall.toggle.router = candidate
            except OSError:
                if identity_changed:
                    firewall.start()
                raise HTTPException(503, "Connection settings could not be saved; reload before retrying") from None
            if replacement is not None:
                firewall = replacement
                app.state.firewall = firewall
                firewall.start()
            return connections.payload()

    @app.get("/api/camera-internet", dependencies=[Depends(authenticated)])
    def camera_internet():
        with connections.lock:
            return firewall.status()

    @app.post("/api/camera-internet", dependencies=[Depends(mutation)])
    def change_camera_internet(payload: InternetAccessRequest):
        try:
            with connections.lock:
                if not firewall.configured:
                    raise HTTPException(503, "Firewall controls are not configured")
                return firewall.change(payload.action, payload.duration_seconds)
        except (FirewallError, OSError, ValueError, TypeError, KeyError):
            # Never include router exceptions, URLs, credentials or snapshots in responses.
            raise HTTPException(502, "Firewall change could not be verified. Inspect router rules.") from None


    @app.get("/api/health")
    def health():
        return {"status": "ok", "mode": settings.camera_mode}

    def session_payload(csrf: str):
        payload = {"authenticated": True, "csrf_token": csrf}
        if settings.disable_auth:
            payload["auth_disabled"] = True
        return payload

    def issue_session(request: Request, response: Response):
        token, csrf = sessions.create(request.cookies.get(COOKIE))
        response.set_cookie(COOKIE, token, max_age=settings.session_seconds,
                            httponly=True, secure=settings.secure_cookie, samesite="strict", path="/api")
        return session_payload(csrf)

    @app.post("/api/session")
    def bootstrap_session(request: Request, response: Response):
        # Exact Origin is required by middleware. No password is needed only in
        # explicit trusted-network mode; subsequent commands still require CSRF.
        csrf = sessions.csrf(request.cookies.get(COOKIE))
        if csrf is not None:
            return session_payload(csrf)
        if not settings.disable_auth:
            raise HTTPException(401, "Sign in required")
        return issue_session(request, response)


    @app.post("/api/login")
    def login(payload: Login, request: Request, response: Response):
        valid_password = verify_password(payload.password, settings.password_hash)
        if not hmac.compare_digest(payload.username.encode(), settings.username.encode()) or not valid_password:
            raise HTTPException(401, "Invalid username or password")
        return issue_session(request, response)
    @app.get("/api/session")
    def session(csrf: str = Depends(authenticated)):
        return session_payload(csrf)

    @app.post("/api/logout", status_code=204)
    def logout(request: Request, response: Response, csrf: str = Depends(mutation)):
        sessions.revoke(request.cookies[COOKIE])
        response.delete_cookie(COOKIE, path="/api", secure=settings.secure_cookie,
                               httponly=True, samesite="strict")

    @app.get("/api/camera", response_model=CameraStatus, dependencies=[Depends(authenticated)])
    def camera_status():
        status = camera.status()
        if settings.camera_mode == "live":
            record_status = recordings.status()
            event_status = events.status()
            for capability in status.capabilities:
                if capability.id == "manual_recording":
                    capability.state = (CapabilityState.SUPPORTED if record_status["available"] else
                                        CapabilityState.TEMPORARILY_UNAVAILABLE if record_status["configured"] else CapabilityState.UNSUPPORTED)
                    capability.reason = record_status["message"]
                elif capability.id == "motion_events" and events.enabled:
                    capability.state = (CapabilityState.SUPPORTED if event_status["subscription"] == "subscribed" else CapabilityState.TEMPORARILY_UNAVAILABLE)
                    capability.reason = event_status.get("message", "Configure ONVIF before enabling native events.")
        return status

    @app.websocket("/api/live/ws")
    async def live_stream(socket: WebSocket):
        await media.serve(socket)

    @app.post("/api/ptz", dependencies=[Depends(mutation)])
    def ptz(payload: PTZRequest):
        if settings.camera_mode != "live":
            raise HTTPException(503, "No camera controls are configured")
        try:
            return camera.command(payload.action, payload.duration_ms)
        except CameraUnavailable:
            raise HTTPException(502, "Camera command could not be verified. Send Stop and inspect the connection.") from None


    @app.get("/api/recording", dependencies=[Depends(authenticated)])
    def recording_status():
        return recordings.status()

    @app.post("/api/recording", dependencies=[Depends(mutation)])
    def recording_change(payload: RecordingRequest):
        return recordings.change(payload.action)

    @app.get("/api/recordings", dependencies=[Depends(authenticated)])
    def recording_history(date: str | None = None, reason: Literal["manual", "motion"] | None = None,
                          limit: int = Query(default=100, ge=1, le=500)):
        start = end = None
        if date is not None:
            try:
                day = CalendarDate.fromisoformat(date)
                start = datetime.combine(day, datetime.min.time(), timezone.utc).timestamp()
                end = start + 86400
            except (ValueError, OverflowError):
                raise HTTPException(422, "Invalid recording date") from None
        return recordings.list(start, end, limit, reason)

    @app.get("/api/recordings/{id}/media", dependencies=[Depends(authenticated)])
    def recording_media(id: str):
        return recordings.media(id)

    @app.get("/api/recordings/{id}/download", dependencies=[Depends(authenticated)])
    def recording_download(id: str):
        return recordings.media(id, download=True)

    @app.delete("/api/recordings/{id}", status_code=204, dependencies=[Depends(mutation)])
    def recording_delete(id: str, payload: DeleteRecordingRequest):
        recordings.delete(id)
        return Response(status_code=204)

    @app.get("/api/events", dependencies=[Depends(authenticated)])
    def event_history():
        return {**events.status(), "slack": notifier.status()}

    # TEMPORARY: remove with the Slack test button.
    @app.post("/api/slack-test", dependencies=[Depends(mutation)])
    def slack_test():
        if not notifier.configured:
            raise HTTPException(409, "Slack is not set up on the server")
        if not notifier.test_lock.acquire(blocking=False):
            raise HTTPException(409, "A test message is already being sent")
        try:
            return {"error": notifier.test()}
        finally:
            notifier.test_lock.release()

    @app.get("/api/system", dependencies=[Depends(authenticated)])
    def system():
        return {"mode": settings.camera_mode, "camera_configured": settings.camera_mode == "live", "recording_armed": (events.motion_listening() and recordings.status()["available"]),
                "storage": {"configured": recordings.configured}, "version": "0.1.0"}

    return app
