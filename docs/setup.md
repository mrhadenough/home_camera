# Setup and development

## What runs today

This is a **camera-free demo foundation**, not an NVR yet. It makes no camera connections or settings changes. It never simulates successful video, recordings, tracking or motor commands. All camera capabilities are `unknown`; controls remain disabled. Empty server history is not camera SD history. `/api/health` reports API process health, not camera availability.

Default services:

- **web:** production React assets and narrowly allowlisted API proxy, loopback port 8080.
- **api:** FastAPI, one operator, SQLite-backed opaque sessions, demo camera adapter. No host port.
- **media:** optional `media-scaffold` profile with an empty go2rtc configuration, no host ports, no browser proxy. It is not needed to use the demo. Do not insert credentials into its tracked config.

## Linux Docker quick start

Install Docker Engine with Compose v2 and Python 3.13+. As your ordinary Linux user, from the project directory:

```sh
python3 scripts/setup.py
docker compose config --quiet
docker compose up --build -d
docker compose ps
```

Open **http://localhost:8080** (use `localhost`, not `127.0.0.1`, because origin checks are exact). Sign in as `admin` using the new **console** password chosen in setup. This is unrelated to the Tapo camera/cloud passwords. Do not send passwords in chat.

Setup creates:

- `.env`: non-secret operator name, exact application origin, UID/GID and loopback web binding.
- `.local/secrets/console_password_hash`: salted scrypt hash, mode `0600`, mounted read-only.
- `.local/data/`: mode `0700`, persistent SQLite session database. There is no recording storage implementation yet.

These paths are ignored by git and Docker build contexts. Keep them private and back up the data deliberately. The API runs as the UID/GID written by setup. Setup rejects mismatched `APP_UID`/`APP_GID` in an existing `.env` or environment; update these to your regular user's IDs (`id -u` / `id -g`). If file ownership differs, fix ownership rather than making secrets world-readable. Run setup before Compose so Docker does not create root-owned bind directories. Rootless Docker/user-namespace remapping may require additional ownership mapping and is not validated yet.

Password reset:

```sh
python3 scripts/setup.py --reset-password
docker compose up -d --force-recreate api
```

The API reloads the mounted secret at startup and revokes existing sessions when the console username or hash changes. Sessions otherwise survive restarts and expire after 12 hours. Logout revokes the current session. At most 20 sessions are retained. Login is limited to 10 attempts per minute globally for this single-operator deployment; restarting the API resets this in-memory limit. Do not scale the API or increase its worker count without replacing that limiter.

Stop without deleting data:

```sh
docker compose down
```

## Network and security boundaries

- Default binding is loopback only. No camera, gateway admin, RTSP or WebRTC port is published. The demo Compose network is internal, with no camera/LAN egress. A reviewed egress/network change is required when the hardware adapter is added.
- Do not expose this deployment to the Internet or forward camera ports. Use a VPN for future remote access.
- Non-loopback application origins must use HTTPS. TLS termination is not included in this foundation. Before LAN/VPN use, configure a trusted HTTPS reverse proxy that preserves the browser Host and Origin; set `APP_ORIGIN` to the exact HTTPS origin without a trailing slash and keep this app reachable only through that proxy. Verify cookies and header behavior. Simply changing `WEB_BIND` does not provide TLS.
- Cookies are HttpOnly, SameSite=Strict and Secure for HTTPS origins. Browser mutations require exact Origin; logout additionally requires the session's CSRF header. No CORS access is enabled. Keep the existing login CSRF check when adding new routes.
- UI assets and health checks are public by necessity; camera/system/history/session data require authentication. No real media endpoints exist yet. Future streaming, playback and download endpoints need their own authorization tests before exposure.
- Console password validation failures never echo submitted values. Access logging is disabled to avoid query/cookie leakage. Do not enable verbose request logging with credentials.
- Containers have read-only root filesystems, dropped capabilities, no-new-privileges and bounded logs. API and edge run non-root. Container images are pinned by tag and digest; Python and npm dependencies are locked. An image vulnerability scan and actual Compose smoke test are still required on the deployment host.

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
