from contextlib import asynccontextmanager
import asyncio
from typing import Literal
import hmac
import logging

from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware
from urllib.parse import urlsplit

from .auth import COOKIE, LoginLimiter, Sessions, token_hash, verify_password
from .boundary import BodyLimitMiddleware
from .camera import CameraAdapter, CameraStatus, DemoCamera
from .config import Settings
from .firewall import CameraFirewall
from .router_firewall import FirewallError
from .live_camera import CameraUnavailable, LiveCamera
from .media import MediaRelay


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)


class PTZRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["left", "right", "up", "down", "stop"]
    duration_ms: int = Field(default=250, ge=100, le=500, strict=True)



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



def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    sessions = Sessions(settings.database, settings.session_seconds)
    limiter = LoginLimiter()
    camera: CameraAdapter = LiveCamera(settings) if settings.camera_mode == "live" else DemoCamera()
    media = MediaRelay(settings.media_gateway_url, camera if settings.camera_mode == "live" else None,
                       sessions, settings.origin)

    firewall = CameraFirewall(settings)
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        sessions.initialize(token_hash(f"{settings.username}:{settings.password_hash}:disable_auth={settings.disable_auth}"))
        if settings.disable_auth:
            logging.getLogger(__name__).warning(
                "Console login is DISABLED. Anyone reaching this origin can view/control the camera and change firewall rules."
            )
        await asyncio.to_thread(firewall.start)
        try:
            yield
        finally:
            await asyncio.to_thread(firewall.stop)
    app = FastAPI(title="Tapo Console", version="0.1.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.media_relay = media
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

    @app.get("/api/camera-internet", dependencies=[Depends(authenticated)])
    def camera_internet():
        return firewall.status()

    @app.post("/api/camera-internet", dependencies=[Depends(mutation)])
    def change_camera_internet(payload: InternetAccessRequest):
        if not firewall.configured:
            raise HTTPException(503, "Firewall controls are not configured")
        try:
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
        return camera.status()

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


    @app.get("/api/recordings", dependencies=[Depends(authenticated)])
    def recordings():
        return {"items": [], "source": "server"}

    @app.get("/api/events", dependencies=[Depends(authenticated)])
    def events():
        return {"items": [], "subscription": "not_configured"}

    @app.get("/api/system", dependencies=[Depends(authenticated)])
    def system():
        return {"mode": settings.camera_mode, "camera_configured": settings.camera_mode == "live", "recording_armed": False,
                "storage": {"configured": False}, "version": "0.1.0"}

    return app
