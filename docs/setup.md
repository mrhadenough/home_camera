# Setup and development

## What runs today

Demo mode is the default and makes no camera requests. Optional [live camera setup](live-camera.md) enables authenticated MSE video/audio, browser snapshots/digital zoom and bounded ONVIF controls. [Manual server recording/history and native event history](recordings-events.md) require separate explicit opt-in; motion clips require separate arming; configure tracking in the Tapo app. Capability reports distinguish protocol/operator evidence from independent hardware validation; `/api/health` reports API process health, not camera availability. The optional [ESP32 firewall integration](camera-firewall.md) is independent of camera mode and can restore managed router policy at startup when configured—do not launch a configured app for supposedly camera-free testing.

Default services:

- **web:** production React assets and narrowly allowlisted API proxy, loopback port 8080.
- **api:** FastAPI, one operator, SQLite-backed opaque sessions, demo or opt-in live camera adapter, authenticated WebSocket relay and bounded ONVIF controls. No host port.
- **media:** private go2rtc RTSP/MSE gateway with FFmpeg audio conversion. It waits for the healthy API to generate a matching private gateway configuration, reads only that directory read-only, and has no host ports or generic browser management proxy.

## Linux Docker quick start

Install Make, Docker Engine with Compose v2 and Python 3.13+. As your ordinary Linux user (without `sudo`), from the project directory:

```sh
make up
docker compose ps
```

Open **http://localhost:8080** (use `localhost`, not `127.0.0.1`, because origin checks are exact). Sign in as `admin` using the new **console** password chosen in setup. This is unrelated to the Tapo camera/cloud passwords. Do not send passwords in chat.

`make up` always runs `python3 scripts/setup.py` before `docker compose up --build -d`. On the first run, setup prompts for a new console password. Subsequent runs preserve the hash and `.env` and do not prompt unless the hash is missing. If setup fails, Compose is not run. Setup itself does not install dependencies, start Docker or contact the camera; `make up` builds and starts the containers after setup succeeds. For configuration only, use `make setup` (or `python3 scripts/setup.py`).

Compose is retained to manage the API and web containers, startup health dependencies, secret mounting, persistent storage and networking. Make provides a short entry point; direct `docker compose` commands still work after setup.

Setup creates:

- `.env`: non-secret operator name, exact application origin, UID/GID and loopback web binding.
- `.local/secrets/console_password_hash`: salted scrypt hash, mode `0600`, mounted read-only.
- `.local/secrets/router_password`: optional router administrator password, initially empty, mode `0600`; only used by the configured ESP32 firewall integration.
- `.local/data/`: mode `0700`, persistent sessions/features, event history and recordings. Settings saves private device connections to `console.connections.json` (`0600`); API startup generates `gateway/go2rtc.yaml` (`0600` in a `0700` directory) for media.
- `.local/secrets/cameras/0/`: inert default account/gateway secret files, mode `0600`; explicit camera setup adds immutable live revisions and selects one in `.env`.

These paths are ignored by git and Docker build contexts. Keep them private and back up the data deliberately. The API runs as the UID/GID written by setup. Setup rejects mismatched `APP_UID`/`APP_GID` in an existing `.env` or environment; update these to your regular user's IDs (`id -u` / `id -g`). If file ownership differs, fix ownership rather than making secrets world-readable. Run setup before Compose so Docker does not create root-owned bind directories. Rootless Docker/user-namespace remapping may require additional ownership mapping and is not validated yet.

Password reset:

```sh
python3 scripts/setup.py --reset-password
docker compose up -d --force-recreate api
```

The API reloads the mounted secret at startup and revokes existing sessions when the console username or hash changes. Sessions otherwise survive restarts and expire after 12 hours. Logout revokes the current session. At most 20 sessions are retained. Login is limited to 10 attempts per minute globally for this single-operator deployment; restarting the API resets this in-memory limit. Do not scale the API or increase its worker count without replacing that limiter.

Stop without deleting data:

```sh
make down
```

## Network and security boundaries

- Default binding is loopback only. No camera, gateway admin, RTSP or WebRTC port is published. The web service stays on the internal control network. API (firewall/ONVIF) and media (RTSP) join an egress-capable network; it is not a destination allowlist. Browser live transport is an authenticated same-origin API WebSocket, not direct gateway access.
- Do not expose this deployment to the Internet or forward camera ports. Use a VPN for future remote access.
- Non-loopback application origins require HTTPS by default. TLS termination is not included in this foundation. Prefer a trusted HTTPS reverse proxy that preserves the browser Host and Origin; set `APP_ORIGIN` to the exact HTTPS origin without a trailing slash and keep this app reachable only through that proxy. Verify cookies and header behavior. Simply changing `APP_ORIGIN` to `https://` or changing `WEB_BIND` does not provide TLS. Trusted-LAN HTTP is available only through the explicit opt-in below.
- Cookies are HttpOnly, SameSite=Strict and Secure for HTTPS origins. Browser mutations require exact Origin; logout additionally requires the session's CSRF header. No CORS access is enabled. Keep the existing login CSRF check when adding new routes.
- UI assets and health checks are public; camera/system/history/session data and live media require a valid console session. Password entry is required by default; the explicit passwordless flag below changes bootstrap only, not subsequent session/Origin/CSRF checks.
- Console password validation failures never echo submitted values. Access logging is disabled to avoid query/cookie leakage. Do not enable verbose request logging with credentials.
- Containers have read-only root filesystems, dropped capabilities, no-new-privileges and bounded logs. API and edge run non-root. Container images are pinned by tag and digest; Python and npm dependencies are locked. An image vulnerability scan and actual Compose smoke test are still required on the deployment host.

## Optional passwordless console on loopback / Tailscale

For an already configured console reachable only through your trusted local/Tailscale boundary, set in `.env`:

```dotenv
APP_DISABLE_AUTH=1
WEB_BIND=127.0.0.1
```

Then run **`make up`** to rebuild/recreate the deployment and reload the page. Only literal `1` enables this mode; the committed default is `0`. The UI shows a prominent warning and opens without asking for the console password. **Anyone who can reach the console can view/control the camera and change firewall rules.** The flag does not verify Tailscale identity, and a LAN/public reverse proxy can defeat the loopback binding. Restrict the proxy/listener and tailnet ACLs; do not use public Funnel or WAN forwarding. Prefer Tailscale Serve HTTPS with `APP_ORIGIN` set to the exact browser-facing origin. This flag does not enable HTTP or change bindings by itself.

This skips **console password entry only**, not camera RTSP/ONVIF authentication. Keep the existing private camera credentials and console hash secret (the latter allows restoring normal login). Exact Host/Origin checks, bounded PTZ, real HttpOnly/SameSite session cookies and CSRF checks remain. The browser performs `POST /api/session` with its exact Origin to bootstrap a passwordless session; API clients must do the same, retain its cookie, and send the returned CSRF token for commands. `GET /api/session` never creates sessions. WebSockets still require the session and correct Origin. Ending/expiring a session closes its streams; Reconnect explicitly opens a new passwordless session.

If another tab replaces the browser's cookie during startup, a stale CSRF token is still rejected. Passwordless PTZ/firewall/end-session actions offer **Reconnect** after that rejection; they are not automatically replayed.

To restore password login, set `APP_DISABLE_AUTH=0` and run `make up`. Changing authentication mode revokes old sessions, so passwordless cookies cannot survive re-enabling login.


## Optional trusted-LAN HTTP

**Warning:** HTTP exposes console passwords and session cookies to network interception. Use only on a trusted network; never expose this mode to the Internet. The opt-in does not restrict hostnames or IP addresses to private networks; you must enforce that boundary yourself. HTTPS remains the recommended deployment.

For an existing HTTP reverse proxy such as the homeserver Caddy route, edit `.env`:

```dotenv
APP_ORIGIN=http://tapo-console-web-1.homeserver.local
APP_ALLOW_INSECURE_HTTP=1
```

Only the literal value `1` enables this exception; it defaults to `0`. Keep `WEB_BIND=127.0.0.1` when your existing proxy can already reach the console. For direct LAN access without a proxy, bind to the intended LAN interface and include the published port in `APP_ORIGIN` (for example `http://homeserver.local:8080`).

Apply the updated code and configuration:

```sh
make up
```

Then open the exact HTTP origin configured above. Host and Origin checks, HttpOnly/SameSite cookies, login limits and logout CSRF protection remain enabled. HTTP cookies deliberately lack `Secure`, so login sessions can work without TLS. When switching from HTTPS to HTTP, clear this site's old cookies before logging in to avoid a stale Secure cookie interfering with login.

To disable the exception, set `APP_ALLOW_INSECURE_HTTP=0`, configure a working HTTPS origin/proxy (or return to localhost through SSH), and run `make up` again.

## Optional camera Internet toggle

Open **Settings → Camera & router connections** to enter the router origin, camera AP-side IPv4, and router password. These changes apply immediately. Settings also offers temporary access with server-side restoration, persistent access until manually disabled, and immediate blocking. Defaults remain disabled. See [camera firewall setup and limitations](camera-firewall.md) before enabling it. Camera telemetry and queued uploads can resume as soon as access is allowed.

## Optional live camera and controls

Enter the existing local Camera Account login/password and RTSP/ONVIF endpoints in **Settings → Camera & router connections**, then recreate API and media together as indicated. `make camera-discover` remains a read-only way to find the ESP32 endpoints. Before the first UI connection save, `make camera-connect` can also provision a legacy secret revision. See [Settings/environment migration](settings.md) and [live camera setup](live-camera.md). No camera movements occur during setup or discovery.

## Local development

Use two terminals. First run credential setup as above. Backend:

```sh
python3 -m venv .venv
.venv/bin/pip install --require-hashes -r backend/requirements-test.lock
APP_ORIGIN=http://localhost:5173 \
APP_PASSWORD_HASH_FILE="$PWD/.local/secrets/console_password_hash" \
APP_DATABASE="$PWD/.local/data/dev.sqlite3" \
.venv/bin/uvicorn camera_console.app:create_app --factory --app-dir backend \
  --host 127.0.0.1 --port 8000 --no-access-log
```

Frontend:

```sh
cd frontend
npm ci
npm run dev -- --host 127.0.0.1
```

Open **http://localhost:5173**; Vite proxies `/api` to the loopback backend. The Vite dev server is not a production deployment and does not apply the production edge's CSP headers.

Tests and build:

```sh
PYTHONPATH=backend .venv/bin/pytest backend/tests -q
cd frontend
npm test
npm run build
npm audit
```

Python dependency audit (install `pip-audit` in a tooling environment):

```sh
pip-audit -r backend/requirements.lock --disable-pip
```

## Next hardware-validation gate

Provide the camera hardware version, firmware build, region, microSD/Tapo Care usage, intended browsers, host/storage budget and retention preference. No credentials in the repository or chat. Next work is a read-only, sanitized RTSP/ONVIF diagnostic and then an authenticated media bridge. Pan/tilt and settings writes need an explicit operator-participating test; nothing should move, calibrate, alarm or reset on startup.
