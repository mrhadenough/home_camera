# Settings and environment configuration

## Overview

Open **Settings**. Configure the NAT router origin,
the camera's AP-side IPv4 address, and the router administrator password. Router
changes apply immediately. Existing HTTP login support posts `login_password`
to the router and keeps its session cookies on the server; passwords never go
in router URLs. Replacing/clearing the password discards old login cookies but
keeps any temporary restoration deadline and saved firewall policy.
Replacement credentials are verified with read-only router requests before saving
or discarding the working client. An unreachable router or failed login rejects
the replacement; existing restoration plans and credentials remain in place.

## Connect the camera

**Settings** shows one status line and, when something is needed, one form:

1. **Router address**: the ESP32's LAN address, or **Find it for me**. Not shown when the
   [host-side router watcher](dynamic-router.md) already follows the router.
2. **Router password**: the ESP32 administration password.
3. **Camera username/password**: the local **Camera Account** from the Tapo app
   (Camera Settings → Advanced Settings → Camera Account), not the Tapo cloud login.

**Connect camera** logs in to that router, reads its port mappings, finds the camera and
its video/movement/event ports, saves, and restarts the camera services itself. Video is
interrupted for a few seconds. Stop an active recording first; connecting is refused while
one is running. **More options** holds the camera IP (only needed when several cameras are
mapped) and sound conversion.

**Camera offline** means the router answered but its connected-client list does not include
the camera. Port mappings are static, so finding them never proved that a camera was there.
Check camera power and its Wi-Fi; changing passwords or firewall rules will not help.

Router search is started only by the button. It sends no credentials and covers at most two
private `/24` networks around an address the console already knows (the typed or saved router
address, the watcher's observation, or a numeric `APP_ORIGIN`). A new install opened through
`localhost` or a DNS name knows none of these, so type the address once.

Saved passwords are never sent to a new address: changing the router address requires the
router password again, and changed camera ports or addresses require the camera password.
Saving never grants camera Internet access. Before changing the router or camera, block and
verify the current camera's Internet access; an open or unknown policy refuses the change so
that a pending restoration cannot be abandoned.

With the watcher enabled, the saved numeric router URL remains the firewall-policy identity
while connections use the watched hostname. **Technical details** shows the addresses in use.

### How changes are applied

`APP_SELF_RESTART=1` (set in `compose.yaml`) lets the API exit cleanly after a camera change;
the Compose restart policy starts it again with the new settings. The API then asks a gateway
that is still running the previous camera to reload its configuration. If this does not finish,
or without a restart policy, apply the saved settings on the server:

```sh
make camera-apply
```

Stop recording before a manual recreation; streams
will disconnect and can be reconnected afterward. The API writes a matching
private gateway configuration before its health check succeeds; media waits for
that health check and reads only the dedicated gateway directory read-only.
Recreating only one service leaves the restart notice pending until the gateway
exposes the matching configuration-generation alias (also used for legacy/first-run
accounts). Live viewing and
recording use that generation-specific alias, never the previous camera stream.
After applying, reload Settings and verify playback/events yourself. Saving is not
proof of successful authentication and sends no camera movement commands.

Passwords are write-only. Empty UI password fields preserve the saved secret;
explicitly select **clear router password** only for a router without login.
Changing a credential destination host/scheme/port, including the events port, requires re-entering the
password, even if it is unchanged. Responses report only whether a password is
set; neither API errors nor the browser receive saved passwords. Mutations need
a session, exact Origin, CSRF, and the latest revision (`If-Match`); stale saves
return 412. Reload after a failed/uncertain save before editing again.

## Persistence and migration

Connection settings (including plaintext camera/router secrets needed for device
authentication) live in `.local/data/console.connections.json`, atomically written
mode `0600`. The generated `.local/data/gateway/go2rtc.yaml` is also `0600` in a
private `0700` directory and necessarily contains an authenticated RTSP source.
A private `.local/data/console.camera-key` (`0600`) makes first-run/legacy stream
generations stable without exposing a password-checkable fingerprint. It does
not replace device authentication or encrypt the other files. Back it up with
the private configuration if still using legacy CLI provisioning.
These are private, ignored server files, **not encrypted-at-rest vaults**. Keep
host access and backups restricted. No secret is written to `.env` or browser
storage. The media container cannot read the rest of the console data directory.

Existing `.env` and read-only secret files seed the initial Settings screen, so
upgrading requires no credential re-entry. Once connections have been saved,
that private document takes precedence, including after restarts. Legacy CLI
camera provisioning refuses to write an ignored secret revision at that point;
use Settings for subsequent changes. `make camera-discover` remains read-only
and uses the saved router/password only for its saved origin. Explicit CLI/env
router overrides never inherit credentials for another origin. Do not edit the
private document or run multiple API workers/controllers concurrently.

After upgrading this implementation, run `make up` once to rebuild web/API,
create the private gateway directory, and adopt the revised media mount and
health dependency. Subsequent camera-setting saves use the recreation command
above; subsequent feature-setting saves do not require recreation.

## What belongs where

| Settings UI | Environment/legacy seed | Apply |
| --- | --- | --- |
| NAT router origin, camera AP IPv4 | `ESP32_ROUTER_URL`, `CAMERA_IPV4` | Immediate; old policy must be blocked before identity changes |
| NAT router password | `ESP32_ROUTER_PASSWORD_FILE` | Immediate; no readback |
| Demo/live mode, local account, auto-detected RTSP/ONVIF endpoints, audio conversion | `CAMERA_MODE`, `CAMERA_ACCOUNT_FILE`, legacy `CAMERA_CONFIG_REVISION` | Recreate API + media |
| Auto-detected ONVIF events origin | `ONVIF_EVENTS_ORIGIN` | Recreate API + media |
| Recording/events/motion feature switches | `ONVIF_EVENTS_ENABLED`, `MOTION_RECORDING_ENABLED`; storage availability seeds recording | Immediate |
| Pan/tilt speed | `PTZ_VELOCITY` | Next bounded movement |
| Clip duration, storage budget/reserve, retention | `RECORDING_MAX_SECONDS`, `RECORDING_STORAGE_MAX_BYTES`, `RECORDING_MIN_FREE_BYTES`, `RECORDING_RETENTION_DAYS` | Immediate; stop active recording before limit changes |

Feature preferences remain in `.local/data/console.sqlite3`. Saved UI values win
over the corresponding legacy defaults. Old environment values must still be
syntactically valid at boot; remove obsolete overrides instead of leaving invalid
values behind.

The following intentionally stay **deployment-only**, not feature flags:

- `APP_ORIGIN`, `APP_ALLOW_INSECURE_HTTP`, `APP_DISABLE_AUTH`: trust boundaries,
  HTTPS/cookie policy, and whether a console password is required.
- `WEB_BIND`, `WEB_PORT`, `APP_UID`, `APP_GID`: listener and filesystem ownership.
- `APP_USERNAME`, `APP_PASSWORD_HASH_FILE`: separate console administrator account
  provisioning/reset, not the local Camera Account.
- `APP_DATABASE`, `RECORDING_DIRECTORY`, secret-file paths: private filesystem
  boundaries; the browser cannot submit paths.
- `MEDIA_GATEWAY_URL`, `FFMPEG_BINARY`: internal service/executable wiring, not
  arbitrary browser-configurable network targets or commands.
- `CAMERA_CONFIG_REVISION`: legacy CLI secret selection/Compose recreation token;
  it is not an operator feature switch and is unnecessary for UI-saved accounts.

Use HTTPS for credential entry. On explicitly allowed trusted-LAN HTTP, submitted
passwords and session cookies travel unencrypted. With `APP_DISABLE_AUTH=1`,
**anyone who can reach the console can replace device credentials and settings**;
Origin/CSRF checks do not substitute for authentication or network restrictions.
