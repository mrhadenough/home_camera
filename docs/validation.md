# Validation status

## Scope

The operator confirms live video, microphone audio, manual video/audio recording, and working pan/tilt; 100% movement speed eliminated the noise on this camera and is now the default. Events and automatic motion clips remain default-off for new installations. Passwordless login remains an explicit deployment opt-in and does not disable camera authentication. Earlier offline-only notes below describe their historical test phases, not the latest authorized event-port investigation.

## Authorized live service-ACL migration: .46 → .42

Offline backend verification: **908 passed, 3 skipped**. New regressions cover exact
changes/unchanged ACLs at every intermediate step, staged-deny enforcement, stale
approval, incomplete groups and wildcard/CIDR overlaps, open-window refusal,
capacity/no-op failures, lock contention, unexpected drift, ambiguous requests,
fresh-instance resumption, journal/snapshot write failures, secret-free CLI output,
and proposal-only monitoring across repeated address changes.

With explicit operator authorization, authenticated live readback matched the saved
blocked policy. Exactly **ten `to_esp` service destinations** moved from
`192.168.1.46` to `192.168.1.42`, preserving the existing RTSP/ONVIF clients
(`.43`, `.49`, `.39`), event client (`.43`), all ports/actions/order, the prefix
monitor rule and all other ACLs. The existing per-router lock covered all 26
append/delete steps and snapshot commitment; each step was read back. Temporary
service denies guarded replacement; the camera Internet deny was never removed.
Final independent readback matched the exact approved policy, and the deployed
API reported **blocked**, with no restoration deadline.

Both active restoration policies were reconciled without changing identity keys
or the blocked access intent. Three obsolete PTZ/event rollback records were
archived privately and replaced by non-restorable superseded markers. Existing
TCP mappings remain 8554 → 554, 2020 → 2020, 1024 → 1024. No SQLite, credentials,
Wi-Fi provisioning, camera movement, or Internet-access mode changes were made.

**Camera connectivity is still unresolved:** the live router reports **zero AP
clients**. The camera must rejoin its ESP32 Wi-Fi before stream/control/event
acceptance is possible. Future automatic proposal code is implemented and tested
but requires deployment of the rebuilt API; this environment has no Docker command
or socket to perform that rebuild. The live ACL repair does not depend on it.


## Safe unattended recovery

Offline verification: **679 backend tests passed, 3 optional tests skipped; 388 frontend tests passed; TypeScript and production build passed.** Coverage includes private/idempotent user-service installation, explicit mDNS trust, prerequisite failures, conflicting units/symlinks and safe disable; browser-independent camera/event recovery and shutdown; event startup retry without duplicate consumers or reviving cancelled workers; periodic firewall health observation with unchanged ACLs/restoration records; long-outage video recovery, diagnostics-only failures preserving playback/PTZ safety, initial network/HTTP recovery, hidden/offline suspension, and no mutation replay. Settings now displays the named router transport instead of the old saved IP when monitoring is enabled, preserves the policy URL on save, and explicitly warns when automatic routing is disabled.

This change does not install a service on this execution host or contact/mutate a real camera/router. Systemd boot/logout behavior (including administrator-approved lingering), native mDNS and real Docker cutover remain deployment-host acceptance checks. Enable the service once using the documented explicit trust command after deploying the updated API/web; verify Settings and the service journal. Unknown ACL drift, missing mappings, camera Wi-Fi and new credentials still need deliberate administration.


## Dynamic router transport and host monitoring

The operator identified the ESP32 at `192.168.1.42` via `esp32-nat-router.local`. Read-only HTTP confirms the NAT-router root, a protected mappings-page redirect, and zero AP clients at inspection. The console is reachable through `100.127.161.1` with its configured web Host header; the inspected saved API configuration still reported `.46` endpoints and no router administrator password, so the claimed settings update was not yet present there. No password guess or live policy mutation was made.

The new opt-in host watcher supplies identical hostname mappings to API/go2rtc and recreates both consumers on a confirmed change. Saved firewall identity/locks/plans are retained; stale or mismatched observations gate router/ONVIF credentials, playback and capture. A secret-free marker checked before and after stop prevents transport-only cutovers from activating pending camera credentials, including save-versus-stop races. Pending/application failures are visible in Settings; direct firewall navigation uses the trusted name. Protected-router scanning now recognizes only the exact relative auth redirect; the earlier negative scan was not proof of device absence. See [dynamic router setup and safety constraints](dynamic-router.md).

Full offline tests passed (636 backend, 3 skipped; 379 frontend; build passed), including resolver rejection, old/new mapping ordering, failed-up marker preservation/retry, same-IP recovery, expiry and single-writer locks, no stale credential requests/capture, pending-settings guards, failed-rollback and API-only-restart races, and unchanged policy paths. Host mDNS, Docker cutover, systemd user-service startup, actual ACLs, camera Wi-Fi and real motion clips remain deployment acceptance items. `--once` in this container correctly reports missing native mDNS and performs no writes; a read-only probe recognizes `.42` as a login-required ESP32.


## Offline/reboot investigation and recovery

**498 backend tests passed, 3 skipped; 369 frontend tests passed; TypeScript and production build passed.** Regressions cover post-playing stalls and hidden-tab recovery, finite video-only retries with sustained-playback reset, no command replay, motion edge/clock-reset recovery across subscriptions, first-worker arming, legacy history migration, recorder-history failure reporting, safe saved-router firewall navigation, and explicit credential-free bounded LAN candidate discovery. Slow-header/body loopback tests verify the scanner's absolute request deadline. A fake-event/worker API integration verifies motion notification → ready motion clip → authenticated file retrieval; this is not physical-camera acceptance.

Read-only production checks on 2026-12-20 reached the live API through the homeserver. The configured ESP32 at `192.168.1.46` remained unreachable on management/RTSP/ONVIF/event ports. Its firewall state is **unknown**; motion is enabled but not listening, while recording storage/tools report ready. The LAN scan found no ESP32 HTTP candidate. Persisted history has 606 notifications (599 motion states), but only one manual clip and no motion clips. An idle-time cause, live rules, current camera lease, and real motion-to-clip operation remain **unverified**. No live firewall/detector/motor/recording changes were made. See [diagnostic evidence and recovery order](camera-recovery.md).

Docker/deployment-host access is unavailable in this execution environment. Rebuild API/media/web on that host to load these fixes and the **Open router firewall** link; recover/verify the ESP32 first, then perform a supervised fresh motion and idle-time test. The supplied media hostname exposes go2rtc directly through the host proxy; exclude media from automatic reverse-proxy discovery and use the web console instead.


## Private device settings and environment migration

**465 backend tests passed, 3 skipped; 330 frontend tests passed; TypeScript and production build passed.** New offline coverage includes write-only router/local Camera Account credentials, private atomic persistence and legacy precedence, session/Origin/CSRF/revision checks, explicit destination/password authorization including the event port, verified replacement router authentication without losing temporary restoration, and blocked-policy guards before changing firewall identity. Random persisted (or private keyed legacy) configuration aliases bind both live viewing and recording to the current camera; API-only recreation cannot consume old footage and keeps the restart notice pending until matching media is loaded. UI tests cover secret preserve/replace/clear, failed-save reload, aborts, double submits and stable drafts.

No production service, camera, router, motor command or firewall mutation was used for this implementation's verification. Docker/nginx are unavailable here; the revised dedicated read-only gateway mount, API/media startup ordering, container mDNS resolution and real password-protected router login still need acceptance on the deployment host. Run `make up` once to deploy this version; later camera settings require `docker compose up -d --force-recreate api media`. See [Settings and environment configuration](settings.md). The optional external-binary synthetic media cases remain skipped in this run.


## Motion event delivery investigation

The operator enabled both event subscriptions and motion recording, but no clip appeared after a hand wave. Saved preferences confirmed both flags were armed, and persisted event history was empty. Live, non-movement diagnostics reproduced two compatibility failures: the C200C returns a root subscription path `/event-1024_1024` rejected by the former `/onvif/`-only validator, and advertises a separate event listener on TCP1024 rather than control TCP2020. Sending pulls through 2020 timed out.

The client now accepts only the narrowly bounded Tapo root subscription form and uses an explicitly configured, independent same-host/scheme subscription origin. It never trusts advertised authorities or changes motor transport bounds. After explicit operator approval, a server-only ESP32 TCP1024 mapping and ordered ACL exceptions were installed with a private durable journal; the camera Internet deny and existing RTSP/2020 policy remain in place. Managed firewall snapshots and `.env` were updated. Actual creation, three empty polls, renewal and unsubscribe succeeded through the protected route. No movement, detector-setting or firmware command was sent. **Deployment recreation and a fresh physical motion-to-ready-clip retest remain required.**

Offline verification after these fixes: **402 backend tests passed, 3 skipped; 239 frontend tests passed; TypeScript and production build passed.** Regressions cover root-path restrictions, fixed configured subscription origins, separate renewal/pull/cleanup routing, safe diagnostics, velocity defaults and existing motion recording behavior.


## Compact mobile controls

A six-icon Live toolbar now reveals one control panel at a time outside the video. Pan/tilt opens explicitly, with a central Stop and preserved pending/uncertain locks even after hiding or switching panels and failed camera-refresh/recovery cycles. New keyboard/focus tests cover Escape, close, panel exclusivity, repeat keys and no movement from panel navigation. **256 frontend tests pass; TypeScript and production build pass.**

Mocked Chromium screenshots and geometry checks passed at **320×568, 390×844, 844×390 and 1280×900**, including passwordless-mode warnings. PTZ buttons were visible without page scrolling; recording, zoom and More panels fit without obscuring the video or introducing horizontal overflow. Short landscape and desktop layouts dock controls beside the preview. Preview footage and all browser API/stream responses were synthetic; no hardware commands were issued by these UI checks. Actual iOS/Safari playback and touch acceptance remain required after rebuild/reload.


## Runtime settings and minimal UI

Offline checks: **338 backend tests passed, 3 skipped; 239 frontend tests passed; TypeScript and production build passed.** The skipped tests require optional media binaries/pipeline prerequisites. New coverage checks persistent switches, immediate consumer start/stop/restart, recording disarm, active-clip policy guards, validation/session/Origin/CSRF, stale revision rejection, lost-save response reconciliation, event initialization recovery, and bounded PTZ discovery recovery without automatic motion. The compact navigation retains all implemented controls; diagnostics and help expand on demand. No production service or camera was started for these checks. Real browser visual acceptance and real-device behavior remain to be verified.


## Current live-media checks

- **Backend: 314 tests passed with all three optional media/recording cases enabled.** Includes the 440 ms delayed-connection reproduction, Digest reuse/nonce counts and guarded retry cancellation, Stop concurrency/latch recovery, strict velocity/config validation, recording state races, idempotency, disk/worker failure, safe file descriptors/Range responses, symlink rejection, retention/reconciliation, native subscription/renewal/backoff/cleanup, event normalization, duplicate coalescing and bounded persistence. Default runs skip the three external-binary cases. Independent review identified late-Stop/early-EOF promotion and cleanup after rejected leases; both now have fixes and regression tests.
- **Frontend: 225 tests passed; TypeScript and production build passed.** Adds manual capture/status/storage, safe ID contracts, filtered ready-history playback/download, accessible confirmed deletion, session expiry, native event health/history and CSP-compatible browser-only zoom. Commands never automatically replay after an ambiguous failure. New controls have not yet been exercised in a real browser/production deployment.
- **Current real synthetic pipeline checks passed** on loopback using go2rtc 1.10.0 and FFmpeg/FFprobe n8.1.4-24-ge1b5b997de-20261215. Native AAC and G.711-to-AAC streams were viewed through the authenticated relay, captured through the fixed gateway MP4 endpoint, finalized/downloaded through authenticated API routes and decoded with both H.264 and AAC tracks. A separate finite synthetic HTTP fixture verified the media-time recording cap. Test binaries were downloaded to `/tmp` and SHA256-checked against their public GitHub release metadata; they are not production dependencies committed here.
- **Earlier browser checks are historical:** go2rtc 1.10.0, FFmpeg 7.0.2 and Google Chrome 159 passed synthetic video/audio, mute, snapshot, Settings and logout under production CSP. This was the built UI served by the API, not Docker/nginx/Caddy; that browser test was not rerun for the new controls.
- **Earlier runtime Python audit passed:** the Python runtime dependency lock is unchanged. This does not scan this code or the new Debian FFmpeg/OS packages; built-image vulnerability scanning remains required.
- **Compose 5.8.1 configuration validation passed** using the public example environment, both default and explicit live/recording/events/velocity interpolation. No private configuration was changed and no service was launched. Docker Engine is not installed here; image builds, the new OS-package layer, nginx/Caddy startup and target hardware acceptance remain open.

## Earlier discovery-only camera check (read-only)

- `make camera-discover` successfully read `http://192.168.1.46/mappings`, selected the C200C at `192.168.4.2`, and resolved the existing STA TCP `8554 -> camera:554` mapping automatically.
- Real RTSP OPTIONS returned `200`; DESCRIBE returned `401 Unauthorized` with the TP-Link camera authentication challenge. The route reaches a protected camera RTSP service, but **this is not authenticated video/audio playback**.
- The active/default private Camera Account file contained no configured account. No camera credentials were guessed or sent. The remaining stream-access prerequisite is one-time private Camera Account authorization via `make camera-connect`.
- TCP 2020 refused connections and the router had no STA TCP mapping to camera port 2020. Disabling ACLs does not create that mapping. No ONVIF capability or motion test was possible.
- `/firewall` was accessible and inspected only. No router mappings, firewall rules or motor settings were changed; firewall adjustments remain deferred until authenticated camera playback is verified.
- Docker is unavailable in this execution environment, so starting/recreating the production console must be done on the deployment host. Frontend/backend tests and build were rerun here; the earlier optional synthetic pipeline/browser runs were not rerun in this discovery change.

## Earlier PTZ connection repair and read-only hardware checks

- After the operator reported visible video, installed STA TCP `192.168.1.46:2020 -> 192.168.4.2:2020`. Added ingress allows for the existing RTSP clients (`192.168.1.43`, `.49`, `.39`) and a port-2020 deny for everyone else **before** exposing the mapping; added corresponding camera-return allows. Existing rules were preserved; no outbound Internet-policy change or public WAN forwarding was performed. Every ACL and mapping write was read back and checked, with a private before-change snapshot in `.local/data/ptz-network/`.
- The saved managed Internet-access policy exactly matched the pre-PTZ rules. Backed it up and extended both its blocked/allowed snapshots by precisely the seven new PTZ rules under the existing router-state lock; retained the persistent-access intent unchanged. `CameraFirewall.status()` verifies `allowed / persistent`, so the new control rules do not break the existing toggle's exact-policy checks.
- Authenticated read-only ONVIF discovery identified **Tapo C200C / hardware 5.0 / firmware 1.5.7 Build 260918 Rel.63858n**. It advertises continuous velocity −1…1 and timeout range **PT1S–PT600S**. Fixed the old exact-250-ms capability gate: the camera now gets a supported one-second fallback while the local step/watchdog remains 250 ms.
- Saved the verified ONVIF endpoint in a new private paired secret revision, preserving the existing RTSP account. The actual `LiveCamera.status()` adapter path reports **PTZ supported** after authenticated discovery. No movement or Stop commands were sent; physical operation is not yet validated.
- Backend 206 tests and frontend 157 tests pass; TypeScript, production build and diff checks pass. Docker remains unavailable here: on the deployment host run **`make up`**, then **Refresh camera**, and observe one directional click followed by Stop with the mechanism clear. Do not rerun credential setup.


## Actual movement debugging and passwordless mode

- On the operator's explicit instruction to debug movement, reproduced a real camera HTTP `500` for `ContinuousMove` with `PT1.000S`. The equivalent canonical `PT1S` returned `200`; this firmware-specific serialization issue was not detected by earlier read-only capability checks. A separate Stop acknowledgement exceeded the previous 500 ms transport budget. Canonical serialization and separate dispatch/acknowledgement deadlines address both failures without lengthening the requested 250 ms step or one-second camera fallback.
- Tested the actual camera through the corrected FastAPI app using a passwordless session and real Origin/CSRF handling (isolated temporary session database, no media or firewall mutations). Right pan: API `200 accepted`, camera-reported x `0.575410 -> 0.560514`. Up tilt: API `200 accepted`, y `0.116770 -> 0.145845`. Explicit Stop returned `200` after each. Post-Stop position was unchanged across later readings. These are real camera responses, not a simulator or an independent optical/mechanical measurement.
- The operator heard two high-pitched noises around the pan/tilt tests. Their cause was not independently identified. No more movement commands were sent afterward; remaining checks were offline tests/review/build.
- Added `APP_DISABLE_AUTH=1` console-password bypass, enabled in the private local `.env` as requested; committed defaults remain `0`, binding stays `127.0.0.1`. Camera credentials, session cookies, exact Origin, CSRF and WebSocket revocation remain required. Anyone able to reach the console can bootstrap access; Tailscale/proxy restrictions are external requirements. Auth-mode changes revoke old cookies. The UI warns and offers explicit reconnect after expiry or cross-tab CSRF mismatch.
- The existing deployed API on the homeserver still returned `405` for the newly added `POST /api/session`: it has **not loaded this code**. Run **`make up`** on that deployment host, then reload the browser. Docker is unavailable inside this execution environment; actual production-container replacement remains unverified. No new camera setup is needed.


## Earlier foundation/firewall checks

- **Backend: 31 tests passed**, including a fresh environment installed solely from the hash-locked test dependencies. Coverage includes private endpoints, exact Origin checks, CSRF-protected logout, login limits, session token hashing/rotation/expiry, persistence across app restart, revocation after password changes, secure HTTPS cookie flags, bounded chunked bodies, Unicode passwords, secret-free validation errors, demo capabilities and private setup file permissions/UID validation.
- **Startup/HTTP opt-in regression checks: 48 backend tests passed** in the existing test environment. Includes Make setup-before-start ordering/failure behavior, preservation of existing credentials/configuration, literal `APP_ALLOW_INSECURE_HTTP=1` opt-in, HTTP login/session/CSRF logout, unchanged Host/Origin checks and Secure HTTPS cookies with the opt-in both enabled and disabled. Docker startup and the homeserver Caddy route could not be exercised from this environment.
- **Firewall integration regression checks: 85 backend and 98 frontend tests passed**, with TypeScript checks and the frontend production build. Offline tests cover both access modes, durable intent/snapshot-before-delete, exact-policy verification, ambiguous delete recovery, expiry, early restoration on restart/shutdown, retries after failed restart recovery, persistent access across restart, concurrent enables, drift/corrupt state, session/Origin/CSRF/confirmation, secret non-disclosure and fail-closed UI refresh. The Settings card fetches on entry/manual refresh, not periodically; tests verify no background requests, fresh reads on re-entry and stable details during pending requests. The live router at its reserved IP was inspected read-only and the packaged adapter reported the camera deny present. No live firewall mutation was performed; new Compose network/secret wiring still needs target-host validation.
- **Frontend: 33 tests passed**, covering login failures/retry, disabled controls and explanations, no credential/token browser storage, navigation, unavailable versus empty history, resource retry, expired sessions, logout errors/CSRF and strict demo response validation. `npm ci`, TypeScript checks and the Vite production build passed. `npm audit` reported zero known vulnerabilities.
- **Real Chromium smoke passed** against the real FastAPI backend and Vite frontend: wrong and successful login, seven unknown capabilities, disabled recording/audio/PTZ/tracking/snapshot controls, History/Settings navigation, session persistence on page reload, successful logout and subsequent unauthorized camera access. No JavaScript page errors. Desktop 1440px and mobile 390px screenshots were inspected; mobile had no horizontal overflow. No simulated stream was used.
- **Original Compose scaffold validation** used standalone Docker Compose 5.8.1 before live media integration; the current configuration was revalidated as described above. No Docker Engine startup test was performed here.
- **Python audits:** both runtime and test dependency locks had no known vulnerabilities in the advisory database at implementation time.
- **Read-only security review:** fixed stale nginx service resolution after API recreation, setup UID/GID mismatches and password/request-size mismatch. No additional actionable auth/session/CSRF or SQLite-lifecycle findings were reported by that review. It is not a penetration test.

## Still required before deployment acceptance

- On the deployment host, run `make camera-connect` (auto-discover, privately authorize once, start), verify health/login, actual MSE playback/audio/snapshots through nginx/Caddy, and an intentional temporary firewall window plus restoration. Validate private file ownership and secret revision rotation, API/media LAN egress, restarts, DNS and production CSP. Before any motor test, configure the separate TCP 2020 route and observe one bounded step and Stop.
- Scan built API/web images and any enabled gateway image for OS/bundled-library vulnerabilities. Dependency audits do not scan container images.
- Configure and test HTTPS before normal non-loopback LAN/VPN deployment. Confirm the trusted external origin, forwarded Host, Secure cookie and proxy/network restrictions. This foundation does not include TLS termination. The explicit trusted-LAN HTTP exception is documented in [setup](setup.md#optional-trusted-lan-http); it deliberately accepts unencrypted credentials/session traffic and does not replace HTTPS deployment validation.
- Validate actual target desktop/mobile browsers. The local browser smoke was Chromium only, using the development proxy rather than the production edge.
- Collect hardware version/firmware and run the read-only camera diagnostic gate before implementing/enabling live media or physical controls.
- Accept real-camera recording/playback/audio, selected storage/retention policy and native event topics/leases. Manual clips and authenticated Range routes now exist, but motion clips are opt-in and pre-roll is unavailable; nothing has been armed or enabled in the private `.env`.

## Next implementation slice

1. Reconnect only with the operator ready; validate the repaired dispatch behavior and investigate the stock/native motor path without automatic sweeps or calibration. See [Thingino/source findings](ptz-research.md).
2. Choose explicit recording storage/retention, then accept manual capture, playback/audio, restart recovery and cleanup on the deployment host.
3. Opt into native event history for a supervised trigger/lease/reconnect test. Add motion clip coordination/pre/post-roll only after those checks and storage approval.
4. Add tracking/settings or alternate browser transports only after compatibility and security validation.

Milestone 0 (hardware validation) and milestone 1 (live-view acceptance) in [the plan](implementation-plan.md) remain open.
