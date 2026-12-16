# Server motion recording interface

Default off. Enable **Settings → ONVIF motion events** and **Server recording**, then **Record on motion**, and save. Changes apply immediately and persist in the console database; no API restart is required. Requires live mode, a configured ONVIF account, private recording storage and FFmpeg. Legacy environment flags are first-run migration defaults only. Disarming motion stops future triggers, not the current clip; disabling server recording also stops the current clip.

The existing subscriber dispatches newly inserted, normalized motion `Changed` active edges to `Recordings.motion()`. `Initialized` synchronization, unknown/inactive/other events, persisted history, duplicate messages and repeated active states do not start clips. An inactive notification rearms its topic. Edge state survives subscription reconnects within a process; there is no startup history replay.

`Recordings.motion()` returns `disabled`, `busy`, `started`, or `unavailable`. It uses the same recorder lock, worker, maximum duration, storage budget, retention, verification and shutdown path as manual recording. There is one active clip, including finalization. Busy triggers are consumed without queueing or extending capture. Manual Start remains idempotent while a motion clip is active; manual Stop stops it. Motion inactivity does not stop a bounded clip.

Existing authenticated HTTP interfaces:

- `GET /api/settings` and CSRF/Origin-protected `PUT /api/settings`: persistent feature switches and recording policy; no deployment paths or credentials are accepted.

- `GET /api/events`: additive `motion_recording: {enabled, listening, last_result}`. `enabled` is the requested flag; `listening` means the opted-in subscriber is subscribed and wired, **not** that recording/storage or camera motion delivery has been verified. `last_result` is the last trigger-dispatch result, not clip completion.
- `GET /api/recording`: actual recorder availability, active clip and state. Active messages identify manual versus motion capture.
- `POST /api/recording`: unchanged `{action: "start" | "stop"}` manual controls and existing mutation protection. No client-supplied reason or new automatic-recording endpoint.
- `GET /api/recordings`: motion clips have `reason: "motion"`; manual clips retain `reason: "manual"`. Existing media, download and deletion endpoints and authorization apply unchanged.

A successful dispatch only means a worker was started. Consult recording status/history for `ready`, `failed`, or `interrupted`. No pre-roll, camera SD-card recording, motion-delivery guarantee, or clip extension is implied.

Tests use fake SOAP and recording workers, plus existing synthetic local-media tests; no camera is required.
