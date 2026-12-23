# Dynamic ESP32 address monitoring

Use `esp32-nat-router.local` as an explicitly trusted **transport name**, not a
manually maintained IP. The deployment-host watcher resolves it every 10 seconds,
confirms a changed address twice, and refreshes **both API and media** together.
This works around Docker's missing multicast/NSS resolution, including go2rtc's
Go resolver. No discovery container, host networking, Docker socket mount, camera
credential copy, or public DNS service is added.

## Enable on the Linux deployment host

Run as the regular deployment user with Docker Compose access, in this project.
Do not run the watcher inside the API container or on a Mac controlling a remote
Docker host: discovery must happen on the router's LAN.

1. Verify native host mDNS resolution:

   ```sh
   getent ahostsv4 esp32-nat-router.local
   # Or:
   avahi-resolve-host-name -4 esp32-nat-router.local
   ```

   On Debian/Ubuntu, install/configure `avahi-daemon`, `avahi-utils` and
   `libnss-mdns` if needed. The resolver calls have bounded timeouts. The watcher
   rejects multiple addresses, malformed answers, non-RFC1918 addresses and names
   outside the explicitly selected single-label `.local` name. mDNS normally does
   not traverse Tailscale or routed subnets. A browser reaching the web console at
   its Tailscale address does not give a container LAN multicast resolution.
2. Rebuild the updated application once, then inspect discovery without changing
   anything:

   ```sh
   make up
   python3 scripts/watch_router.py --hostname esp32-nat-router.local --once
   ```

3. If this is the intended device name on a trusted LAN, enable continuous routing:

   ```sh
   python3 scripts/watch_router.py --hostname esp32-nat-router.local --apply --trust-mdns
   ```

   **This is authorization to send this router/camera's traffic to the device
   advertising that name. mDNS is unauthenticated, not device identity proof.**
   Secure the LAN; DHCP reservations remain useful defense in depth. The watcher
   never reads passwords or changes saved connection values or ACLs. Docker access
   is privileged host access; this is a trusted host-administrator tool.

The watcher writes a private Compose override at
`.local/router-discovery/compose.json`. Its `extra_hosts` entries are identical for
API and media; API also receives `ROUTER_MDNS_HOSTNAME` and `ROUTER_MDNS_IPV4`.
The old consumers are stopped before applying a changed mapping. A pending override
is promoted only after Compose succeeds; failures are reported and retried, not
reported as successful cutovers. This briefly interrupts video and active clips;
recordings are finalized/interrupted honestly, not automatically restarted. No
movement or manual recording-start request is replayed.

`make up` and `make stop` automatically include the applied override. For manual
Compose operations **always include it**, otherwise you can undo named routing:

```sh
docker compose -f compose.yaml -f .local/router-discovery/compose.json logs --tail=100 api
```

A one-shot `--once` is primarily a read-only diagnostic; it is not continuous
monitoring. Keep the applying watcher running, preferably under systemd below.

`make camera-discover` (`scripts/configure_camera.py --discover-only`) also honors
an **existing applied override**, but only when the selected router origin matches
the saved Settings origin (or `.env` origin without Settings). It validates the
override and watcher freshness, then uses the current validated IPv4 directly for
mapping requests and RTSP/ONVIF/event probes; host mDNS/`extra_hosts` is not needed.
Output distinguishes the saved policy identity from the effective current router
and camera endpoints. Stale, unavailable, mismatched or invalid monitoring fails
closed: there is no fallback to the old saved IP. Files and saved identities remain
unchanged. A different CLI/environment origin receives neither this transport nor
saved router credentials; `--scan-network` remains an unauthenticated candidate
scan and never uses the override to authorize a discovered address.

## Monitor in Settings

After deployment/enabling, **Settings** shows:

- trusted hostname, active container IP, observed host IP, last check/change;
- pending, unavailable/stale and application-error states;
- **Open router firewall**, targeting the hostname rather than a stale literal IP.

The monitor refreshes only its local state endpoint every 10 seconds while visible;
it does not overwrite form drafts, poll camera actions or mutate firewall rules.
The API route is `GET /api/router-network` and requires the console session.
Host observations are in private `.local/data/router-discovery.json`; raw resolver
and Docker stderr are never returned or printed.

A saved literal router URL can remain visible as **policy identity**. Named routing
changes its transport only; it retains the exact snapshot/lock keys and restoration
plans rather than silently abandoning an old access window. RTSP, ONVIF and events
whose configured host matches that saved router host use the named transport at
runtime, retaining their individual ports and paths. Other configured destinations
are deliberately not redirected. Pending camera credentials/endpoints are not
activated by a routing change. While enabled, changing router identity is locked;
router password replacement remains available and is verified through the named
transport. **Do not re-enter passwords in chat.**

The API publishes a secret-free `camera-settings-state.json` marker. The watcher
checks it before **and after** stopping consumers; pending or unknown camera
settings pause automatic cutover rather than implicitly applying new credentials.
Apply intended pending settings explicitly with `make camera-apply` (stop active
recording first), then let the watcher retry. This command retains any dynamic
Compose override while force-recreating both consumers. A save racing with
shutdown cannot bypass the second check. If this race pauses after stop, an explicit
operator start is required; the watcher does not guess whether to apply the draft.
The marker also remains pending after an API-only restart until the gateway
exposes the matching camera generation; a crash/restart cannot silently authorize
new camera settings for a later transport-only cutover.


On loss/ambiguity, state is immediately unavailable. After 60 seconds without a
valid observation, the watcher stops API/media rather than indefinitely routing to
a stale address. The API independently checks observation freshness before router
and ONVIF requests or starting capture, closes relays and interrupts active capture
if freshness expires. Existing restoration intent is retained for retry after
rediscovery. Once rediscovered, the pair starts once, even if the IP is unchanged.
Use `--interval` and `--stale-after` deliberately; the latter is bounded to one hour.

## Run continuously with a user service

`make up` starts the service and `make stop` stops it (`make down` is the same as
`make stop`). Nothing else is needed. To see its log:

```sh
journalctl --user -u camera-router-watch.service -f
```

The first time, `make up` installs the service only if `esp32-nat-router.local`
leads to the router saved in Settings, so a new or demo installation is left alone.
From then on the name is trusted, also after the address changes. Use
`make up MONITOR_ARGS="--hostname your-router.local"` for another name (and the same
option with `make stop`). A problem with the service is shown as a warning; it does
not stop `make up`.

The installer checks Linux/regular-user execution, the systemd user manager, Docker
Compose and resolver tools, then creates a private user unit, reloads systemd,
enables it now and checks that it is active. The watcher restarts on failure and
retries unavailable mDNS/Docker itself; install success is **not** proof of a ready
camera or verified ACLs. It reads only the router address from the saved
settings, not the passwords, and never installs packages, changes ACLs, grants privileges, or modifies lingering. Paths with symlinks,
spaces or systemd expansion characters are deliberately unsupported. Exact reruns
are idempotent; another project's unit, manual example unit or service drop-ins
are rejected rather than overwritten. Resolve those conflicts explicitly.

For operation after logout and startup **before the first login after reboot**,
the deployment user's systemd manager must be allowed to linger. The installer
checks `Linger` and warns if it cannot confirm it. Ask the host administrator to
configure that policy; merely enabling a user unit is not a boot guarantee.
Docker and native mDNS must also be available on this same host/LAN. An explicit
host-admin setup may instead use `infra/router-watch.service.example`.

Only one applying watcher can own the project lock. Monitoring without `--apply`
is read-only and makes no files or Docker calls. Stopping the watcher intentionally
will eventually make named transport unavailable; do not run `make stop`
during a temporary firewall window. `make stop` stops the watcher before the
containers, so it cannot start them again.

## Automatic camera and firewall recovery

Once deployed, these API-owned checks do not need an open browser:

- Cached, read-only ONVIF camera discovery every 30 seconds; Stop uncertainty and
  command safety locks are never cleared by monitoring.
- Enabled event initialization retries every 30 seconds after storage/startup
  failures. Network subscription failures already reconnect with bounded backoff;
  successful pulls replenish it. Disabled or stopped consumers are not restarted.
- Observed firewall health checks approximately every 10 seconds, with safe logs
  on unknown/recovery transitions. Existing temporary/interrupted restoration
  intents keep retrying on the two-second restoration loop after outages. Unknown
  external ACL drift is never treated as authority to replace rules.

While visible and online, Settings checks firewall status every 10 seconds. Live
camera diagnostics use fast recovery followed by 30-second checks; video retries
at 1/2/4 seconds and then every 30 seconds through longer outages. Hidden/offline
pages suspend recovery, and terminal authorization/origin/codec errors or a
user-paused video are not overridden. No movement or manual-recording command
is replayed. Secrets, pending camera settings and new device identities remain
explicit administrator choices; this does not provision missing NAT mappings,
repair camera Wi-Fi, or migrate IP-specific ACLs.

## Important: routing does not repair ACLs or Wi-Fi

Rules addressed to the old numeric ESP32 uplink IP can stop matching after DHCP
changes. On this firmware unmatched traffic is allowed, so stale **ingress denies**
can be ineffective even when a camera-wide Internet deny remains present. Review
all RTSP/ONVIF/event service allows and denies against the new uplink address (or
a deliberately reviewed IP-independent equivalent), and preserve the camera-wide
Internet deny, rule ordering and managed snapshots. **The watcher never broadens,
clears or automatically rewrites those rules.** A current transport is not a policy
audit. Router authentication, mappings, camera reservation and camera Wi-Fi still
must work; a router reporting zero AP clients cannot route to a disconnected camera.

The API's firewall observer now proposes stale service-destination migrations on
fresh named transport, including after a restart or a second DHCP change. It never
applies them automatically. Review/adopt the exact policy and explicitly authorize
[guarded service migration](camera-firewall.md#explicit-service-destination-migration-after-dhcp-changes);
unknown layouts/overlaps remain manual work. Deploy the rebuilt API for these new
proposals; the host watcher's transport-only behavior is unchanged.

For the reported `.46 → .42` change, the protected `/mappings` page returned a
303 redirect to its login page. Candidate discovery now recognizes that exact
relative login route without sending credentials or following arbitrary redirects.
The negative earlier scan was not proof that no ESP32 was present.

## Run without it

To use a fixed address, or to change the router address in Settings, first review
the live firewall and any outstanding restoration plans. Then run:

```sh
make up MONITOR=off
```

This stops the service and ignores the address it had applied; saved settings and
restoration records are kept. Save the router's current address in **Settings**: the
old literal IP does not become valid again by itself. Keep adding `MONITOR=off` to
`make` commands for as long as you want to run without the service. Never delete
policy snapshots or access plans to bypass a failed check.
