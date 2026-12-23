FROM python:3.13.18-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_PYTHON_DOWNLOADS=never UV_NO_CACHE=1
COPY --from=ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 /uv /usr/local/bin/uv
# Debian security updates are resolved at build time; these OS packages are not
# covered by the Python hash lock. FFmpeg never receives camera credentials.
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml uv.lock ./
# Exact, hash-checked versions from uv.lock; a stale lock fails the build.
RUN uv sync --locked --no-install-project
ENV PATH=/app/.venv/bin:$PATH
COPY camera_console ./camera_console
USER 1000:1000
EXPOSE 8000
CMD ["uvicorn", "camera_console.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-proxy-headers", "--no-access-log", "--timeout-graceful-shutdown", "10", "--ws-max-size", "4096", "--ws-max-queue", "2"]
