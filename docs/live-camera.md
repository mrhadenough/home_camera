# Live video, audio, snapshots and bounded pan/tilt

This slice implements an opt-in live camera path. Demo remains the default. Server recording and motion subscriptions are opt-in. Configure automatic tracking in the Tapo app.

## Configure credentials in Settings

Use **Settings** for the NAT router password, existing local Camera Account username/password, RTSP/ONVIF endpoints, demo/live mode, audio conversion and optional event origin. Router changes apply immediately; camera changes are saved pending coordinated API/media recreation. Passwords are never returned to the browser. This stores credentials used by the console; it does not change the account on the camera. See [Settings and environment configuration](settings.md).

## Discover and connect (no manual endpoint entry)

Discovery and authorization are different: discovery finds the camera's network route; it cannot retrieve or bypass the camera password. The ESP32 already knows its connected devices and port forwards, so we read those tables instead of relying on multicast ONVIF discovery across NAT.

As your regular Linux user:

```sh
make camera-discover             # read-only check, no camera credentials or configuration writes
make camera-connect              # discover, authorize privately once, then start the console
```

Read-only discovery uses the router/camera values saved in Settings, or legacy `ESP32_ROUTER_URL`/`CAMERA_IPV4` in `.env` before the first UI save (override them with `ARGS`). Without a configured router, connection asks for one router address, not separate RTSP/ONVIF URLs. To inspect another router without saving anything:

```sh
make camera-discover ARGS="--discover-only --router-url http://ESP_UPLINK_IP"
```

Discovery reads the ESP32's `/mappings` page, resolves device names to camera IPs, and uses the actual STA TCP mapping to camera port 554. Mappings to ports 2020 (ONVIF) and 1024 (Tapo PullPoint) are checked **only for the same camera**. Custom external ports are respected. Multiple cameras require `--camera-ipv4 CAMERA_IP`; ambiguous mappings are not guessed. Normal discovery never scans a subnet, changes firewall rules, forwards ports or sends motor commands. The UI-saved router password (or legacy `.local/secrets/router_password` seed) is used only for the saved router origin; an override pointing elsewhere never inherits that password. That is separate from the Camera Account.

If the router address itself is unreachable, explicitly search the known main-LAN subnet:

```sh
make camera-discover ARGS="--scan-network 192.168.1.0/24"
```

This bounded, unauthenticated HTTP scan accepts only RFC1918 IPv4 ranges of `/24`
or smaller. It never follows arbitrary redirects, transmits stored passwords, or changes
settings. Results are **unverified candidates**, not permission to move credentials.
Confirm the station MAC and DHCP reservation before authorizing a new destination.
The camera behind NAT cannot be found by main-LAN multicast scanning. No result
can also mean a powered-off/disconnected router, filtered management port, another
subnet, or unsupported firmware—not proof that the camera itself is asleep.
See [offline recovery](camera-recovery.md) for the diagnostic order.
To follow DHCP changes automatically rather than repeatedly scan, enable the
[host-side mDNS watcher](dynamic-router.md). It updates Docker API/media mappings
together, while keeping saved firewall identity and restoration plans intact.


A bounded, unauthenticated RTSP **DESCRIBE** distinguishes a reachable service requesting authentication (`401`), an available description (`200`), and connectivity/protocol failures. Neither response proves decoded video playback. An ONVIF TCP connection check likewise does not verify its credentials or capabilities. Unreachable RTSP aborts before requesting credentials or changing configuration. `make camera-discover` needs no console setup and never prompts for Camera Account credentials.

Before the first UI connection save, CLI setup can provision the local **Camera Account** privately. Create that account in the Tapo app if needed. It is separate from the cloud login, console password and ESP32 administrator password. Do not send it in chat or put it in `.env`, a URL argument, or Git. Password input is hidden. Existing valid private credentials are reused only for the same RTSP/ONVIF destination origins; changing destinations requires fresh authorization. Use `--reset-credentials` only for legacy CLI provisioning; after saving connections in Settings, use the UI instead (CLI writes are refused because saved UI values take precedence). Saved credentials are not authenticated by setup; verify actual playback after startup.

`make camera-setup` remains available to discover and save configuration without starting containers; `make up` starts/recreates services separately. Ordinary `make up` preserves the camera-free demo default until a camera has been authorized.

Legacy CLI setup writes account and gateway files mode `0600` into a private `.local/secrets/cameras/REVISION/` generation and atomically selects the revision in `.env`. The API reads that account only before UI settings take over. At startup it generates the matched `.local/data/gateway/go2rtc.yaml`; media waits for API health and mounts only that dedicated directory read-only. Recreate **both API and media** after changing camera settings so their credentials remain paired. Console credentials, database and unrelated `.env` settings are preserved.

The gateway file necessarily contains a credential-bearing RTSP URL; the account file necessarily contains the plaintext camera password for ONVIF authentication. These private, ignored files are not console password hashes. Older revisions retain credentials: keep the entire directory private and remove unused revisions deliberately only after container recreation/backups. Empty revision `0` is inert.

For direct cameras, unsupported router firmware, or offline manual configuration:

```sh
make camera-setup ARGS=--manual
# Or specify non-secret endpoints directly:
make camera-setup ARGS="--rtsp-url rtsp://ESP_UPLINK_IP:8554/stream1 --onvif-url http://ESP_UPLINK_IP:2020/onvif/device_service"
make up
```

An explicit RTSP URL bypasses discovery. An explicit empty `--onvif-url ''` disables PTZ. The manual path makes no device requests. Use a reserved router IP rather than depending on `.local` discovery inside Docker. Credentials are never returned to the browser. Gateway logging is disabled because upstream errors can contain credential-bearing source URLs.

## ESP32 mappings and firewall

The existing RTSP path is:

```text
homeserver -> ESP_UPLINK_IP:8554 -> CAMERA_IP:554
```

Use TCP/interleaved media; go2rtc's native RTSP client defaults to TCP. No UDP camera mappings or public WAN forwarding are needed. Backchannel is disabled. Browser audio listening is not two-way talk.

For pan/tilt, the server must also reach camera TCP **2020**. Before enabling the mapping, add these ordered rules using the homeserver's actual LAN source address (standard Docker bridge traffic normally appears as the host address):

| Location | Protocol / rule |
| --- | --- |
| `to_esp`, before the corresponding deny | Allow TCP `SERVER_IP:* -> ESP_UPLINK_IP:2020` |
| `to_esp`, after authorized client allows | Deny TCP `any:* -> ESP_UPLINK_IP:2020` |
| `to_ap`, before the final camera-wide deny | Allow TCP `CAMERA_IP:2020 -> SERVER_IP:*` |
| ESP32 mapping, after ACLs are ready | STA TCP `2020 -> CAMERA_IP:2020` |

Do not clear ACLs or remove the final camera Internet deny. The optional Internet toggle is independent and is not required for local streaming/control. Use the existing [ESP32 guide](ESP32_CAMERA_SETUP.md) for reservation and rule-order safeguards. These ACLs are stateless and IP-based, not an identity guarantee or a substitute for the server firewall.

After the operator confirmed actual video playback, the missing STA TCP `2020 -> C200C:2020` mapping was added. Before exposing it, control-port allows were added for the same three clients already authorized for RTSP, followed by a port-2020 deny for other sources; matching camera-side return allows were also added. Existing rules were retained, with a private before-change snapshot under `.local/data/ptz-network/`. No main-router/WAN forwarding or motor command was used.

The existing managed Internet-access snapshot was backed up and extended by exactly the seven new control-port rules under the router-state lock. Its persistent-access choice was unchanged, and the Internet-toggle status still verifies successfully; future block restoration retains the new control allowances.

The real Camera Account authenticates over ONVIF. Discovery identified **Tapo C200C, hardware 5.0, firmware 1.5.7 Build 260918 Rel.63858n**, with continuous pan/tilt and a timeout range of **1–600 seconds**. After explicit authorization to debug physical movement, actual API pan/tilt tests revealed that this firmware rejects fractional integral timeout syntax (`PT1.000S`, HTTP 500), but accepts the equivalent canonical `PT1S`. The client now emits canonical durations. Stop is still dispatched at the requested 250 ms step, but command/Stop acknowledgements may take up to 1.5 seconds over the ESP32; dispatch cancellation and the camera's one-second fallback remain independent of acknowledgement wait time.

The corrected code was tested through the actual console API with a passwordless session, Origin/CSRF checks and the saved Camera Account: both right-pan and upward-tilt returned `200 accepted`, each changed the corresponding camera-reported position, and explicit Stop returned `200`. Subsequent reported positions were stable. The operator heard two high-pitched noises around those two tests; their cause was not independently identified, and no further movement tests were sent afterward. This is camera-reported motion evidence, not an independent visual/mechanical safety guarantee.

A private paired secret revision includes the verified ONVIF endpoint. Run **`make up`**, then reload the UI, to load the updated code and configuration. No camera credential re-entry is needed. The optional [passwordless console flag](setup.md#optional-passwordless-console-on-loopback--tailscale) is separate from the camera's own authentication.

## Browser behavior

Live playback uses **MSE/fMP4 over an authenticated same-origin WebSocket**, not WebRTC. This works over the explicit trusted-LAN HTTP exception as well as HTTPS, without opening gateway or ICE ports. Prefer HTTPS for deployment. Use an H.264-capable browser with MediaSource; not all Chromium distributions include H.264/AAC decoders. Unsupported browsers are reported, not silently shown as live. Safari/iOS need separate validation; there is no HLS/WebRTC fallback in this slice.

### Compact camera controls

On mobile portrait screens, an icon toolbar sits immediately below the video: **Pan / tilt**, **Snapshot**, **Audio**, **Record**, and **More**. Tap the four-way arrows to reveal the direction pad with its central Stop. Pan/tilt, recording and **More** (digital zoom) open one compact panel at a time outside the stream, never over the footage. The video shrinks on short portrait screens while a panel is open so movement buttons stay visible; longer extra panels scroll internally. History and Settings remain available from the navigation icons. Desktop and short landscape layouts dock controls beside the video to retain a usable preview.

Close a panel with its close button, its toolbar icon, or Escape; keyboard focus returns to its trigger. Hiding or switching panels never clears a pending/uncertain movement lock. Stop remains visible outside a hidden movement panel while a command is pending or uncertain. Video reconnection and camera checks are automatic and have no buttons. Model, firmware and connection details are under **Settings → Technical details**; the capability list is in the [README](../README.md#capabilities). No hold-to-move, patrol or repeated directional command is introduced.

The player:

- Starts muted and marks **Live** only after decoded video is actually playing.
- Offers explicit Unmute/Mute when audio is negotiated. The private gateway can convert G.711 audio to AAC through FFmpeg while retaining native H.264 video.
- Downloads **Snapshot** as a JPEG of the currently displayed frame, not a server recording or separate camera snapshot request.
- Bounds startup and post-playing stalls to 15 seconds. Video-only recovery retries after 1, 2 and 4 seconds, then keeps trying every 30 seconds for long outages while visible and online. Thirty seconds of sustained visible playback replenishes fast retries. Reconnect starts muted; terminal auth/origin/codec failures and deliberate visible-tab pauses are not retried. Background browser-imposed pauses can recover when returning. When video is paused or the browser refuses to start it, a **Play** button appears on the picture. It resumes at the newest buffered frame, or opens a new connection if the old one ended.
- Refreshes camera diagnostics separately and automatically. Live diagnostics refresh every 30 seconds while visible and online; failed initial requests/unavailable PTZ use 2.5/5/10-second retries before continuing every 30 seconds. The API independently performs cached read-only camera probes and event initialization recovery every 30 seconds without a browser. No movement or manual recording action is retried automatically. Pending MSE data and retained history are bounded; navigation/logout releases sockets, timers and object URLs.

The gateway shares camera connections across viewers. The API limits simultaneous relays to four. RTSP resources, ESP32 throughput, codec compatibility and multiple-viewer behavior still need testing on the actual device.

## Pan/tilt safety and limits

ONVIF discovery reads device identity, media/PTZ capabilities, profile, velocity ranges, timeout range and, when available, device UTC time for WS-Security clock alignment. Discovery itself never moves, calibrates, reboots or changes settings. Discovered service addresses are rewritten onto the configured origin for NAT; unsafe paths, redirects, XML entities and oversized responses are rejected.

A camera without internet access starts from an old date after every power loss, which also spoils the time drawn on its video. Every 30 seconds the server compares the clocks and, if they differ by more than 30 seconds, sets the camera to server time, keeps its time zone and reads the result back. A refusal is retried every 10 minutes. The result is under **Settings → Technical details → Camera clock**. The server's own clock must be correct.

A refresh used to be necessary after transient discovery failure because failures were cached for 30 seconds and the page never retried a valid-but-unavailable response. Failed probes now have a two-second cache; UI recovery continues at a conservative rate after the fast retries, and a server monitor refreshes discovery independently. A busy probe preserves known capability state. Discovery stays separate from movement commands, so a delayed probe cannot queue a move after Stop.

Directional controls are enabled only when the camera advertises suitable velocity space and a valid camera-side timeout no longer than **1 second**. Each click requests one **250 ms** pulse at the selected speed (100% by default). The independent server Stop watchdog and final Stop still use the requested step duration; the camera Timeout is the greater of that duration and the camera's advertised minimum, rounded upward to milliseconds. The rounded value must stay within the advertised maximum and the one-second safety cap. Thus this C200C receives a one-second fallback timeout, not an unsupported 250 ms timeout or its ten-minute maximum. If Stop cannot reach the camera, movement may last up to the fallback timeout; physical stopping is not guaranteed by software. Concurrent moves are rejected, not queued; Stop is prioritized and invalidates pending dispatches. A failed Stop inhibits more movement until a successful explicit Stop. The last-known Stop target is retained when rediscovery fails.

The API requires a console session, exact Origin and CSRF token for commands, including when console password entry is disabled. Stop acceptance is a protocol acknowledgement, not independent proof of physical stopping. No client can guarantee a stop through power, network or camera failure. Keep the mechanism clear and observe the camera when using directional controls. Actual bounded movement commands were sent only during explicitly authorized debugging; no more were sent after the operator reported high-pitched noises.

### Uncertain movement and unusual motor sound

“Movement status is uncertain” is a conservative command-error state, not a sensor reading. A move can execute even if its acknowledgement is lost or late; either automatic Stop can also fail to acknowledge. A failed watchdog Stop remains latched even if the final automatic Stop succeeds: explicit successful Stop is required before another move. Do not remove that safeguard merely because movement looked short.

The UI includes the HTTP status when available. API logs identify the failing ONVIF operation, safe category (`http_500`, `timeout`, `transport`, `invalid_response`, `cancelled`, `dispatch_timeout` or `unavailable`) and elapsed milliseconds, without logging response bodies, credentials or addresses. Inspect logged failures with `docker compose logs --tail=100 api`. The old `cancelled_or_timed_out` category grouped distinct failures. A 440 ms connection can exhaust the old pre-connection 250 ms deadline; the watchdog now starts at actual dispatch instead. Every authentication retry remains Stop-guarded. See [the reproduction and source investigation](ptz-research.md). Rebuild/restart the deployed app (`make up`) when ready; the acoustic cause is still unverified.

Commands default to normalized velocity ±1.0 (100%) and bounded 250 ms pulses after the operator confirmed that 100% speed eliminated the noise on this camera. **Settings → Pan & tilt speed** offers 0.1–1.0, applied to subsequent steps without changing Stop/time bounds. Saved speed preferences still take precedence. This is not a universal quiet-mode guarantee. Thingino's related-camera SPI driver reports a quiet SPWM mode, but stock ONVIF exposes no such drive-mode register. Stop repeated directional testing if sound is abnormal; do not extend pulses or run calibration/firmware changes automatically. No movement was sent while changing the default.

## Optional recording and native event history

Manual capture/history, retention, authenticated ready-file playback/download/deletion and default-off PullPoint events are implemented. Use Settings for recording availability, native events, motion clips, and limits; see [recordings and events](recordings-events.md). Configuring a live stream alone never starts capture or arms motion clips.


## Authentication and network boundaries

Only `/api/live/ws` is exposed for live transport. The API accepts bounded MSE codec negotiation for a fixed `camera` alias; it does not forward arbitrary sources, gateway commands, raw errors or console cookies. Active sessions are rechecked server-side, including during negotiation/connection setup, and revoked streams are closed. Those internal auth checks are not browser polling.

nginx and the Vite development proxy preserve Host/Origin and support WebSocket upgrades. An external proxy such as Caddy must also pass WebSockets and preserve the external Host/Origin. Only the authenticated web edge is published. API and media have LAN egress; gateway management, RTSP and WebRTC ports have no host mappings. Egress-capable Docker networks are not destination allowlists: constrain them with the host/network firewall if required.

## Reproducible offline integration checks

The default pytest suite uses fake camera/gateway/HTTP transports. Optional real pipeline checks require local `go2rtc` v1.10.0 and FFmpeg binaries:

```sh
GO2RTC_BIN=/absolute/path/go2rtc \
FFMPEG_BIN=/absolute/path/ffmpeg \
uv run --project backend --extra test pytest backend/tests/test_media_pipeline.py -q
```

They bind only loopback, generate synthetic H.264 video and AAC/G.711 audio, verify authenticated transport and logout revocation, and decode captured fragments. No real camera is used.

For the optional browser smoke, install Playwright in a tooling environment, build `frontend/dist`, and also set `CAMERA_BROWSER_SMOKE=1`. Set `CAMERA_BROWSER_EXECUTABLE` to an H.264/AAC-capable Chrome executable if the bundled Chromium lacks these codecs. The smoke exercises actual video decoding, mute, JPEG download, navigation and logout with the production CSP. This does not substitute for testing the production Docker/nginx/Caddy deployment or actual camera motors.
