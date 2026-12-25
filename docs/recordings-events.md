# Server recording, motion clips and native event history

Native events and automatic motion clips are **default-off**. Server recording is available when private storage is configured, but never starts without a manual action or separately armed motion trigger. Offline tests use fake SOAP/workers and synthetic streams. Do not start the configured application as a camera-free test: its existing firewall service can restore router policy at startup.

## Manual recording

Open **Settings → Recording and movement** to control **Recording**, **Motion history**, **Record on motion**, and pan/tilt speed. Expand **Recording limits** to choose clip length, storage budget, free-space reserve, and retention. Click **Save settings**; changes apply without restarting. Turning off recording stops the active clip. Turning off events or recording also disarms motion clips; disabling only motion triggers allows an already-running clip to finish.

Preferences live in `.local/data/console.sqlite3` and survive browser/API restarts. Legacy `ONVIF_EVENTS_ENABLED`, `MOTION_RECORDING_ENABLED`, `PTZ_VELOCITY`, and recording-policy environment values seed the first preferences only; saved UI settings take precedence. Existing defaults remain 300 seconds, 2 GiB budget, 256 MiB free-space reserve, and seven days. Limit changes are rejected while a clip is active/finalizing. Lower retention/storage limits may delete older completed clips on the next maintenance pass.

Compose supplies `/data/recordings` on the existing `.local/data` mount. Only its path remains deployment-controlled (`RECORDING_DIRECTORY`); it cannot be submitted through the browser. Direct API deployments must configure a private path first. The directory is created private (0700), owned by the API UID/GID; existing directories must satisfy those permissions. Paths containing symlink ancestors, unsafe database files, or another recorder's held lock are rejected. Do not point it at unrelated files. A separate `recordings.sqlite3` database is kept inside the directory.

Rebuild with `make up` **when ready to reconnect the camera**. On Live view, use **Start recording**, **Stop recording**, and **Refresh recording status**. Finalization blocks a new start; only `ready` assets are playable/downloadable. Browser navigation/logout does not stop a server recording; the duration limit still applies. Restart never resumes capture. There is no pre-roll buffer.

The API's FFmpeg worker consumes only the private go2rtc camera alias through a fixed MP4 endpoint with H.264/AAC selectors. After UI camera changes, the alias includes a random configuration generation: an API-only restart cannot record the old camera. Recording requests never accept camera credentials or arbitrary URLs; secrets are never returned, passed in recorder process arguments or printed in errors. Write-only Camera Account configuration is available separately in [Settings](settings.md). Video/audio are copied, not re-encoded by this worker; the gateway handles audio conversion to AAC. **Saved clips contain available camera audio even when the browser live player is muted.** Demo mode cannot start capture.

The supervisor bounds capture duration, output size, stalled input, shutdown and verification. It uses fragmented temporary MP4, verifies H.264 packets, optional AAC and finite duration with FFprobe, then atomically publishes the file before committing `ready`. Empty/corrupt, early-EOF, failed-worker and disk-pressure cases are not reported as completed footage. A crash leaves interrupted metadata/partials for startup reconciliation; partials are not advertised as complete videos. A successful request alone is not proof of captured footage.

Retention checks maximum age, total owned media size, and minimum free disk space. It reclaims completed/non-active history oldest-first; active recordings are never deleted to make room. It can stop capture if space cannot be maintained. Filesystem accounting is sampled, not a byte-perfect hard disk reservation; FFmpeg also has an output-size cap. Completed clips may be deleted by the configured policy while nobody is using the UI. Back up ready files if they must outlive retention. Unrelated filenames are not retention targets.

History identifies the source as **server**, not camera microSD/Tapo Care. It has a one-tap **Record on motion** switch, motion/manual and local-date filters, playback, authenticated download, and confirmed deletion. While History is open the list refreshes every 10 seconds, except while a clip is playing; this reads the server library, not the camera. Thumbnails, pagination beyond the bounded listing, and camera SD history remain future work.

### Private API

Every route requires the existing console session. Mutations additionally require exact Origin and `X-CSRF-Token`, including in passwordless mode.

- `GET /api/settings` — saved feature values and deployment availability (no credentials or addresses).
- `PUT /api/settings` — validated complete feature values plus `If-Match` containing the revision from GET. Stale/missing revisions are rejected with 412, so another tab cannot silently re-arm a feature. Failed saves require UI reload/reconciliation before further changes. Cannot change authentication, paths, credentials, or network endpoints. Motion recording requires both events and server recording.

- `GET /api/recording` — availability, lifecycle, active clip and storage limits.
- `POST /api/recording` with `{"action":"start"}` or `{"action":"stop"}`.
- `GET /api/recordings` — bounded library; optional `date=YYYY-MM-DD` uses UTC, `reason=manual` or `reason=motion`, `limit=1..500`. The UI's local-date filter is separate.
- `GET /api/recordings/{32-hex-id}/media` and `/download` — ready files only, HTTP Range supported. Media remains session-protected; no storage directory is served publicly.
- `DELETE /api/recordings/{32-hex-id}` with `{"confirm":true}` — refuses active clips and implicit/non-boolean confirmation.

File serving holds an already-validated regular-file inode; symlink swaps/deletion cannot substitute another file. Held descriptors close even for invalid Range headers or disconnects. Nginx allowlists only these fixed recording routes, not arbitrary paths/gateway APIs.

## Optional native ONVIF event history

Enable **Settings → Motion history** and save only when intentionally testing delivery. The existing ONVIF Camera Account/2020 mapping is used; no camera credential or firewall mapping is created. Leave events off while the camera is disabled. Switching off cancels the subscription; switching back on starts a fresh consumer without restarting the API.

One separate bounded client discovers the Events service, creates a PullPoint lease, pulls bounded batches, renews before expiry, and best-effort unsubscribes during shutdown/recovery. If the camera refuses a renewal (seen on this C200C: the subscription dropped every 30 seconds), the client keeps listening and replaces the subscription shortly before it ends. Failures back off from one to thirty seconds. Addresses reported by the camera are rewritten to explicitly configured origins; only validated ONVIF paths/subscription identifiers/reference parameters and the Tapo root subscription form `/event-<digits>_<digits>` are accepted. No redirect, environment proxy, entity expansion or arbitrary browser command channel is added. The events client only reads the camera clock; the [server clock check](live-camera.md#pantilt-safety-and-limits) sets it. A clock change can interrupt listening for a few seconds while the subscription is replaced. Event long-poll budgets do not extend motor command limits.

`GET /api/events` reports subscription health independently of video connectivity and returns persisted server-received notifications. Known standard motion topics with recognized boolean data become active/inactive. Unknown topics/values stay `other`/`unknown`; generic events are never presented as person detection, object coordinates or tracking status. Duplicate notifications with the same topic, camera timestamp and state are coalesced **within one subscription**, not across reconnects: a rebooted camera may repeat old clock values. Existing history is migrated without deletion; the internal lease identifier is not exposed by the API. At most 1000 notifications are retained, and the API returns the newest 100. Without a usable camera timestamp, notifications remain individually recorded.

A subscribed connection does not prove that this firmware emits the expected notifications. The switch in History says whether the server is listening, connecting or not receiving motion, and reports a clip that could not be recorded. **Motion log** groups the camera's repeated notifications into single motions. Turning events off retains already-opened history in the response; a process started with events disabled does not open event storage until enabled. A fresh physical motion-to-clip test remains required after deployment.

### Tapo event port behind the ESP32

The tested C200C returns a PullPoint address on **camera TCP 1024**, with a root path such as `/event-1024_1024`; control/discovery stays on TCP 2020. Rewriting that subscription onto port 2020 causes event polls to time out even though video and PTZ work. Set **Settings → ONVIF events origin** to `http://ESP_UPLINK_IP:EVENT_PORT`, then recreate API and media as indicated. Legacy `ONVIF_EVENTS_ORIGIN` only seeds this value before the first connection save. Use the same host and scheme as the saved ONVIF endpoint, without a path or credentials. The app never follows an advertised host or port automatically. Blank preserves the existing single-origin behavior.

Before enabling the ESP32 **STA TCP `EVENT_PORT → CAMERA_IP:1024`** mapping, install an ordered `to_esp` TCP Allow from **SERVER_IP only** to `ESP_UPLINK_IP:EVENT_PORT`, followed by a Deny for other sources; add a `to_ap` return Allow from `CAMERA_IP:1024` to `SERVER_IP:*` before the existing camera catch-all Deny. Preserve RTSP/control rules and the Internet block; no UDP or public-WAN forwarding is required. Follow the [fail-closed insertion/capacity procedure](ESP32_CAMERA_SETUP.md#troubleshooting-and-safe-changes), and migrate managed firewall snapshots if changing a policy managed by this console.

The operator-authorized mapping and server-only ACLs are installed on this deployment, with a private before/after journal under `.local/data/motion-network/`. The camera Internet block and existing mappings were verified unchanged. Logs now name the failed event cycle phase without camera XML, addresses or credentials: `docker compose logs --tail=100 api`. If polls succeed but no events arrive, verify camera-side Motion Detection/sensitivity/activity zones in the Tapo app; the console's switches subscribe and arm recording, not the camera's detector.


## Record native motion events on the server

1. Configure recording storage and retention above. In live mode, verify one manual clip plays in History.
2. Optionally enable **Settings → Motion history** alone first, and confirm a walk through the frame produces a **motion / active** event in History. If the camera only reports unknown topics, don't assume they are people or arm automatic clips.
3. Turn on **History → Record on motion** (or the same option in Settings). Trigger fresh motion, then look for a ready **motion** clip in History. Clips include available audio. To disarm, turn **Record on motion** off; event history can stay enabled. No restart is required.

A clip starts with the first motion report and ends after 10 seconds without another
one. Reports closer together than that are one motion, as in **Motion log**. The maximum
clip length still applies: if motion outlasts it, the next report starts a new clip, with
a short gap between the two. **Stop** ends the clip and ignores the rest of that motion.
**Start** during a motion clip keeps it recording until **Stop** or the maximum length.
After a failed clip, the server waits 10 seconds before trying again.

The C200C labels every report `Initialized` and sends nothing while idle. So any active
report counts as motion, except in the first reply after connecting or an outage, which
may repeat an old state. There, only a `Changed` or unlabelled report counts, or one
that follows an inactive report. The motion flag is armed before the worker starts,
avoiding loss of its first change.
Recorder/tool/storage failures cannot terminate the event subscriber; failed
recording history reads return an error rather than a misleading empty library.


This trigger is generic motion, not person recognition. It does not send PTZ commands. For the camera to follow a subject while the server records, turn on Motion Tracking in the Tapo app. Check a walk-through clip to confirm both behaviors on your firmware. The [C200C V5 specifications](https://www.tapo.com/en/product/smart-camera/tapo-c200c/v5/) list Person Detection and On-Device Machine Learning. To check local operation, enable Person Detection in the app, select Detection Recording for microSD, and test with camera Internet blocked but LAN access intact. Check a new person-labelled event, not just a generic server clip; absence of a remote push notification does not establish that local detection stopped.

## Slack messages on motion

Optional. Each motion sends one message to one Slack channel. Reports less than 10 seconds
apart are one motion, as for clips. **Settings → Recording and movement → Slack on motion**
has three separate choices, all off at first:

| Option | What leaves the server | Needs |
|---|---|---|
| **Send notifications** | Text with the time of the motion | |
| **Include pictures** | One camera picture, added to the message | Send notifications |
| **Include videos** | The motion clip without sound, in the message thread | Send notifications, Record on motion |

A video arrives after the motion ends and the clip is saved. A motion longer than the maximum
clip length sends several videos to the same thread. Clips over 50 MB are not uploaded; the
thread gets a note instead. Manual recordings are never sent. The recording on the server
keeps its sound. Turning an option off also stops uploads that have not started, but does not
delete what is already in Slack.

1. Create a Slack app with the bot scopes `chat:write` and `files:write`, install it, and
   invite it to a channel. Prefer a private channel: its members see the camera pictures.
2. Set these in `.env`, then run `make up`:
   - `SLACK_BOT_TOKEN`: the Bot User OAuth Token, `xoxb-...`. App-level tokens (`xapp-...`) do not work.
   - `SLACK_CHANNEL_ID`: the channel ID, `C...`, not its name.
3. Turn on **Send notifications** in Settings, and pictures or videos if you want them.
   **History → Notify in Slack on motion** is the same switch as **Send notifications**; turning
   it off also clears the picture and video choices.

The server needs outbound HTTPS to `slack.com` and `files.slack.com`. The camera does not
need Internet access. Messages are sent in the background and never delay a recording. The
server tries three times, then shows the problem in History and in the API logs. If no picture
is available, only text is sent. While Slack is down, only a few messages wait; others are skipped.
The token goes only to the API container and is never logged or returned to the browser.

## Offline verification

```sh
uv run --project backend --extra test pytest backend/tests/test_recordings.py backend/tests/test_events.py -q
FFMPEG_BIN=/absolute/path/ffmpeg uv run --project backend --extra test pytest backend/tests/test_recordings.py -q
GO2RTC_BIN=/absolute/path/go2rtc FFMPEG_BIN=/absolute/path/ffmpeg \
  uv run --project backend --extra test pytest backend/tests/test_media_pipeline.py -q
cd frontend && npm test && npm run build
```

FFprobe must sit beside an explicitly configured FFmpeg binary. The optional pipeline uses go2rtc 1.10.0, synthetic H.264 with native AAC and G.711 converted to AAC, authenticates capture/download and decodes completed clips. No actual camera is involved. Production Docker/proxy startup and real-camera recording/events still need acceptance. FFmpeg is installed from Debian's security-updated packages during API image build; those OS packages are not covered by the Python hash lock.
