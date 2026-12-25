"""Persistent operator preferences; deployment/security settings are never API input."""

import json
import threading

from pydantic import BaseModel, ConfigDict, Field, model_validator


class FeatureSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recording_enabled: bool = Field(strict=True)
    onvif_events_enabled: bool = Field(strict=True)
    motion_recording_enabled: bool = Field(strict=True)
    # Defaults keep preferences saved by earlier versions valid.
    slack_notifications_enabled: bool = Field(default=False, strict=True)
    # Camera media leaves the server only when each kind is chosen.
    slack_pictures_enabled: bool = Field(default=False, strict=True)
    slack_videos_enabled: bool = Field(default=False, strict=True)
    ptz_velocity: float = Field(ge=0.1, le=1.0, strict=True, allow_inf_nan=False)
    recording_max_seconds: int = Field(ge=1, le=86400, strict=True)
    recording_storage_max_bytes: int = Field(ge=1024**2, le=1024**5, strict=True)
    recording_min_free_bytes: int = Field(ge=0, le=1024**5, strict=True)
    recording_retention_days: int = Field(ge=1, le=3650, strict=True)

    @model_validator(mode="after")
    def motion_dependencies(self):
        if self.motion_recording_enabled and not (self.onvif_events_enabled and self.recording_enabled):
            raise ValueError("Motion clips require events and server recording")
        if self.slack_notifications_enabled and not self.onvif_events_enabled:
            raise ValueError("Slack alerts require events")
        if (self.slack_pictures_enabled or self.slack_videos_enabled) and not self.slack_notifications_enabled:
            raise ValueError("Slack pictures and videos require Slack alerts")
        if self.slack_videos_enabled and not self.motion_recording_enabled:
            raise ValueError("Slack videos require motion clips")
        return self


class FeatureStore:
    def __init__(self, sessions, settings):
        self.sessions = sessions
        self.lock = threading.RLock()
        self.revision = 0
        self.value = FeatureSettings(
            recording_enabled=settings.recording_directory is not None,
            onvif_events_enabled=settings.onvif_events_enabled,
            motion_recording_enabled=(settings.motion_recording_enabled and settings.onvif_events_enabled
                                      and settings.recording_directory is not None),
            **{name: getattr(settings, name) for name in FeatureSettings.model_fields
               if name not in {"recording_enabled", "onvif_events_enabled", "motion_recording_enabled"}
               and not name.startswith("slack_")},
        )

    def initialize(self):
        with self.sessions.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS feature_settings (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0)")
            row = db.execute("SELECT value, revision FROM feature_settings WHERE id=1").fetchone()
            if row:
                self.value = FeatureSettings.model_validate(json.loads(row[0]))
                self.revision = row[1]
            else:
                db.execute("INSERT INTO feature_settings(id, value) VALUES (1, ?)", (self.value.model_dump_json(),))

    def save(self, value):
        with self.sessions.connect() as db:
            db.execute("UPDATE feature_settings SET value=?, revision=? WHERE id=1", (value.model_dump_json(), self.revision + 1))
        self.value = value
        self.revision += 1
