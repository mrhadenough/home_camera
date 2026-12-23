"""Private connection preferences. Secrets are write-only at the HTTP boundary.

Legacy environment/secret files seed the first configuration. Once saved, this
atomic private file is authoritative; camera changes activate on coordinated
API/media recreation, while router settings can be applied immediately.
"""

from dataclasses import replace
import ipaddress
import hashlib
import hmac
import http.client
import json
import re
import secrets
import urllib.error
import urllib.request
from pathlib import Path
import threading
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from .camera_config import CameraAccount, gateway_config, write_private
from .onvif import _path
from .router_network import RouterNetwork


def origin(value):
    parsed = urlsplit(value)
    return parsed.scheme, parsed.hostname, parsed.port if parsed.port is not None else {"http": 80, "https": 443, "rtsp": 554}.get(parsed.scheme)


def http_origin(value):
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value) or "\\" in value:
        raise ValueError("Invalid origin")
    parsed = urlsplit(value)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.path or parsed.query or parsed.fragment
            or (parsed.port is not None and not 1 <= parsed.port <= 65535)):
        raise ValueError("Invalid origin")


class ConnectionValues(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    router_url: str = Field(max_length=2048)
    camera_ipv4: str = Field(max_length=15)
    camera_mode: Literal["demo", "live"]
    rtsp_url: str = Field(max_length=2048)
    onvif_url: str = Field(max_length=2048)
    camera_username: str = Field(max_length=128)
    transcode_audio: bool
    onvif_events_origin: str = Field(max_length=2048)

    @model_validator(mode="after")
    def endpoints(self):
        if bool(self.router_url) != bool(self.camera_ipv4):
            raise ValueError("Router and camera IPv4 must be configured together")
        if self.router_url:
            http_origin(self.router_url)
            ipaddress.IPv4Address(self.camera_ipv4)
        if self.rtsp_url:
            CameraAccount(self.rtsp_url, self.camera_username or "validation", "validation", self.onvif_url,
                          self.transcode_audio)
            if any(c.isspace() for c in self.rtsp_url) or "\\" in self.rtsp_url:
                raise ValueError("Invalid RTSP endpoint")
            parsed = urlsplit(self.rtsp_url)
            if parsed.port is not None and not 1 <= parsed.port <= 65535:
                raise ValueError("Invalid RTSP port")
        if self.onvif_url:
            _path(self.onvif_url)
            if urlsplit(self.onvif_url).scheme not in {"http", "https"} or not urlsplit(self.onvif_url).hostname:
                raise ValueError("An absolute ONVIF endpoint is required")
        if self.camera_mode == "live" and not (self.rtsp_url and self.camera_username):
            raise ValueError("Live mode requires a local Camera Account")
        if any(ord(c) < 32 or ord(c) == 127 for c in self.camera_username):
            raise ValueError("Invalid local account username")
        if self.onvif_events_origin:
            http_origin(self.onvif_events_origin)
            if not self.onvif_url or origin(self.onvif_events_origin)[:2] != origin(self.onvif_url)[:2]:
                raise ValueError("Event origin must use the ONVIF host and scheme")
        return self


class ConnectionUpdate(ConnectionValues):
    # null preserves; an explicit empty router password removes authentication.
    router_password: SecretStr | None = Field(default=None, max_length=1024, repr=False)
    camera_password: SecretStr | None = Field(default=None, max_length=1024, repr=False)


class PrivateConnections(ConnectionValues):
    router_password: SecretStr = Field(default="", validate_default=True, max_length=1024, repr=False)
    camera_password: SecretStr = Field(default="", validate_default=True, max_length=1024, repr=False)

    @model_validator(mode="after")
    def credentials(self):
        for secret in (self.router_password, self.camera_password):
            if any(ord(c) < 32 or ord(c) == 127 for c in secret.get_secret_value()):
                raise ValueError("Invalid credentials")
        if self.camera_mode == "live" and not self.camera_password.get_secret_value():
            raise ValueError("Live mode requires a local account password")
        return self

    def public(self):
        return {key: getattr(self, key) for key in ConnectionValues.model_fields}

    def private(self):
        return {**self.public(), "router_password": self.router_password.get_secret_value(),
                "camera_password": self.camera_password.get_secret_value()}

    def camera_key(self):
        return {key: value for key, value in self.private().items()
                if key not in {"router_url", "camera_ipv4", "router_password"}}

    def account(self):
        if self.camera_mode != "live":
            return None
        return CameraAccount(self.rtsp_url, self.camera_username, self.camera_password.get_secret_value(),
                             self.onvif_url, self.transcode_audio)

    def effective(self, settings):
        return replace(settings, router_url=self.router_url, camera_ipv4=self.camera_ipv4,
                       camera_mode=self.camera_mode, onvif_events_origin=self.onvif_events_origin,
                       # The runtime account is injected directly, not loaded from a secret mount.
                       camera_account_file=settings.camera_account_file or Path("/unused/camera_account"))


def load_connections(path):
    if path.stat().st_size > 32768:
        raise ValueError("Invalid private connection file")
    data = json.loads(path.read_text())
    if (not isinstance(data, dict) or set(data) != {"version", "revision", "generation", "values"} or data["version"] != 1
            or type(data["revision"]) is not int or data["revision"] < 0
            or not isinstance(data["generation"], str) or re.fullmatch(r"(?:[a-f0-9]{32})?", data["generation"]) is None):
        raise ValueError("Invalid private connection file")
    return PrivateConnections.model_validate(data["values"]), data["revision"], data["generation"]



class ConnectionStore:
    def __init__(self, settings):
        self.path = settings.database.with_name(settings.database.stem + ".connections.json")
        self.gateway_path = settings.database.parent / "gateway" / "go2rtc.yaml"
        self.lock = threading.RLock()
        self.revision = 0
        self.generation = ""
        self.gateway_url = settings.media_gateway_url
        try:
            if self.path.exists():
                self.value, self.revision, self.generation = load_connections(self.path)
            else:
                account = CameraAccount.load(settings.camera_account_file) if settings.camera_mode == "live" else None
                password = settings.router_password_file.read_text().rstrip("\r\n") if settings.router_password_file else ""
                self.value = PrivateConnections(
                    router_url=settings.router_url.rstrip("/"), camera_ipv4=settings.camera_ipv4,
                    router_password=password, camera_mode=settings.camera_mode,
                    rtsp_url=account.rtsp_url if account else "", onvif_url=account.onvif_url if account else "",
                    camera_username=account.username if account else "", camera_password=account.password if account else "",
                    transcode_audio=account.transcode_audio if account else True,
                    onvif_events_origin=settings.onvif_events_origin,
                )
        except (OSError, ValueError, TypeError, KeyError):
            raise ValueError("Private connection settings are missing or invalid; inspect local configuration") from None
        if not self.generation:
            # Bind legacy/first-run accounts too: API-only recreation after CLI
            # setup must not consume the old gateway's unversioned camera alias.
            # A private keyed digest gives identical settings a stable opaque ID
            # without exposing a password-checkable fingerprint.
            key_path = settings.database.with_name(settings.database.stem + ".camera-key")
            try:
                if not key_path.exists():
                    write_private(key_path, secrets.token_hex(32) + "\n")
                if key_path.stat().st_size > 128:
                    raise ValueError
                key = bytes.fromhex(key_path.read_text().strip())
                if len(key) != 32:
                    raise ValueError
                self.generation = hmac.new(key, json.dumps(self.value.camera_key(), sort_keys=True).encode(), hashlib.sha256).hexdigest()[:32]
            except (OSError, ValueError):
                raise ValueError("Private camera generation key is missing or invalid") from None
        self.active = self.value.model_copy(deep=True)
        self.active_generation = self.generation
        self.media_source = "camera_" + self.active_generation if self.active_generation else "camera"
        self.network = RouterNetwork(self.active.effective(settings))
        # Public, secret-free coordination marker. A transport-only watcher must
        # not implicitly apply a camera configuration saved pending recreation.
        self.camera_state_path = settings.database.parent / "camera-settings-state.json"
        self.paired = self.active.camera_mode != "live"
        write_private(self.camera_state_path, json.dumps({"version": 1, "pending": not self.paired}) + "\n")

    def refresh_pair(self):
        # API-only restarts must not clear a pending marker while the gateway
        # still has the previous camera generation. Media starts after API health.
        with self.lock:
            if not self.paired and self.gateway_ready():
                write_private(self.camera_state_path, json.dumps({"version": 1,
                              "pending": self.value.camera_key() != self.active.camera_key()}) + "\n")
                self.paired = True
        return self.paired


    def payload(self):
        payload = {"values": self.value.public(), "revision": self.revision,
                "router_password_set": bool(self.value.router_password.get_secret_value()),
                "camera_password_set": bool(self.value.camera_password.get_secret_value()),
                "restart_required": (self.value.camera_key() != self.active.camera_key()
                                     or (bool(self.active_generation) and not self.gateway_ready()))}
        if self.network.hostname:
            payload["router_transport"] = {"hostname": self.network.hostname, "router_url": self.network.router_url}
        return payload

    def resolve(self, update):
        values = {key: getattr(update, key) for key in ConnectionValues.model_fields}
        # Never silently forward stored credentials to a newly entered destination.
        if (self.value.router_password.get_secret_value() and update.router_url
                and origin(update.router_url) != origin(self.value.router_url) and update.router_password is None):
            raise ValueError("Re-enter the router password for the new destination")
        for key in ("rtsp_url", "onvif_url", "onvif_events_origin"):
            destination = getattr(update, key)
            if (self.value.camera_password.get_secret_value() and destination
                    and origin(destination) != origin(getattr(self.value, key)) and update.camera_password is None):
                raise ValueError("Re-enter the camera password for the new destination")
        return PrivateConnections(**values,
                                  router_password=update.router_password if update.router_password is not None else self.value.router_password,
                                  camera_password=update.camera_password if update.camera_password is not None else self.value.camera_password)

    def save(self, value):
        generation = self.generation
        if value.camera_key() == self.active.camera_key():
            generation = self.active_generation
        elif value.camera_key() != self.value.camera_key():
            generation = secrets.token_hex(16)
        # Publish BEFORE saving private settings. The watcher checks again after
        # stopping API/media, closing the save-versus-recreation race.
        pending = value.camera_key() != self.active.camera_key()
        was_pending = self.value.camera_key() != self.active.camera_key()
        write_private(self.camera_state_path, json.dumps({"version": 1,
                      "pending": pending or was_pending or not self.paired}) + "\n")
        write_private(self.path, json.dumps({"version": 1, "revision": self.revision + 1,
                                           "generation": generation, "values": value.private()}, ensure_ascii=True) + "\n")
        self.value = value
        self.generation = generation
        self.revision += 1
        if was_pending and not pending and self.paired:
            # Clear only AFTER the rollback is durable. A failed private write
            # must never leave a false marker over still-pending credentials.
            write_private(self.camera_state_path, '{"version":1,"pending":false}\n')

    def gateway_request(self, path, method="GET"):
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                raise ValueError("Gateway redirect refused")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        request = urllib.request.Request(self.gateway_url + path, method=method)
        try:
            with opener.open(request, timeout=1) as response:
                return response.status
        except urllib.error.HTTPError as error:
            return error.code
        except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException):
            return None

    def gateway_ready(self):
        # A generation-bound name prevents API-only recreation from silently
        # showing/recording the previous camera. This bounded fixed-endpoint
        # probe reports pending until media has loaded the matching config.
        return self.gateway_request("/api/streams?src=" + self.media_source) == 200

    def reload_gateway(self):
        """Make a running gateway that lacks this camera re-read its private config."""
        if self.gateway_request("/api/streams?src=" + self.media_source) == 404:
            self.gateway_request("/api/restart", "POST")


    def prepare_gateway(self):
        # A dedicated read-only media mount exposes only this file, not console data.
        write_private(self.gateway_path, gateway_config(self.network.account(self.active.account()), stream_name=self.media_source))
