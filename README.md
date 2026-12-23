# Tapo Camera Console

A self-hosted web interface being built for one TP-Link Tapo C200C camera: live video and audio, manual and motion-triggered recordings, recording history, pan/tilt controls, and supported camera settings.

**Status: live media, bounded PTZ, manual/motion recording and native event history implemented.** The operator confirms video/audio, manual recording and movement; 100% PTZ speed eliminates the reported noise on this camera and is now the default. Recording includes available audio, retention, authenticated playback/download and confirmed deletion. Native events and automatic motion clips start off for new installations. The separate event-port mapping is installed with server-only access; live polling and renewal work, while a fresh physical motion-to-clip retest remains required after deployment. **Settings controls feature switches, pan/tilt speed and recording limits without restarting. Camera-side tracking, two-way talk and camera SD history remain outside console control.**

## Agreed scope

- Run with Docker Compose on a Linux PC/server with network access to the camera.
- Simple, responsive browser UI; no Tapo cloud subscription required for server-side recording.
- Manual recording and motion-triggered clips saved on the server.
- Prefer camera-native detection and tracking over duplicating those features on the server.
- Expose additional features only after checking compatibility with the actual hardware and firmware.
- Research first; implement incrementally with explicit hardware-validation gates.

## Run the camera-free demo

Requires Linux, Make, Python 3.13+ for credential setup, Docker Engine and Docker Compose v2.

```sh
make up                          # first run: choose a new console password, NOT a Tapo password
```

Open **http://localhost:8080** and sign in as `admin` with the console password you chose. The setup script creates private, ignored credential/data files and records your UID/GID in `.env`. No default password and no camera credentials are included. Keep the default loopback binding until you configure HTTPS or explicitly opt into [trusted-LAN HTTP](docs/setup.md#optional-trusted-lan-http), which sends passwords and session cookies unencrypted.

`make up` runs the idempotent setup, then builds and starts the containers in the background. Later runs keep your existing credentials and `.env` without prompting. Run it as your regular user, without `sudo`. Use `make down` to stop the containers without deleting data. Compose manages the API/web services, health checks, secrets and persistent storage; Make is just the entry point.

See [setup and development](docs/setup.md) for tests, password reset and deployment limitations. See [validation status](docs/validation.md) for what has actually been checked.

For trusted loopback/Tailscale-only access, the optional `APP_DISABLE_AUTH=1` flag skips console login while retaining session/Origin/CSRF checks. It does not disable camera authentication. Anyone reaching the console can view/control it; see [passwordless setup and access restrictions](docs/setup.md#optional-passwordless-console-on-loopback--tailscale).

To add the camera, open **Settings**, enter the router address, router password and the local Camera Account, and choose **Connect camera**. The camera and its ports are found from the router and applied automatically. See [Settings and environment configuration](docs/settings.md) and [ESP32 firewall control](docs/camera-firewall.md).


## Connect the camera

```sh
make camera-discover             # automatically find the mapped camera; read-only diagnostics
make camera-connect              # enter the Camera Account privately once, then start
```

Initial CLI setup discovers endpoints from the configured ESP32's connected-device and forwarding tables. Settings also detects endpoints automatically; enter only the existing local Camera Account there, not separate RTSP/ONVIF URLs. After the first UI connection save, use Settings for subsequent credential changes; `make camera-discover` remains available for read-only diagnostics and uses the saved router password and current authorized watcher transport. Discovery cannot retrieve the camera password or prove a mapped camera is online. ONVIF/PTZ needs a separate TCP 2020 mapping; disabling firewall rules does not create one. See [live camera setup and control safety](docs/live-camera.md). Do not send passwords in chat.

For unattended router IP changes on a trusted LAN, run once on the Linux deployment host after `make up`:

```sh
make camera-monitor-enable MONITOR_ARGS=--trust-mdns
```

This explicitly trusts `esp32-nat-router.local` and installs/enables a restarting user service. It refreshes camera and firewall transport together, preserving ACLs and restoration records. Boot/logout operation also needs administrator-approved user lingering; the installer checks and warns but never changes host privileges. See [automatic monitoring and recovery](docs/dynamic-router.md). Stop the watcher deliberately before taking the deployment down for maintenance.

For storage limits, native event history and opt-in motion clips, see [recording/events setup and acceptance](docs/recordings-events.md). For the PTZ failure and native motor research, see [movement investigation](docs/ptz-research.md). Do not flash replacement firmware or run calibration to test motor sound automatically.

The **Live** toolbar has pan/tilt, snapshot, audio, recording and **More** (zoom). One small panel opens at a time outside the video. Video reconnects by itself; a **Play** button appears on the picture only if the browser or phone paused it. **History** contains recordings/events and **Settings** manages persistent feature switches. Technical diagnostics and recording limits expand on demand. Camera diagnostics, event initialization and firewall health recover/check automatically while the API runs; video keeps reconnecting slowly after long outages. Commands are never replayed automatically.

## Read first

1. [Camera capabilities and source documentation](docs/camera-capabilities.md)
2. [Proposed architecture and UI](docs/architecture.md)
3. [Implementation milestones and acceptance checks](docs/implementation-plan.md)

## Information needed before hardware validation

- Confirm the current hardware/firmware after any updates; earlier ONVIF identified C200C hardware 5.0 (see validation notes).
- Whether a microSD card and/or Tapo Care are currently used.
- Server storage budget and desired retention period.
- Whether access is LAN-only or also needed over a VPN.

Do **not** put camera passwords, Tapo account credentials, or private camera URLs in this repository. A dedicated local **Camera Account**, created in the Tapo app, is used for RTSP/ONVIF; it is different from the TP-Link/Tapo cloud account.

## Capabilities

What this console does with a Tapo C200C. The web UI shows a control as disabled when the camera does not offer it.

| Capability | Status | Notes |
| --- | --- | --- |
| Live video | Supported | H.264 over RTSP, up to 1080p |
| Listen to audio | Supported | Starts muted; converted for browsers by default |
| Pan and tilt | Supported | Short steps with automatic Stop; needs the TCP 2020 forward |
| Snapshot | Supported | Saves the full picture from the browser, ignoring zoom |
| Digital zoom | Supported | 1–3× in the browser; the camera has no optical zoom |
| Manual recording | Supported | Saved on the server with retention limits |
| Motion events and motion clips | Supported, off by default | Needs the TCP 1024 forward |
| Auto tracking, person detection | Tapo app only | Turn on in the Tapo app; the camera does it by itself |
| Two-way talk, camera microSD history | Not supported | |

Research and evidence: [camera capabilities](docs/camera-capabilities.md). Live connection details, model and firmware are under **Settings → Technical details**.

## Main compatibility caveat

The C200C has built-in motion detection and automatic tracking, but that does not prove that every event or setting is available to third-party software. Basic RTSP/ONVIF features are the foundation; unofficial Tapo APIs are an optional, capability-tested extension. Two-way talk and camera microSD history are exploratory, not MVP promises.
