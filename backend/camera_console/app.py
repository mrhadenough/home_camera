from contextlib import asynccontextmanager
import hmac

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from urllib.parse import urlsplit

from .auth import COOKIE, LoginLimiter, Sessions, token_hash, verify_password
from .boundary import BodyLimitMiddleware
from .camera import CameraAdapter, CameraStatus, DemoCamera
from .config import Settings


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    sessions = Sessions(settings.database, settings.session_seconds)
    limiter = LoginLimiter()
    camera: CameraAdapter = DemoCamera()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        sessions.initialize(token_hash(settings.username + ":" + settings.password_hash))
        yield

    app = FastAPI(title="Tapo Console", version="0.1.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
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

    @app.get("/api/health")
    def health():
        return {"status": "ok", "mode": "demo"}

    @app.post("/api/login")
    def login(payload: Login, request: Request, response: Response):
        valid_password = verify_password(payload.password, settings.password_hash)
        if not hmac.compare_digest(payload.username.encode(), settings.username.encode()) or not valid_password:
            raise HTTPException(401, "Invalid username or password")
        token, csrf = sessions.create(request.cookies.get(COOKIE))
        response.set_cookie(COOKIE, token, max_age=settings.session_seconds,
                            httponly=True, secure=settings.secure_cookie, samesite="strict", path="/api")
        return {"authenticated": True, "csrf_token": csrf}

    @app.get("/api/session")
    def session(csrf: str = Depends(authenticated)):
        return {"authenticated": True, "csrf_token": csrf}

    @app.post("/api/logout", status_code=204)
    def logout(request: Request, response: Response, csrf: str = Depends(mutation)):
        sessions.revoke(request.cookies[COOKIE])
        response.delete_cookie(COOKIE, path="/api", secure=settings.secure_cookie,
                               httponly=True, samesite="strict")

    @app.get("/api/camera", response_model=CameraStatus, dependencies=[Depends(authenticated)])
    def camera_status():
        return camera.status()

    @app.get("/api/recordings", dependencies=[Depends(authenticated)])
    def recordings():
        return {"items": [], "source": "server"}

    @app.get("/api/events", dependencies=[Depends(authenticated)])
    def events():
        return {"items": [], "subscription": "not_configured"}

    @app.get("/api/system", dependencies=[Depends(authenticated)])
    def system():
        return {"mode": "demo", "camera_configured": False, "recording_armed": False,
                "storage": {"configured": False}, "version": "0.1.0"}

    return app
