# Validation status

## Scope

The **camera-free foundation** is implemented, not the live-camera MVP. No camera hardware version, firmware, RTSP codecs, ONVIF services, native events or tracking behavior has been verified. No camera credentials were used. No motor or settings commands were sent.

## Checks performed

- **Backend: 31 tests passed**, including a fresh environment installed solely from the hash-locked test dependencies. Coverage includes private endpoints, exact Origin checks, CSRF-protected logout, login limits, session token hashing/rotation/expiry, persistence across app restart, revocation after password changes, secure HTTPS cookie flags, bounded chunked bodies, Unicode passwords, secret-free validation errors, demo capabilities and private setup file permissions/UID validation.
- **Frontend: 33 tests passed**, covering login failures/retry, disabled controls and explanations, no credential/token browser storage, navigation, unavailable versus empty history, resource retry, expired sessions, logout errors/CSRF and strict demo response validation. `npm ci`, TypeScript checks and the Vite production build passed. `npm audit` reported zero known vulnerabilities.
- **Real Chromium smoke passed** against the real FastAPI backend and Vite frontend: wrong and successful login, seven unknown capabilities, disabled recording/audio/PTZ/tracking/snapshot controls, History/Settings navigation, session persistence on page reload, successful logout and subsequent unauthorized camera access. No JavaScript page errors. Desktop 1440px and mobile 390px screenshots were inspected; mobile had no horizontal overflow. No simulated stream was used.
- **Compose configuration validated** with standalone Docker Compose 5.8.1, including the optional empty `media-scaffold` profile. The Docker Engine is not installed here, so this is schema/interpolation validation only, not a container startup test.
- **Python audits:** both runtime and test dependency locks had no known vulnerabilities in the advisory database at implementation time.
- **Read-only security review:** fixed stale nginx service resolution after API recreation, setup UID/GID mismatches and password/request-size mismatch. No additional actionable auth/session/CSRF or SQLite-lifecycle findings were reported by that review. It is not a penetration test.

## Still required before deployment acceptance

- Run `docker compose up --build -d`, verify health checks and exercise login/logout through the actual nginx edge. Validate non-root bind-mount/secret ownership on the target Linux host, startup/recreation/restarts, runtime Docker DNS and production CSP/asset loading.
- Scan built API/web images and any enabled gateway image for OS/bundled-library vulnerabilities. Dependency audits do not scan container images.
- Configure and test HTTPS before non-loopback LAN/VPN access. Confirm the trusted external origin, forwarded Host, Secure cookie and proxy/network restrictions. This foundation does not include TLS termination.
- Validate actual target desktop/mobile browsers. The local browser smoke was Chromium only, using the development proxy rather than the production edge.
- Collect hardware version/firmware and run the read-only camera diagnostic gate before implementing/enabling live media or physical controls.
- Implement and test recording/media/events/retention. There are no playable clips, HTTP Range endpoints, automatic recordings or motion buffers yet. Motion recording remains unarmed; no storage/retention defaults have been silently chosen.

## Next implementation slice

1. Read-only, opt-in RTSP/ONVIF diagnostics with sanitized output.
2. Private shared media gateway and authenticated browser signaling with real codec tests.
3. Bounded PTZ and snapshots, only after explicit operator hardware testing.
4. Manual server recordings/history, followed by verified native motion events and automatic clips.

Milestone 0 (hardware validation) and milestone 1 (live-view acceptance) in [the plan](implementation-plan.md) remain open.
