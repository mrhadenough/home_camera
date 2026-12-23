"""Keep the production Nginx allowlist in sync with public API routes.

Direct TestClient and mocked-browser tests bypass this proxy, so they cannot
catch an API route accidentally returning a production-only 404.
"""

from pathlib import Path
import re

import pytest

from camera_console.app import create_app
from camera_console.auth import hash_password
from camera_console.config import Settings


@pytest.fixture(scope="module")
def proxy_locations():
    config = (Path(__file__).resolve().parents[2] / "infra" / "nginx.conf").read_text()
    locations = []
    for match in re.finditer(
        r'^\s*location\s+(=|~)\s+("[^"]+"|\S+)\s*\{\s*\n(.*?)^\s*\}',
        config, re.MULTILINE | re.DOTALL,
    ):
        modifier, pattern, body = match.groups()
        if "proxy_pass http://console_api;" in body:
            locations.append((modifier, pattern.strip('"')))
    assert locations, "No API proxy locations found in production Nginx config"
    return locations


def forwarded(path, locations):
    return any(path == pattern if modifier == "=" else re.search(pattern, path)
               for modifier, pattern in locations)


def test_all_implemented_api_routes_are_forwarded_to_the_api(tmp_path, proxy_locations):
    settings = Settings("http://localhost:8080", "admin", hash_password("test-console-password"),
                        tmp_path / "console.sqlite3")
    app = create_app(settings)
    paths = [route.path for route in app.routes if route.path.startswith("/api/")]
    assert "/api/settings/connection-status" in paths
    for path in paths:
        # The API validates recording IDs; the proxy deliberately permits only
        # opaque server-generated IDs, not arbitrary strings or path fragments.
        concrete = re.sub(r"\{[^}]+\}", "a" * 32, path)
        assert forwarded(concrete, proxy_locations), f"Production proxy blocks implemented route: {path}"


def test_connection_diagnostics_use_the_same_proxy_as_connection_settings(proxy_locations):
    assert forwarded("/api/settings/connections", proxy_locations)
    assert forwarded("/api/settings/connection-status", proxy_locations)


@pytest.mark.parametrize("path", [
    "/api/settings/connection-status/extra",
    "/api/settings/connection-status-secret",
    "/api/settings/arbitrary",
    "/api/settings/connections/extra",
    "/api/streams",
    "/api/ws",
    "/api/config",
    "/api/media",
    "/api/recordings/not-a-recording-id/media",
    "/api/recordings/" + "a" * 32 + "/arbitrary",
])
def test_proxy_still_denies_unimplemented_or_gateway_admin_routes(path, proxy_locations):
    assert not forwarded(path, proxy_locations)


def test_every_console_page_url_serves_the_app_on_refresh():
    root = Path(__file__).resolve().parents[2]
    config = (root / "infra" / "nginx.conf").read_text()
    source = (root / "frontend" / "src" / "App.tsx").read_text()
    paths = re.search(r"const pagePaths\b[^{]*\{([^}]*)\}", source)
    assert paths, "Page paths not found in App.tsx"
    urls = re.findall(r"'(/[^']*)'", paths.group(1))
    assert "/settings" in urls
    for url in urls:
        assert re.search(rf"^\s*location = {re.escape(url)} \{{ try_files /index\.html =404; \}}",
                         config, re.MULTILINE), f"Production returns 404 when refreshing {url}"
