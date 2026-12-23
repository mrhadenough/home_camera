# Camera offline / missing motion clips

## Diagnostic order (no movement or firewall changes)

1. Open the **web console**, not the go2rtc management UI. Settings names
   the problem; **Camera offline** means the camera has left the router's Wi-Fi, so
   power-cycle it first. The router's own pages open at its LAN address. A browser on another network needs LAN/VPN
   access. Do not expose the media/API containers through automatic reverse-proxy
   discovery; publish only the web edge.
2. On the deployment host collect service state and safe API logs before rebooting:

   ```sh
   docker compose ps
   docker compose logs --since 2h --tail=200 api
   ip -brief address
   ip route
   make camera-discover
   ```

   Health `ok` means the API is running, **not** that the camera is reachable.
   Do not share private account/gateway configuration or cookies in diagnostics.
3. If the saved ESP32 management address is unreachable, check **ESP32 power,
   uplink Wi-Fi and the main router's DHCP leases**, independently of camera power.
   Rebooting the camera cannot restore an unavailable NAT router. Check the router
   station MAC, not the camera/AP MAC. An optional explicit candidate search is:

   ```sh
   python3 scripts/configure_camera.py --scan-network 192.168.1.0/24
   ```

   Use the deployment's actual private subnet. This searches only HTTP port 80 on
   a `/24` or smaller and does not send saved credentials. A negative result is
   not proof of device failure: filtering, another subnet or disabled management
   can hide it. Confirm any candidate by MAC/DHCP reservation before authorizing
   new credentials. Do not blindly transfer a saved password or rewrite firewall
   identity. Restoring the verified DHCP reservation is preferable to chasing IPs.
4. Once the router is reachable, check `/mappings`: the connected camera lease,
   its reservation, and STA/TCP forwards to **that camera**, not a stale lease.
   Standard targets are 554 (RTSP), 2020 (ONVIF) and 1024 (Tapo PullPoint).
   `make camera-discover` resolves custom external ports and probes them read-only.
5. Verify ordered ACLs against the server's actual LAN source address. Preserve
   the camera-wide Internet deny; local playback, ONVIF and events need only
   explicit service/return exceptions. Never fix local availability by clearing
   ACLs or granting camera Internet access. The console reports `unknown` when
   router/policy verification fails: a saved blocked intent is not current proof.
   See [the firewall guide](ESP32_CAMERA_SETUP.md).
6. In Settings verify **Recording**, **Motion history**, **Record on
   motion**, and the separately mapped event origin. Saved feature preferences
   override legacy environment values. Camera connection changes require coordinated
   API/media recreation; code changes also need image rebuilding:

   ```sh
   docker compose up -d --build --force-recreate api media web
   ```

   Stop active recording before recreation. Do not restart a known open temporary
   firewall window casually: startup/shutdown recovery can restore its block.
7. Refresh History. Confirm a fresh server-received motion event and **Listening
   for motion**, then trigger a fresh inactive→active transition and wait the clip
   duration plus finalization. A `started` trigger is not a ready file; check a
   ready **motion** clip and play it. Confirm one manual clip separately if needed.
   `Initialized` snapshots never arm a clip, and a busy recorder does not queue one.
   Camera-side detector/sensitivity/zones remain Tapo settings; the console's
   subscription switch does not enable the detector itself. History refresh is
   manual/on-entry, not continuous.
8. Leave the system idle for the suspected interval and repeat without power-cycling,
   recording router reachability, current source/lease addresses, API failure phase,
   subscription state and actual playback. Only that evidence can confirm an
   idle-time failure versus a network/router outage or browser suspension.

## Observed incident: 2026-12-20

Read-only checks reached the deployed live console via the homeserver at
`192.168.1.43`, using its configured web Host header. Container mDNS resolution
was unavailable. The configured ESP32 at `192.168.1.46` failed management,
RTSP/ONVIF/event-port connections and ping. An unauthenticated scan of
`192.168.1.0/24` found no ESP32 HTTP mappings/login candidate. The API reported
firewall access **unknown**, unavailable ONVIF discovery, and events not listening.
This locates the current failure at or before the ESP32 path; it does **not** prove
camera sleep, a DHCP change, a bad ACL, or an idle-time cause. Live rules and camera
lease could not be inspected while the router was unreachable.

Persisted data contained **606 events** (599 motion-state notifications), last
received December 18, and **one ready manual clip, no motion clips**. Events,
recording and motion were enabled; recorder storage/tools reported ready. This
proves earlier event reception, not end-to-end automatic capture. The supplied
`media` hostname served unauthenticated go2rtc management; use the `web` hostname
and exclude media from the deployment host's automatic reverse proxy.

Offline regressions reproduced missed motion after reconnect (stale active edge
and camera-clock timestamp reuse), initial worker arming race, hidden retained
history, and the player's unbounded post-playing stall/manual-only recovery.
Fixes and tests address those conditions, but they do not repair an offline ESP32.
Deployment-host rebuild, router recovery, physical motion-to-ready-clip acceptance,
and a supervised idle-time reproduction remain required. No live firewall,
credential, detector, motor or recording change was made during this investigation.


### Follow-up: router discovered at .42

The operator resolved `esp32-nat-router.local` to `192.168.1.42`. Its root page
responds as the ESP32 NAT Router; `/mappings` redirects to the protected login.
The scanner previously skipped that 303 response, so its negative result did not
exclude this router. It now recognizes the exact relative auth route read-only.
The address change is established; an idle-time camera-sleep cause is not. The
router reported zero AP clients during inspection, a separate connectivity condition
to verify. Use [dynamic router monitoring](dynamic-router.md) to track the trusted
name from the Linux deployment host and refresh API/media transport together.
