# C200C capabilities and integration research

## Evidence levels

- **Official:** advertised by TP-Link for the cited C200C version or described in TP-Link's general protocol documentation.
- **Upstream:** implemented/documented by a third-party project, not a guarantee for this camera.
- **Hardware/operator evidence:** the operator confirms real video and microphone audio. Earlier ONVIF identified C200C hardware 5.0 / firmware 1.5.7 Build 260918 Rel.63858n; authorized PTZ requests changed camera-reported positions and acknowledged Stop. This is not independent mechanical/acoustic validation. Recording/events are newly implemented and hardware-unverified; see [validation](validation.md).

The known ONVIF identity does not independently establish region, board SoC/motor IC, or compatibility after firmware changes. C200, C210 and C200C are not interchangeable. Generic Tapo support and ONVIF Profile S conformance do not guarantee every optional feature.

## Feature matrix

| Feature | Evidence / integration route | Project decision |
| --- | --- | --- |
| Live video | Official C200C specs list H.264, 1080p, RTSP and ONVIF [1]. General setup documents `stream1` and `stream2` [3]. | MVP: RTSP to a browser media gateway; inspect real codecs/profile. |
| Listen to camera microphone | Official built-in microphone; RTSP/ONVIF video/audio streaming documented [1, 3, 4]. | MVP: listen and record audio if present; codec conversion may be needed. |
| Server recordings and history | Application records the shared gateway stream independently of the camera SD archive. | Opt-in manual/motion recording/history, Range playback, download, deletion and retention implemented. Operator confirms manual video/audio clips; physical motion-triggered capture still needs acceptance. |
| Pan and tilt | Official mechanical pan/tilt [1]; TP-Link documents ONVIF PTZ control [3, 4]. | MVP after testing the exposed movement methods; no optical zoom assumed. |
| Motion detection notifications | Official on-device motion detection [1, 2]; TP-Link documents ONVIF event handling [4]. | Opt-in native PullPoint subscription/history and separately armed motion clips implemented. Real polling/renewal verified through restricted separate event-port mapping; physical trigger/end and reconnection behavior still need acceptance. |
| Automatic subject tracking | Official C200C V5 page says it follows moving subjects [2]. `pytapo` implements tracking configuration methods [5, 6]. | Camera can do the tracking itself; UI toggle requires a compatibility test. |
| Person / baby-cry detection | Advertised in current official specs [1]. | Discover events/settings individually; not guaranteed as distinct ONVIF topics. |
| Detection sensitivity / activity zones | Official activity zones [1, 2]; unofficial API/integration has detection controls [6, 9]. | Later, feature-gated. Do not promise arbitrary zone editing. |
| Night vision / IR mode | Official IR night vision [1, 2]; unofficial settings APIs [6, 9]. | Add supported auto/on/off modes after probing. |
| Privacy mode / privacy zones | Official V5 privacy-zone feature [2]; unofficial privacy controls [6, 9]. | Validate behavior and available settings separately. Privacy zones and disabling the stream are not the same. |
| Speaker / two-way talk | Official camera feature [1, 2], but TP-Link says third-party ONVIF talk is unavailable [4]. go2rtc and pytapo document proprietary talk paths [5, 8]. | Experimental extension only; requires firmware, credentials, codec and HTTPS tests. |
| SD recording list / playback / download | Official camera has microSD storage [1, 2]; pytapo documents listing and downloading through the encrypted camera protocol [5, 6]. | Optional later extension. Not standard RTSP live-stream history. |
| Snapshot / digital zoom | Obtain a frame from the media pipeline or supported snapshot endpoint; browser can crop/enlarge video. | Browser snapshot and 1–3× center-crop digital zoom implemented. Snapshots remain full-frame; no optical zoom claim. |
| LED / image flip / alarm / presets / patrol / schedules | Broader unofficial Tapo integration exposes many of these on supported models [6, 9]. | Probe one at a time; model support unknown. Defer noisy/destructive actions. |
| Cloud recordings / phone push notifications | Tapo Care features are distinct from local ONVIF and server recordings. | Out of scope. App-local event history is not Tapo cloud history. |
| Object coordinates / tracking trajectory | Not established by reviewed sources. | Do not promise bounding boxes, target identity, or tracking telemetry. |

## Motion detection versus tracking

These are three separate capabilities:

1. **Detection:** camera decides motion/person/sound occurred.
2. **Event delivery:** our server receives a notification and can trigger a clip.
3. **Tracking:** camera moves its motor to keep the subject visible.

The C200C V5 documentation confirms built-in detection and tracking [2]. Receiving native notifications is plausible through ONVIF and is used by the Tapo Home Assistant integration [9], but must be tested on this exact device. Tracking may continue entirely on-camera even if our app cannot expose its enable switch.

`pytapo.getAutoTrackTarget()` and `setAutoTrackTarget(enabled)` wrap `getTargetTrackConfig` / `setTargetTrackConfig` [6]. Their existence is evidence of an integration route, not proof of C200C support. Reading a tracking-enable setting also does not tell us that a target is currently being tracked.

**Checked 2026-12-23 for this camera (hardware 5.0, firmware 1.5.7), from pytapo source and read-only port checks; not tried on the camera.** ONVIF does not offer tracking. The local Tapo API does: `setTargetTrackConfig` with `{"target_track": {"target_track_info": {"enabled": "on"}}}` on camera TCP 443. Two things are missing: the ESP32 has no forward to 443, and pytapo documents that C200 5.0 on newer firmware (seen on 1.4.6) rejects the Camera Account there and needs a SPAKE2+ login with the **TP-Link account password**. Failed logins count towards a temporary camera lockout.

`pytapo.getEvents(startTime, endTime)` queries events in a time interval [6]. Do not use it as an assumed real-time notification channel; start with ONVIF subscriptions for live motion triggers. Handle subscription renewal and reconnects. If unavailable, explicitly offer server-side motion analysis, not a fake native motion status.

## Credentials and local connectivity

- Provision the camera in the official Tapo app and create its separate **Camera Account** under advanced settings [3].
- Set a DHCP reservation and configure the camera IP explicitly.
- RTSP: camera TCP **554**. High quality `/stream1`; low quality `/stream2` [3, 4].
- ONVIF: camera TCP **2020** [4]. Use the camera account, not the cloud login.
- Optional Tapo control/media may use local HTTPS TCP **443** and proprietary streaming TCP **8800** [9]. Open only the LAN paths actually required by the chosen integration.
- Depending on firmware, pytapo can use the local camera account, or may need `admin` plus the TP-Link cloud account password. Current upstream also describes SPAKE2+ authentication on some newer firmware [5].
- go2rtc's `tapo://` backchannel uses the **cloud account password**, not the RTSP account password; it documents password/hash variants [8]. Treat a usable password hash as a credential, not as harmless configuration.
- pytapo documents a cloud password requirement for SD downloads and talk, while communication remains local [5]. Do not require this credential for the basic RTSP/ONVIF MVP.
- Some firmware has a Third-Party Compatibility setting; check it if login fails [9]. Do not weaken settings automatically.
- Keep all credentials off the browser and out of the repository/logs. Do not paste passwords into chat.

## Resource and compatibility limits

- TP-Link says only **two of three** recording paths can be used together: Tapo Care, microSD recording, and NVR/NAS/ONVIF recording [4]. Check the current camera setup before changing anything. Do not automatically remove/disable SD recording or Tapo Care.
- Concurrent stream resources are limited; TP-Link recommends closing other stream clients when troubleshooting [4]. Use a shared gateway instead of one direct camera connection per viewer or recorder.
- The current official specs list H.264 up to 1080p, configurable 15/20/25/30 fps with default 15 fps, and 2.4 GHz Wi-Fi [1]. These are published values, not measured stream characteristics.
- Source pages disagree slightly on advertised vertical coverage; this project needs supported movement operations, not a hard-coded assumed angular calibration.
- ONVIF discovery can fail across subnets/Docker bridges. Explicit IP configuration is the initial approach.
- The Tapo Home Assistant docs warn of firmware issues with simultaneous event subscription modes [9]. Start with one tested event consumer and avoid creating duplicate subscriptions.
- Firmware updates can break unofficial control/talk/history APIs. Report this explicitly; isolate the optional adapter and pin tested dependencies.

## Primary and upstream sources

1. **Official C200C specifications:** https://www.tapo.com/en/product/tapo-c200c-security-camera/specs
2. **Official C200C V5 product page:** https://www.tapo.com/en/product/smart-camera/tapo-c200c/v5/
3. **TP-Link RTSP/ONVIF setup:** https://www.tp-link.com/us/support/faq/2680/
4. **TP-Link ONVIF and RTSP common questions:** https://www.tp-link.com/us/support/faq/4465/
5. **pytapo README (authentication, SD downloads, talk, native WebRTC):** https://github.com/JurajNyiri/pytapo/blob/main/README.md
6. **pytapo implementation (tracking, events, recordings, settings):** https://github.com/JurajNyiri/pytapo/blob/main/pytapo/__init__.py
7. **go2rtc README (browser streaming, codecs, configuration, security):** https://github.com/AlexxIT/go2rtc/blob/master/README.md
8. **go2rtc Tapo proprietary protocol:** https://github.com/AlexxIT/go2rtc/blob/master/internal/tapo/README.md
9. **Tapo Home Assistant integration (capabilities, event delivery, troubleshooting):** https://github.com/JurajNyiri/HomeAssistant-Tapo-Control/blob/master/README.md

Upstream main/master documentation is mutable. Capture selected release versions and camera firmware alongside hardware validation before coding against specific interfaces. In particular, current pytapo documentation lists Python 3.13 as a prerequisite [5]; verify the selected release's requirements when choosing the backend base image.

For Thingino's matching camera family, its SPI driver quiet-SPWM finding on a related C210, and why that is not a stock ONVIF quiet-mode switch, see [PTZ source investigation](ptz-research.md). No replacement firmware was installed.

## Integration alternatives considered

- **Custom UI + FastAPI + go2rtc + FFmpeg (recommended):** targeted simple UX and broad optional control coverage, but recording lifecycle/security must be implemented carefully.
- **pytapo native WebRTC:** now documented upstream [5]; could remove the separate media gateway, but introduces a more tightly coupled Python media path. Revisit only after comparing real-device compatibility, resource usage and recording fan-out.
- **Home Assistant + Tapo integration:** useful reference and existing dashboard solution; broader home-automation platform than this focused application.
- **General NVR stack:** strong choice if requirements expand to many cameras, continuous recording or server AI, but not necessary for the agreed single-camera manual/motion-clips scope.
