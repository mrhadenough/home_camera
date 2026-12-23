# Tapo Camera Console

A self-hosted web console for one TP-Link Tapo C200C: live video, pan and tilt, manual and motion recordings. It runs on a Linux server with Docker Compose and needs no Tapo cloud subscription. The camera can sit behind an ESP32 NAT router that controls its internet access.

## Status

Tested with a C200C, hardware 5.0, firmware 1.5.7.

### Done

- [x] Live video and audio that reconnect by themselves
- [x] Pan and tilt, snapshot, digital zoom
- [x] Manual recording
- [x] Motion recording, with a one-tap switch in History
- [x] Recording history: play, download, delete, automatic cleanup by age and size
- [x] Camera setup from the router address and two logins, with automatic discovery
- [x] Camera internet access switch (ESP32 firewall)
- [x] Follows the router when its address changes

### To do

- [ ] **Motion notifications.** Next step. Choose the channel first: phone push, Telegram or email.
- [ ] **Auto tracking switch.** Needs a router forward to camera port 443 and probably the TP-Link account password. Turn console login on first. Until then, use the Tapo app. [Findings](docs/camera-capabilities.md#motion-detection-versus-tracking)
- [ ] **Turn on console login** where `APP_DISABLE_AUTH=1` is set. Without it, anyone who can reach the console controls the camera and firewall.
- [ ] **Fix the camera clock.** It is wrong, probably because blocked internet access stops time sync. Timestamps drawn on video are affected; History uses server time.
- [ ] **Record from before the motion starts,** and extend a clip while motion continues.
- [ ] **Check the router firewall rules** after its last address change. [How to](docs/camera-firewall.md#explicit-service-destination-migration-after-dhcp-changes)
- [ ] **Camera microSD history.** Browse, play and download clips stored on the camera's card. Probably needs the TP-Link account password and extra router forwards, like auto tracking.

Not planned for now: two-way talk.

## Quick start

Requires Linux, Make, Python 3.13+, Docker Engine and Docker Compose v2.

```sh
make up      # first run asks you to choose a console password
make down    # stop; keeps your data
```

1. Open **http://localhost:8080** and sign in as `admin`.
2. In the Tapo app, create a **Camera Account** (Settings → Advanced Settings → Camera Account). It is separate from your TP-Link login.
3. In the console, open **Settings**, enter the router address, router password and Camera Account, then choose **Connect camera**.
4. Open **History** and turn on **Record on motion**.

The router must forward ports to the camera: 554 for video, 2020 for pan and tilt, 1024 for motion. See [router setup](docs/ESP32_CAMERA_SETUP.md).

If the router's address can change, run this once on the server. It makes the console trust the name `esp32-nat-router.local` on your network:

```sh
make camera-monitor-enable MONITOR_ARGS=--trust-mdns
```

## Capabilities

| Capability | Status | Notes |
| --- | --- | --- |
| Live video | Yes | H.264, up to 1080p |
| Audio | Yes | Starts muted |
| Pan and tilt | Yes | Short steps, each with an automatic stop |
| Snapshot | Yes | Full picture, ignores zoom |
| Digital zoom | Yes | 1–3× in the browser; no optical zoom |
| Manual and motion recording | Yes | Saved on the server; motion is off by default |
| Auto tracking, person detection | Tapo app only | The camera does it by itself |
| Camera microSD history | Not yet | See [To do](#to-do) |
| Two-way talk | No | |

## Security

- Keep the console on your local network or VPN. It listens on this machine only until you [change that](docs/setup.md).
- Never commit or share camera, router or TP-Link passwords. Local credentials stay in ignored private files.

## Documentation

- **Use:** [settings](docs/settings.md), [live view](docs/live-camera.md), [recording and motion](docs/recordings-events.md), [camera internet access](docs/camera-firewall.md)
- **Install:** [setup and development](docs/setup.md), [router quick start](docs/ESP32_CAMERA_QUICKSTART.md), [router address changes](docs/dynamic-router.md), [recovery](docs/camera-recovery.md)
- **Background:** [camera research](docs/camera-capabilities.md), [architecture](docs/architecture.md), [original plan](docs/implementation-plan.md), [test log](docs/validation.md)
