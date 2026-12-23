# Dependency choices and update policy

## Foundation choices

- Python **3.13**, FastAPI **0.168.1**, Uvicorn **0.57.0**, websockets **17.4**. Runtime and test dependencies are pinned with hashes in `backend/uv.lock`, managed by [uv](https://docs.astral.sh/uv/). The API image installs them with `uv sync --locked`; its uv binary is pinned by version and digest. The bounded ONVIF adapter uses only the standard library, fixed endpoints and inline SOAP—no runtime WSDL download or unofficial Tapo client.
- React/TypeScript/Vite versions and transitive dependencies are pinned in `frontend/package.json` and `frontend/package-lock.json`. Use `npm ci`, not an unreviewed upgrade during deployment.
- Docker base images are pinned by both tag and multi-platform digest. The private **go2rtc 1.10.0** gateway is also pinned by digest. Its tagged MSE protocol, native TCP RTSP transport, JSON/YAML configuration, disabled logging and bundled FFmpeg were checked against upstream sources.
- FFmpeg is used on demand by the gateway for audio conversion. No server recording process is implemented. An empty generated gateway configuration is inert in default demo mode.

## Licenses

FastAPI, React, Vite and go2rtc use MIT licenses; Python is PSF-licensed; websockets, Uvicorn and nginx use BSD-family licenses; TypeScript is Apache-2.0. Image operating-system packages, transitive libraries and bundled FFmpeg have their own licenses. Review the actual FFmpeg build flags and GPL/LGPL obligations before redistributing media images. Test-only browser/FFmpeg tools are not runtime Python dependencies. This is not a full SBOM or redistribution clearance.

## Audits and upgrades

The initial Python runtime and npm audits found no known dependency vulnerabilities; see [validation status](validation.md). This is a point-in-time database check, not a guarantee of security. Container images have not been scanned in this workspace. Before deployment, run an image scanner such as Trivy against the built images and optional gateway image and resolve findings.

Review dependency changes deliberately; edit `backend/pyproject.toml` and run `uv lock` in `backend/` (`uv lock --upgrade` for newer transitive versions), refresh npm's lockfile, rebuild images and rerun tests/audits. Keep image digests updated, not just tags. Pin any future ONVIF/pytapo release only after checking Python requirements, license, advisories and firmware compatibility.

Sources: [FastAPI on PyPI](https://pypi.org/project/fastapi/), [Uvicorn on PyPI](https://pypi.org/project/uvicorn/), [go2rtc license](https://github.com/AlexxIT/go2rtc/blob/v1.10.0/LICENSE), [tagged go2rtc Dockerfile](https://github.com/AlexxIT/go2rtc/blob/v1.10.0/docker/Dockerfile). Container tags and index digests were queried from Docker Hub during implementation rather than guessed.
