# PTZ investigation: dispatch failure, motor sound and community implementations

## Scope and evidence

The operator reports that live video and microphone audio work, that short moves in this console make a high-pitched sound, and that the official Tapo app moves quietly. The deployed console returned HTTP 502 and logged:

```text
ONVIF ContinuousMove failed (cancelled_or_timed_out, 440 ms).
```

The camera is disabled during this work. No device/router requests, motor tests, calibration, firmware updates or credential changes were made. Offline tests and upstream reports are not acoustic validation of this C200C.

## Why a 440 ms request can fail a 250 ms step

Previously, `OnvifClient.move()` armed its watchdog and dispatch deadline **before** establishing TCP. `_exchange()` connects first and then checks the movement guard. If connecting takes 440 ms, the 250 ms watchdog has already invalidated the move before its first dispatch. The old log grouped this cancellation together with a response timeout. A server-side Stop can still be sent, and a separate failed/ambiguous acknowledgement can coexist with visible short movement; the supplied line alone does not prove which packets reached the motor.

The repair separates connection setup from the motor interval:

- TCP/authentication and acknowledgement retain a bounded transport budget; no infinite connection wait or movement queue is introduced.
- The step watchdog starts immediately before the first movement write, after connection setup.
- Every actual write and HTTP authentication retry rechecks the Stop/discovery generation. A Stop while connecting still prevents later movement.
- A Digest challenge learned during read-only discovery is reused, avoiding a needless 401 round trip for every command. There is still only one bounded authentication retry, never a retry after an ambiguous movement response.
- The send deadline remains absolute across header/body writes; an expired connection cannot reconnect implicitly.
- Stop exchanges are serialized **with each other**, never behind a move-response lock. Pending Stops keep movement inhibited; an old failed Stop cannot race past a later successful explicit recovery. A failed automatic Stop still requires explicit successful recovery.
- Logs distinguish `cancelled`, `dispatch_timeout`, `timeout`, `unavailable`, HTTP status and invalid responses, without wire data.

An offline regression introduces precisely 440 ms of connection/setup delay and verifies that the Stop attempt is scheduled relative to actual dispatch, not relative to the click. Physical stopping is still not guaranteed over a failed network. The stock C200C still receives canonical `PT1S` as its camera-side fallback, and the UI still requests a 250 ms step.

## What the public projects actually establish

### Thingino is replacement firmware, not a stock Tapo control library

- [C200C EU/5.0 support, issue #846](https://github.com/themactep/thingino-firmware/issues/846) reports working motors on a T23N / SC2336P / WQ9001 camera, using the SPI TMI8152-family driver. Its example uses `motor=spi`, horizontal/vertical step limits and `motor_speed=430`.
- [Thingino's C200c entry](https://thingino.com/cameras/191) lists that SoC/sensor/Wi-Fi combination. The entry does not provide an installation procedure. A matching marketing name does not independently verify the board inside the operator's unit.
- [C200 v5 PTZ regression #1013](https://github.com/themactep/thingino-firmware/issues/1013) shows that even replacement firmware's SPI motor integration has version-specific regressions.

Therefore this repository does **not** flash Thingino, copy driver register values into ONVIF velocity fields, expose GPIO/SPI writes, or promise that installing it is a safe/no-effort fix. Firmware replacement would require a separate operator-approved backup/recovery and board-identification project.

### A concrete quiet-drive finding, but on a related camera

The upstream SPI driver's [commit `56efcc2c25c5f185170959ae5ffe05bb08d628b1`](https://github.com/sstepansky/tmi8152-spi-dev/commit/56efcc2c25c5f185170959ae5ffe05bb08d628b1) adds opt-in manual SPWM (`drive_mode=7`). Its author reports:

- A Tapo **C210**, with TMI8150B and a 24BYJ48 geared motor, buzzed in control mode 2 at every tested table speed (430, 441, 700 and 1000).
- A traced stock C210 move and Ingenic's sample driver used mode 7 / divider 4.
- Mode 7's full/half rate was quiet on that C210; other clock selects were audible.

This is substantially more specific than the assumption “slower is quieter.” It supports investigating the **motor drive mode / command path**, not blindly increasing or decreasing normalized velocity. It is not proof that the stock C200C's ONVIF endpoint chooses the same modes, nor that an ONVIF client can select SPWM. The published ONVIF continuous velocity command contains no such register-level control.

### Stock firmware's native step path is distinct

[`pytapo`'s implementation](https://github.com/JurajNyiri/pytapo/blob/main/pytapo/__init__.py) exposes native `motorMove` (x/y coordinates) and `relativeMove` (directional step) commands separately from ONVIF `ContinuousMove`. It also exposes native tracking/settings APIs. These provide a credible next integration route to compare with the official app, but:

- Authentication/port 443 access is separate from the existing mapped ONVIF endpoint. Local Camera Account compatibility must be established; cloud credentials must not be assumed or silently reused.
- Upstream `executeFunction()` can disable cruise and retry on certain errors, while request authentication can retry requests. A bounded motor adapter must explicitly prevent unintended settings changes and duplicate movement after an ambiguous response.
- Adding a package and calling its motor methods is not a verified quiet-mode fix. No native motor call was made in this investigation.

### Community ONVIF settings are not universal fixes

- [TP-Link C200 ONVIF forum thread](https://community.tp-link.com/en/smart-home/threads/topic/646878) includes a Home Assistant continuous-movement example with `speed: 1`; it does not measure sound and concerns different hardware/firmware.
- [Home Assistant issue #167697](https://github.com/home-assistant/core/issues/167697) reports C200 crawling in `RelativeMove`, with larger `distance` changing apparent speed despite the same speed setting. It was closed by its reporter without a general root-cause fix. Do not copy its large distance into a bounded-step controller.
- [`radieske/tapo-ptz-control`](https://github.com/radieske/tapo-ptz-control) targets C500, prefers relative short steps and falls back to timed continuous moves. It documents velocity 0.5 and a five-second timeout; neither is a C200C acoustic guarantee. This console retains its stricter one-second fallback cap and does not fall back/replay after ambiguous movement.

## Noise mitigation prepared here

The previous normalized velocity 0.3 remains the default. **Settings → Pan & tilt speed** allows an explicitly chosen 0.1–1.0 value for a later supervised comparison, without editing source or removing Stop/time bounds. Saved preferences override the legacy `PTZ_VELOCITY` first-run default. This is a **testable profile option, not an automatic quiet setting**; changing speed changes travel and can still buzz. No value was selected or tested on the disabled camera.

The defensible acceptance sequence, once the operator returns, is to verify the dispatch repair first with the mechanism clear, then compare one controlled command path at a time. Native discrete-step integration is the next candidate if stock ONVIF remains noisy. Do not run homing, calibration, patrol, full upstream test suites or an automatic speed sweep to investigate sound.

## Remaining features and acceptance boundaries

Manual server recording/history can be completed using synthetic H.264/AAC fixtures and explicit storage limits without camera access. Digital zoom is browser-only. Native motion events can be implemented against fake SOAP, but actual topics/lease behavior and event-to-clip timing require a camera-specific acceptance test. Native tracking/night mode/privacy/LED settings, two-way talk and camera SD history need separately authorized credentials/protocol validation; recording must never be treated as already disarmed merely because a camera setting write failed.

See [implementation plan](implementation-plan.md) and [validation status](validation.md) for what has actually been implemented and tested. Audio listening is operator-confirmed; two-way talk remains a separate feature.
