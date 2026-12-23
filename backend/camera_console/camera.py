"""Capability boundary. Demo means no camera connection and no simulated success."""

from enum import StrEnum
from typing import Protocol
from pydantic import BaseModel


class CapabilityState(StrEnum):
    UNKNOWN = "unknown"
    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"


class Capability(BaseModel):
    id: str
    name: str
    state: CapabilityState
    reason: str


class CameraStatus(BaseModel):
    name: str = "Tapo C200C"
    mode: str = "demo"
    connection: str = "not_configured"
    hardware_verified: bool = False
    model: str | None = None
    hardware_version: str | None = None
    firmware: str | None = None
    clock: str | None = None  # ok, wrong or refused; None when unknown.
    capabilities: list[Capability]
    message: str


class CameraAdapter(Protocol):
    def status(self) -> CameraStatus: ...


class DemoCamera:
    def status(self) -> CameraStatus:
        features = [
            ("live_video", "Live video"),
            ("audio", "Listen to audio"),
            ("ptz", "Pan / tilt"),
            ("manual_recording", "Server recording"),
            ("motion_events", "Native motion events"),
            ("auto_tracking", "Automatic tracking"),
            ("snapshot", "Snapshot"),
        ]
        return CameraStatus(
            capabilities=[Capability(id=id, name=name, state=CapabilityState.UNKNOWN,
                                     reason="Not probed: no hardware adapter configured.")
                          for id, name in features],
            message="Camera-free demo. No video, motor commands, recording or motion analysis is running.",
        )
