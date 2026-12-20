# Settings and environment configuration

## Camera & router connections

Open **Settings → Camera & router connections**. Configure the NAT router origin,
the camera's AP-side IPv4 address, and the router administrator password. Router
changes apply immediately. Existing HTTP login support posts `login_password`
to the router and keeps its session cookies on the server; passwords never go
in router URLs. Replacing/clearing the password discards old login cookies but
keeps any temporary restoration deadline and saved firewall policy.
Replacement credentials are verified with read-only router requests before saving
or discarding the working client. An unreachable router or failed login rejects
the replacement; existing restoration plans and credentials remain in place.

**Open router firewall** opens the configured router transport's `/firewall` page
in a separate browser tab. When the dynamic watcher is enabled, this uses its
hostname rather than the old saved numeric origin; otherwise it uses the last
successfully loaded/saved origin. It never uses unsaved form edits or includes
credentials. Your browser needs direct LAN/VPN access; the router may require
its own login. External edits can cause managed-policy drift; this link does
not proxy the router or relax firewall checks.

`dns-sd -L esp32-nat-router _http._tcp` advertising port 80 corresponds to
`http://esp32-nat-router.local`. Prefer the router's **reserved LAN IPv4 address**
in Docker: host mDNS discovery does not mean containers can resolve `.local`.
For DHCP changes, use the [host-side dynamic router watcher](dynamic-router.md).
It refreshes matching API/media hostname mappings together and shows current
observations in Settings, without changing saved credentials or firewall identity.
A bare `.local` URL alone is not sufficient inside Docker.

With monitoring enabled, the read-only **Router URL** field displays the hostname
transport (for example `http://esp32-nat-router.local`). The old numeric URL is
kept under **Saved firewall restoration identity**, not presented as the current
address or replaced in saved configuration. This preserves existing locks,
snapshots and restoration plans; the discovery panel shows the actual active and
observed IPs and freshness. If monitoring is not enabled, Settings explicitly
warns that the field is only a saved literal destination, not an mDNS observation,
and shows the one-time deployment-host enable command.

The camera IPv4 field is the camera's address behind the NAT router, not the
router uplink address. Saving connections never grants camera Internet access;
use the separate acknowledged firewall controls. Before changing/disabling the
router or camera IPv4, block and verify the current camera. Unknown/open policy
prevents switching destinations so its restoration worker cannot be abandoned.

Enter the existing **local Camera Account username/password** from the Tapo app,
not the Tapo cloud account or console login. This updates the console's saved
credentials; it does **not** create an account or change the camera's password.
RTSP endpoints are credential-free and end in `/stream1` or `/stream2`; ONVIF
endpoints are credential-free HTTP(S) URLs under `/onvif/`. Supply the actual
ESP32 forwarded ports. Audio conversion can be enabled for browser-compatible
AAC. An optional ONVIF events origin uses the same host/scheme as the ONVIF URL
and an explicitly mapped/restricted event port; blank uses the control origin.

Camera mode/endpoints/credentials/audio/event-origin changes are **saved but not
active** until API and media are recreated together:

```sh
docker compose up -d --force-recreate api media
```

The UI shows a restart-required notice. Stop recording before recreation; streams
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
| Demo/live mode, local account, RTSP/ONVIF URLs, audio conversion | `CAMERA_MODE`, `CAMERA_ACCOUNT_FILE`, legacy `CAMERA_CONFIG_REVISION` | Recreate API + media |
| ONVIF events origin | `ONVIF_EVENTS_ORIGIN` | Recreate API + media |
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
