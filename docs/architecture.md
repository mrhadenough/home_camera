# Proposed architecture

Target architecture for one C200C, one Linux Docker host and a small number of browser viewers. Authentication, demo/live capabilities, optional ESP32 firewall control, authenticated MSE/fMP4 video/audio, browser snapshots/digital zoom and bounded ONVIF pan/tilt are implemented. Manual/motion recording, history/retention, opt-in native PullPoint events and persistent runtime feature settings are implemented; see [recording/events](recordings-events.md). Camera-side tracking/settings and WebRTC/HLS remain planned. The operator confirms real video/audio; mechanical/noise acceptance, new recording/events hardware acceptance and production-container acceptance remain open. See [validation](validation.md).

## Stack

| Component | Proposal | Reason |
| --- | --- | --- |
| UI | React + TypeScript + Vite | Small responsive interface, typed API client |
| API / control plane | Python + FastAPI | Integrates with Python camera libraries; HTTP and WebSocket support |
| Camera control | ONVIF first; optional `pytapo` adapter | Standards for basic controls/events; isolated unofficial API for extra settings |
| Media gateway | `go2rtc` | Restream RTSP into browser-compatible WebRTC/MSE without sending camera credentials to the browser |
| Recorder | Supervised FFmpeg worker | Reliable local recording; copy H.264 video where possible |
| Metadata | SQLite, migrations | Adequate for a single camera and modest event volume |
| Storage | Persistent server volume | Explicit retention, playback, export, and recovery |
| Edge | Reverse proxy serving UI and routing API/media | Single authenticated browser origin |
| Deployment | Docker Compose | Repeatable Linux deployment; pin dependencies/images during implementation |

Select exact versions and inspect licenses/security advisories before implementation. Do not rely on floating `latest` tags.

## Data flow

```text
C200C -- RTSP ----------------> go2rtc -- WebRTC / MSE --> Browser
                                  |
                                  +-- internal RTSP --> FFmpeg --> recording volume

C200C <-- ONVIF / Tapo API --> FastAPI <--- HTTP / WebSocket ---> Browser
                                  |
                                  +-- event consumer --> recording coordinator
                                  +-- SQLite metadata / retention worker
```

The browser cannot play an RTSP URL directly. Camera connections and credentials stay server-side. The media gateway should share upstream connections where possible to avoid exhausting the camera's limited concurrent streams.

## Browser playback

- Current transport is authenticated MSE/fMP4 over WebSockets, selected to work through the existing HTTP reverse proxy without public media ports. WebRTC remains a future low-latency option; actual H.264 and browser support still require target-device validation.
- Provide a tested MSE fallback where supported. If necessary, add HLS later; do not silently assume one transport works in every browser.
- Preserve H.264 video without transcoding where possible. Audio codec inspection determines whether FFmpeg must convert audio for WebRTC or MP4 playback.
- Start live playback muted and provide an explicit unmute button, consistent with browser autoplay rules.
- Distinguish connecting, live, reconnecting, privacy mode, authentication failure, and offline states.
- Two-way talk is a separate experimental path, requires HTTPS/secure context for browser microphone access, and is not part of MVP acceptance.

## Camera capability layer

Expose feature states such as `unknown`, `supported`, `unsupported`, and `temporarily_unavailable`, with a reason and last successful check. Do not label a timeout or failed login as proof of unsupported hardware.

- Probe device identity, media profiles, PTZ, event services/topics, and readable settings before enabling corresponding controls.
- Use ONVIF PullPoint subscriptions if supported; renew, reconnect with bounded backoff, normalize start/end states, and retain the original topic for diagnostics.
- Distinguish motion, person, and sound events; do not infer object coordinates or tracking status from a generic motion notification.
- Use bounded, serialized camera commands with timeouts; run blocking SDK calls off the API event loop.
- Test state-changing capabilities explicitly with user awareness. No startup calibration, reboot, alarm activation, SD formatting, or settings reset.
- Read settings before changing them and read back afterward; display actual reported state rather than optimistic success.
- With automatic tracking active, define how manual pan/tilt behaves on the tested firmware. Never silently disable tracking to satisfy a movement request.
- If camera events are unavailable, offer opt-in server-side motion analysis of the low-quality stream. Report that fallback clearly and measure CPU usage first. Server-side object tracking is not an implicit fallback.

## Recording design

MVP history means **recordings on the Docker host**, not camera microSD or Tapo Care history.

- One recording coordinator arbitrates manual and motion reasons so they cannot create competing camera readers or duplicate clips unnecessarily.
- Manual start/stop is idempotent. Stopping a manual reason must not terminate an independently active motion recording; the UI explains which reasons are active.
- Motion recordings use a configurable post-event window, merge nearby triggers, impose a maximum clip duration, and tolerate missing event-end notifications.
- A proposed 5-second pre-roll needs a short rolling media buffer while motion recording is armed. Start at keyframes and record the actual clip bounds; do not promise frame-exact cuts with video stream copy.
- Pre-roll buffering still processes/stores recent video even when no clip is saved. Make arming/buffering status visible and delete expired buffer segments promptly. Keep this buffer ephemeral, not in long-term backups.
- Provisional defaults for implementation: motion recording initially disarmed; pre-roll 5 seconds; post-roll 15 seconds; maximum clip 5 minutes. Confirm these and storage limits before enabling automatic recording.
- Use crash-tolerant temporary/segmented recording and finalize browser-playable MP4 clips atomically; inspect audio codec and transcode audio if necessary.
- Record states: starting, recording, finalizing, ready, interrupted, failed. List partial/unavailable footage honestly.
- On startup, reconcile database entries and files. Only `ready` assets are offered as complete downloads. Recover playable partials when possible; avoid deleting unrelated files.
- Retention needs both maximum age and a disk-space budget, plus a minimum-free-space threshold. Never delete active segments. Stop cleanly and alert if space cannot be reclaimed.
- Store UTC timestamps, event source, recording reasons, actual start/end, size, duration, and completion/error state; display in the user's local timezone.
- Serve playback with HTTP Range support, authenticated downloads, and safe server-generated IDs rather than arbitrary filesystem paths.

## Simple UI

```text
Camera Console                 Camera: Online   Motion recording: Armed
[Live] [History] [Settings]

+--------------------------------+  Pan / tilt
|                                |       ↑
|           live video           |    ←  •  →
|                                |       ↓
+--------------------------------+
[Unmute] [Record / Stop] [Snapshot]   Tracking: On / Off / Unavailable

Recent events / latest recordings  | Connection and storage status
```

- **Live:** video, microphone listening toggle, manual recording, snapshot, pan/tilt, last event. Tracking and other controls only when verified. A browser digital zoom is not an optical camera zoom.
- **History:** date filter, manual/motion filter, thumbnails, duration, playback, download, delete with confirmation; identify server vs camera storage if SD support is added later.
- **Settings:** connection diagnostics, firmware/capabilities, event health, recording arming, retention/storage, and verified camera settings such as night mode or detection sensitivity.
- Advanced/destructive actions are out of MVP. Unsupported features remain explanatory rather than presenting controls that silently fail.

## Deployment and security boundaries

- No privileged containers or host networking by default. Configure a camera IP/DHCP reservation; explicit IP access avoids depending on multicast discovery crossing Docker networks.
- API, media management, database, and internal RTSP ports remain private to the Compose network. Only the authenticated web edge and required WebRTC media transport are reachable from client networks.
- WebRTC needs a reachable ICE candidate and a documented media port mapping; reverse-proxying HTTP signaling alone is insufficient. Verify go2rtc's configured TCP/UDP media ports on LAN and VPN. Prefer direct LAN/VPN connectivity; no public camera port forwarding.
- Protect UI, API, signaling, MSE/WebSocket streams, thumbnails, and recording URLs. Do not accidentally expose the gateway's generic admin API, arbitrary stream-source endpoints, or debugging pages through the proxy.
- Use an application login/session even for LAN deployment. Secure cookies under HTTPS, appropriate same-site policy, CSRF/origin protection for mutations and WebSockets, and login rate limits.
- Use local camera credentials for RTSP/ONVIF. Optional Tapo API credentials are a separate, explicitly enabled integration; never request cloud credentials unnecessarily.
- Use read-only secret files with restrictive host permissions for credentials. Any generated media config containing credentials must also be private. No secrets in browser responses, logs, git, screenshots, telemetry, or exported diagnostics.
- Do not provide arbitrary shell/FFmpeg arguments or arbitrary external URLs through the UI. Validate configured camera targets; redact credentials in errors and process diagnostics.
- Run as non-root where possible, use least-privilege writable volumes, configure log rotation, and keep authentication/session keys persistent across restarts.
- Bind the web edge to the intended LAN interface or loopback until the operator explicitly configures access. HTTPS is recommended on LAN and required for remote/browser-microphone scenarios beyond localhost.
- Remote access, if requested, is over VPN. Internet-facing deployment and multi-user permissions require separate hardening and are not assumed here.
- Privacy mode must suspend server recording/buffering and prevent stale buffered playback; verify on-device behavior rather than treating a stopped stream as proof of privacy.

## Deliberate non-goals for MVP

Multi-camera management, facial recognition, server-side AI tracking, cloud archive access, user administration/roles, destructive SD-card management, and guaranteed two-way talk. Camera microSD playback is a separate compatibility-gated extension.
