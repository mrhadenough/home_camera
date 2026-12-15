# Tapo Camera Console

A self-hosted web interface being built for one TP-Link Tapo C200C camera: live video and audio, manual and motion-triggered recordings, recording history, pan/tilt controls, and supported camera settings.

**Status: camera-free foundation implemented.** Login, persistent sessions, a responsive Live/History/Settings console, explicit capability states, and a Docker deployment scaffold are available. **Real video/audio, recording, camera control and motion events are not implemented yet.** Nothing is hardware verified.

## Agreed scope

- Run with Docker Compose on a Linux PC/server with network access to the camera.
- Simple, responsive browser UI; no Tapo cloud subscription required for server-side recording.
- Manual recording and motion-triggered clips saved on the server.
- Prefer camera-native detection and tracking over duplicating those features on the server.
- Expose additional features only after checking compatibility with the actual hardware and firmware.
- Research first; implement incrementally with explicit hardware-validation gates.

## Run the camera-free demo

Requires Linux, Python 3.13+ for credential setup, Docker Engine and Docker Compose v2.

```sh
python3 scripts/setup.py          # choose a new console password, NOT a Tapo password
docker compose up --build -d
```

Open **http://localhost:8080** and sign in as `admin` with the console password you chose. The setup script creates private, ignored credential/data files and records your UID/GID in `.env`. No default password and no camera credentials are included. Keep the default loopback binding until HTTPS access has been configured.

See [setup and development](docs/setup.md) for tests, password reset and deployment limitations. See [validation status](docs/validation.md) for what has actually been checked.


## Read first

1. [Camera capabilities and source documentation](docs/camera-capabilities.md)
2. [Proposed architecture and UI](docs/architecture.md)
3. [Implementation milestones and acceptance checks](docs/implementation-plan.md)

## Information needed before hardware validation

- Exact hardware version and firmware build (Tapo app → camera settings → device information).
- Whether a microSD card and/or Tapo Care are currently used.
- Server storage budget and desired retention period.
- Whether access is LAN-only or also needed over a VPN.

Do **not** put camera passwords, Tapo account credentials, or private camera URLs in this repository. A dedicated local **Camera Account**, created in the Tapo app, is used for RTSP/ONVIF; it is different from the TP-Link/Tapo cloud account.

## Main compatibility caveat

The C200C has built-in motion detection and automatic tracking, but that does not prove that every event or setting is available to third-party software. Basic RTSP/ONVIF features are the foundation; unofficial Tapo APIs are an optional, capability-tested extension. Two-way talk and camera microSD history are exploratory, not MVP promises.
