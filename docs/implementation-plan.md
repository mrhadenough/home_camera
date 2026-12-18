# Implementation plan

**Current phase: manual/motion recording, native events and persistent runtime settings implemented; motion-trigger acceptance pending.** Authentication, demo/live UI, MSE video/audio, browser snapshots/digital zoom, bounded ONVIF pan/tilt and optional ESP32 firewall controls are implemented. The minimal UI keeps all implemented features accessible, with advanced diagnostics collapsed. Settings controls recording availability, events, motion arming, PTZ speed and recording policy without restarting. The operator confirms real video/audio, manual recording and movement at the new 100% default. The separate native event port is now mapped for the recording server only; live polling/renewal succeeded, but a fresh physical motion-to-clip retest remains. Camera-side tracking/settings and experimental talk/SD features remain open. See [recording/events](recordings-events.md), [PTZ research](ptz-research.md) and [validation status](validation.md).

## 0. Validate the actual camera

Collect hardware/firmware/region, microSD/Tapo Care usage, intended browsers, host resources, and recording storage/retention requirements. Configure a DHCP reservation and local Camera Account privately.

Run a small, read-only diagnostic first:

- Inspect RTSP main/substream codecs, resolution, frame rate, audio presence, and reconnect behavior.
- Query ONVIF identity, services, profiles, PTZ capabilities, event capabilities and topics.
- Subscribe using one event mode; trigger a physical motion event and measure delivery latency and event-end behavior. Test repeated events and resubscription.
- Query optional Tapo settings only when credentials and compatibility permit.
- Save a sanitized capability report with model, hardware version, firmware, dependency versions and observed results. Never save credentials or credential-bearing stream URLs.

With explicit operator participation, test bounded pan/tilt and tracking-toggle readback, restoring initial settings. Do not run upstream full device test suites blindly: pytapo warns that its tests can move the camera, change privacy mode and reboot it.

**Exit gate:** know which MVP features work through standard protocols and whether motion clips need an opt-in fallback. If hardware is unavailable, scaffold with mocks but keep compatibility claims unverified.

## 1. Docker foundation and live view

- Create frontend, backend, media gateway and reverse-proxy services.
- Pin versions, choose a maintained Python/ONVIF client, and isolate blocking camera calls.
- Add secret-file configuration, login/session security, health checks and explicit network mappings.
- Implement camera diagnostics, capability state and a responsive Live screen.
- Implement authenticated live transport and audio unmute. MSE is implemented; WebRTC/fallback transport work remains open.
- Implement safe pan/tilt using whichever bounded operation is exposed. For continuous movement, use short movement timeouts plus Stop on release/disconnect; never depend solely on browser pointer-up.
- Add snapshot capture and explicit reconnect/offline UI.

**Acceptance:** authenticated desktop and mobile browsers can view video/listen to audio on the intended LAN; pan/tilt stops safely; unauthorized requests cannot access any media or recording endpoints. A bad password/offline camera produces actionable errors and no secret leakage. Two viewers do not create unnecessary direct camera connections.

## 2. Manual recording and server history

**Implemented offline:** manual coordinator, fixed private gateway FFmpeg capture, separate SQLite metadata, bounded shutdown/size/duration, FFprobe validation, interrupted-startup reconciliation, age/size/free-space retention, authenticated Range playback/download, strict confirmed deletion, local date/state UI filters and storage diagnostics. Synthetic native AAC and G.711-to-AAC recordings decode successfully. **Still open:** thumbnails, larger-library pagination and actual Docker/camera/browser recording acceptance. Recording remains disabled until storage is explicitly configured.

- Add the recording coordinator, FFmpeg supervisor, SQLite migrations and persistent volumes.
- Implement start/stop, finalization, thumbnails, date/reason filters, player, download and confirmed deletion.
- Add HTTP Range playback, age/size/free-space retention and startup reconciliation.
- Explicitly distinguish server history from optional camera SD history in UI/API naming.

**Acceptance:** a recorded clip plays in target browsers with audio when available; repeated start/stop requests are safe; files and history survive Compose restarts. Camera loss, worker crashes and disk-full conditions produce truthful failed/interrupted states, not false successful recordings. Download/playback authorization and path traversal protections are tested.

## 3. Native motion events and automatic clips


**Implemented offline:** one opt-in PullPoint worker, lease renewal, bounded backoff/cleanup, safe NAT subscription addressing, conservative motion normalization, duplicate coalescing, bounded persisted history and UI health/history. **Not implemented:** pre/post-roll buffers, clip extension or fallback analysis. Real event topics, trigger/end timing and reconnection behavior are unverified; motion clips are separately opt-in.
- Add one ONVIF event consumer with lease renewal, reconnect/backoff and event normalization.
- Add visible arm/disarm state and configurable pre-roll, post-roll, event merging and maximum clip length.
- Show event source, last event time and subscription health separately from camera connectivity.
- Coordinate overlapping manual and motion reasons.
- If native events are unavailable, offer server-side motion analysis only as an explicit fallback. Do not enable CPU-heavy analysis silently.

**Acceptance:** real camera motion creates a playable clip with measured pre/post coverage; duplicate triggers do not create floods; a missing event end cannot leave recording unbounded. Disarming clears the temporary buffer and prevents new automatic clips. Subscription loss is visible and recovery does not require restarting the whole app.

## 4. Verified extra camera controls

Prioritize tracking enable/readback, night vision, detection sensitivity, microphone settings, status LED and image orientation where supported. Add activity-zone editing, presets or patrol only if the real device exposes suitable APIs.

**Acceptance:** each setting has a firmware-specific test result; unsupported/unknown/unavailable are distinct states. Failed writes are not shown as success. Settings are preserved across restarts rather than reset to application defaults. Manual movement/automatic tracking interactions are documented.

## 5. Optional experiments

- **Two-way talk:** evaluate the go2rtc Tapo backchannel first; alternatively evaluate pytapo's documented talk API. Request optional cloud credentials only if the operator chooses this feature. Test HTTPS microphone access, permissions, codec conversion, session cleanup, echo/feedback and single-speaker ownership.
- **Camera SD history:** evaluate pytapo listing, thumbnails, playback/download and interruption recovery. Label the source separately and do not imply that SD clips are local files or instantly downloadable.
- **Person/baby-cry events:** discover whether the firmware exposes distinct topics, then extend filters/triggers accordingly.

Failure of an experiment must not disable live video, manual recording or standard ONVIF controls.

## Verification strategy

- **Unit tests:** capability-state transitions, event normalization, recording state machine, overlapping reasons, pre/post-roll boundaries, retention, timestamp handling and secret redaction.
- **Integration tests:** synthetic RTSP video/audio plus a mock camera adapter; run real FFmpeg, metadata persistence, HTTP Range playback, interrupted writes and disk-pressure simulation.
- **Browser tests:** login, live/offline states, recording controls/history, mobile layout, authorization and unavailable-feature explanations.
- **Hardware tests:** tagged and opt-in; document physical side effects and restore changed settings. Verify actual motion events, pan/tilt safety, tracking and audio on the user's firmware.
- **Security checks:** unauthenticated media denial, proxy route allowlist, CSRF/origin enforcement, secret-free logs, no public gateway admin API and no arbitrary source/command injection.
- **Operational soak:** live view with two viewers, recurring motion, recording finalization, camera reconnects and container restarts; measure CPU/RAM, disk growth, native event latency and video latency. Set performance targets after a measured baseline rather than inventing guarantees.

## Repository layout

```text
frontend/             React/TypeScript console and UI tests
backend/              FastAPI sessions, live/demo adapter, ONVIF and media relay
infra/                Edge configuration and private media gateway reference
scripts/              Private local console/camera configuration
docs/                 Research, architecture, setup and validation reports
compose.yaml          Authenticated edge, API and private gateway deployment
```

## Open decisions

1. Reconfirm current firmware/region if changed; earlier authenticated ONVIF reported C200C hardware 5.0 and the firmware documented in validation notes.
2. Storage budget/retention — needed before automatic recording is armed.
3. Current microSD/Tapo Care use — check camera resource conflicts.
4. LAN-only versus VPN access and intended browsers — determines network and playback validation.
5. Whether optional cloud-password-dependent features are acceptable — not needed for standard RTSP/ONVIF operation.
