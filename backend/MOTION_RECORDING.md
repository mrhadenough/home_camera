# Server motion recording interface

Default off. Enable **Settings → ONVIF motion events** and **Server recording**, then **Record on motion**, and save. Changes apply immediately and persist in the console database; no API restart is required. Requires live mode, a configured ONVIF account, private recording storage and FFmpeg. Legacy environment flags are first-run migration defaults only. Disarming motion stops future triggers, not the current clip; disabling server recording also stops the current clip.

The existing subscriber passes every newly inserted active motion report to `Recordings.motion()`, including repeats. An `Initialized` state in the first reply after connecting, unknown/inactive/other events, persisted history and duplicate messages are not passed on. There is no startup history replay.

`Recordings.motion()` returns `disabled`, `busy`, `started`, or `unavailable`. It uses the same recorder lock, worker, maximum duration, storage budget, retention, verification and shutdown path as manual recording. There is one active clip, including finalization. A motion clip ends after 10 seconds without a report (`MOTION_GAP_SECONDS`) or at the maximum duration; continuing motion then starts a new clip. `busy` also covers a motion the user stopped and the 10-second wait after a failed clip. Manual Start during a motion clip keeps it running until Stop; manual Stop ends it.

Existing authenticated HTTP interfaces:

- `GET /api/settings` and CSRF/Origin-protected `PUT /api/settings`: persistent feature switches and recording policy; no deployment paths or credentials are accepted.

- `GET /api/events`: additive `motion_recording: {enabled, listening, last_result}`. `enabled` is the requested flag; `listening` means the opted-in subscriber is subscribed and wired, **not** that recording/storage or camera motion delivery has been verified. `last_result` is the last trigger-dispatch result, not clip completion.
- `GET /api/recording`: actual recorder availability, active clip and state. Active messages identify manual versus motion capture.
- `POST /api/recording`: unchanged `{action: "start" | "stop"}` manual controls and existing mutation protection. No client-supplied reason or new automatic-recording endpoint.
- `GET /api/recordings`: motion clips have `reason: "motion"`; manual clips retain `reason: "manual"`. Existing media, download and deletion endpoints and authorization apply unchanged.

A successful dispatch only means a worker was started. Consult recording status/history for `ready`, `failed`, or `interrupted`. No pre-roll, camera SD-card recording, motion-delivery guarantee, or gap-free split of long motions is implied.

Tests use fake SOAP and recording workers, plus existing synthetic local-media tests; no camera is required.
