# Camera Internet access control

The optional **Settings → Camera internet access** card controls the camera's IPv4 firewall block on an ESP32 NAT Router (v2.5.0 page format). It is independent of [live video and ONVIF controls](live-camera.md); local RTSP/PTZ does not require opening camera Internet access. [Server recording and native event history](recordings-events.md) are controlled separately in Settings; events and automatic motion clips start off and never move the camera.

## Configure in Settings

Open **Settings**. Enter the ESP32 router origin (for example `http://ROUTER_RESERVED_IP`), camera AP-side IPv4, and router administrator password, then save. Router changes apply immediately without restarting. Empty password input preserves the saved secret; the explicit clear-password checkbox removes authentication only for routers that do not require it. See [Settings persistence and environment migration](settings.md).
For DHCP changes, opt in once to [automatic host-side monitoring](dynamic-router.md); it updates the shared named transport for both camera and firewall without changing their saved policy identity. Otherwise use a reserved router IP. A `.local` URL alone is insufficient inside Docker; public DNS cannot provide mDNS discovery.

Legacy `.env` values `ESP32_ROUTER_URL` and `CAMERA_IPV4`, together with the private `.local/secrets/router_password` file, seed initial connection settings. Once connections are saved in the UI, the private `.local/data/console.connections.json` takes precedence. Do not edit the seed file expecting it to replace a UI-saved password. Password replacement invalidates old router cookies while retaining temporary-access restoration plans.

Router credentials are separate from both the console login and the Tapo Camera Account. The browser never receives them or the saved ACL snapshots. The router's own HTTP management connection is unencrypted; restrict administration to trusted hosts and networks.

The router origin and camera IPv4 must both be set or both left blank. Before changing/disabling an existing router/camera identity, block the current camera and verify its policy. The API rejects identity changes while access is allowed or unknown; changing only the password remains possible to repair failed authentication. Saving configuration never opens Internet access.

## Choose temporary or persistent access

Status refreshes automatically every 10 seconds while Settings is visible and online, and when you choose **Refresh status**. Reads never replay mutations or enable access. The API also checks observed firewall policy approximately every 10 seconds without any browser open, logs transitions to unknown/recovery, and independently retries existing temporary/interrupted restoration intents on its two-second worker loop. Unknown ACL drift is reported, not automatically rewritten. Status is a last-observed rule state, not a connectivity audit or proof that numeric-IP service restrictions still match after DHCP changes.

The card requires an explicit acknowledgement before enabling access because the camera can send telemetry and previously queued uploads immediately.

- **Temporary:** choose a duration (180 seconds by default). A server-side worker restores the block when due; closing the browser or signing out does not cancel it. A normal API shutdown or restart closes temporary windows early.
- **Persistent / until manually disabled:** access remains enabled across API restarts until **Block Internet now** is used. This is not a guarantee about how the router preserves rules across its own reboots.
- **Block Internet now:** restores the camera deny without removing other rules. It can also be attempted when status is unknown; inspect the router if verification fails.

The API requires the console session, the exact configured Origin, and the session's CSRF token for changes. Internet-access actions accept bounded actions/durations, never arbitrary rules or commands. The separate connection-settings endpoint accepts validated origins/addresses and write-only passwords with revision checks; a new credential destination requires explicit password re-entry.

## How rules are changed

The core is packaged in `backend/camera_console/router_firewall.py`, adapted from the supplied standalone `camera_firewall.py`. The standalone reference uses **on = protection enabled**, **off = Internet permitted**; the console labels the opposite concept explicitly as Internet access.

To permit access, the service requires exactly one terminal `to_ap` rule matching:

```text
IP  CAMERA_IP  *  any  *  Deny
```

It durably saves the complete observed policy and the desired mode/deadline before removing **only that rule**. It compares all four ACL tables before and after the operation, ignoring hit counters. Router requests are bounded and indexed deletes are never automatically retried after ambiguous transport failures. No ACL list is cleared, no broad allow is inserted, and existing RTSP/ONVIF allowances and router-service restrictions are preserved.

Private snapshots, intent records and per-router locks persist under `.local/data/firewall/`, alongside the database mount. Interrupted enables are restored conservatively, including an uncommitted persistent enable. Committed persistent modes survive restart. Do not delete the state files while access is allowed or switch the configured router/camera identity during an open window.

Do not edit router ACLs, run the standalone CLI, or operate another controller concurrently with the console. The service serializes its own requests and worker, but the firmware provides no atomic compare-and-delete transaction with other administrators; an external edit can still race an indexed deletion. On policy drift, the console reports unknown rather than overwriting whole ACL lists. A restore may put the camera deny back but still report drift because other rules differ.

## Service rules follow router address changes

SQLite does not control these live ACLs. When the router gets a new address (for
example from DHCP after a power cut) and named-router monitoring is current, the
API's background monitor moves the camera service rules to the new address by
itself, usually within 10 seconds. Nobody needs to approve or run anything. Settings
says the rules are being updated while this runs, and the API log records the move.

The automatic move uses the same guarded, journaled steps as the manual command
below and needs a blocked camera:

- **Blocked:** the rules move and the camera stays blocked.
- **Persistent access:** the camera is blocked, the rules move, then persistent
  access is turned back on. A private `*.reopen.json` file remembers this across
  restarts. Choosing **Block** or **Allow** yourself replaces it.
- **Temporary access:** the window is closed early so the rules can move.

If the move cannot start (for example the router does not answer), persistent access
is restored on the old rules and the monitor tries again after 5 minutes. An
interrupted move resumes from its journal on the next check. Unexpected rule changes
or an unknown layout stop the move without further writes; Settings then reports the
problem and the manual steps below apply.

### Manual migration

For the adopted three-service layout (TCP 8554, 2020, 1024), you can still review and
apply a move by hand. Run it from the deployment checkout using the same persisted
data directory, and do not run it while the API is moving the same rules:

For the adopted three-service layout (TCP 8554, 2020, 1024), review the exact diff
from the deployment checkout using the same persisted data directory:

```sh
make firewall-check FROM=192.168.1.46 TO=192.168.1.42
# Only after review/adoption, repeat with the printed approval digest:
make firewall-check FROM=192.168.1.46 TO=192.168.1.42 FIREWALL_ARGS="--approve DIGEST"
```

It runs in Docker and says **Nothing to do** if no rule uses the old address.

### When the server's address changes

The service rules also name the machines allowed to reach the camera. If the console
server gets a new address, move its rules (the three service allows and the three
camera return allows) the same way, naming the router's current address:

```sh
make firewall-client FROM=192.168.1.43 TO=192.168.1.100 ROUTER=192.168.1.35
# After review, repeat with FIREWALL_ARGS="--approve DIGEST"
```

Only the named client changes; other allowed clients keep their rules. The ESP32
holds at most 16 rules per list, so the old return allows are removed before the new
ones are added; the camera Internet deny stays in place throughout. Reserve the
server's address in the main router's DHCP to avoid this.

`--to-ip` (`TO`) explicitly authorizes sending saved router credentials to that management
address. This standalone administrative command never launches the configured app,
changes saved credentials/URLs, or reads/writes SQLite. `--data-dir` must point to
the **same physical volume** used by the API, so their existing router lock is shared.
Do not use the uncoordinated root-level reference CLI concurrently.

Application requires the saved policy to match all four live ACL tables, a blocked
camera, no outstanding access window, complete allow-then-deny service groups,
and matching return exceptions. Wildcard/subnet overlaps or unrelated suffix rules
require manual review. Approval binds the complete policy, snapshot and access
intent; it is not a reusable permission for different rules or a different address.

The append/delete-only firmware is handled by appending three target service guards
and verifying capacity/readback **before any deletion**. Only the adopted ingress
suffix is replaced behind those guards; guards are removed only once all replacement
allows and denies are verified. No camera-side rule or other ACL is written. Authorized
clients briefly lose service access. External administrators can still race an indexed
delete because firmware has no atomic compare-and-swap; coordinate all other writers.

A private `*.rules.migration.json` journal is fsynced before mutations and at every
verified step. Any mismatch/failure stops further writes; it never clears a list,
replays an unverified request, or guesses a rollback. The API resumes only from an
exact known intermediate state. Inspect the router/journal,
then explicitly use the **original** arguments/digest plus `--resume` to continue
from an exact known intermediate state. If management moved again, `--connect-ip`
with `--resume` separately authorizes that new transport; the original approved
ACL target is unchanged and needs a subsequent migration to the current address.

On completion, both active `before` and `off` restoration policies contain only the
new service destinations; their router identity/lock key and access intent remain
unchanged. Historical pre-migration PTZ/event rollback records must be marked
superseded and archived, never replayed over the new policy. The journal's original
policy is historical evidence, not an instruction to restore old destinations.


## Verification and limitations

- Status describes **observed IPv4 rule state**, not an Internet reachability test or a complete security audit. An earlier broad allow, an incorrect camera reservation, address spoofing, or IPv6 can defeat the intended boundary.
- Loss of API power/process, router connectivity, or a full/unwritable state volume can delay restoration. The worker retries while running and recovers temporary/interrupted windows on restart; there is no router-side expiry or hard safety guarantee. Check the router manually if restoration is unknown or overdue.
- Persistent access permits uploads indefinitely. Prefer temporary access when provisioning or using the vendor app.
- Keep the console private and authenticated. If using the explicit LAN HTTP exception, console credentials and session cookies also travel unencrypted.
- Compose gives API (firewall/ONVIF) and media (RTSP) egress-capable Docker connectivity. The web service stays on the internal control network; no API/router/gateway management port is published. This network is not an IP allowlist—use the host/network firewall to constrain egress if required.

## Checks performed

The router page and camera terminal deny were inspected read-only. Tests use an in-memory fake router and synthetic HTML; no live enable/disable was performed. Verify an intentional temporary window and subsequent restoration on your deployment host before relying on the control.
