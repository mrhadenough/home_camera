"""Read-only connection diagnostics with fake stores, clocks and transports only."""

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import replace
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import xml.etree.ElementTree as ET

from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest
from websockets.datastructures import Headers
from websockets.exceptions import InvalidStatus
from websockets.http11 import Response

from camera_console.app import create_app
from camera_console.auth import COOKIE, hash_password
from camera_console.camera_config import CameraAccount, write_private
from camera_console.config import Settings
from camera_console.connection_status import ConnectionDiagnostics, ConnectionStatus
from camera_console.connections import ConnectionStore, PrivateConnections
from camera_console.discovery import camera_from_mappings
from camera_console.media import CODECS, FixedGatewayConnect
from camera_console.onvif import OnvifAuthRejected, OnvifClient, OnvifUnavailable, SOAP, TDS
from camera_console.router_firewall import FirewallError, Page, Router


ORIGIN = "http://localhost:8080"
PATH = "/api/settings/connection-status"
PASSWORD = "console-private-password"
MIME = 'video/mp4; codecs="avc1.640029,mp4a.40.2"'
CHECK_IDS = ["configuration", "discovery", "credentials", "video", "control"]
FIELDS = {
    "router_url", "camera_ipv4", "camera_mode", "rtsp_url", "onvif_url",
    "camera_username", "camera_password", "router_password", "transcode_audio",
    "onvif_events_origin",
}
RAW_ERROR = "RAW-DEVICE-ERROR rtsp://local-user:camera-secret@camera.invalid/stream1 router-secret"


def box(kind, payload=b"x"):
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


def live_packets():
    return [json.dumps({"type": "mse", "value": MIME}),
            box(b"ftyp") + box(b"moov"), box(b"moof") + box(b"mdat")]


class FakeGateway:
    def __init__(self):
        self.packets = live_packets()
        self.error = None
        self.connections = []
        self.sent = []

    @asynccontextmanager
    async def connect(self, uri, **kwargs):
        self.connections.append((uri, kwargs))
        if self.error:
            raise self.error
        packets = deque(self.packets)

        async def send(value):
            self.sent.append(json.loads(value))

        async def recv():
            if not packets:
                await asyncio.Event().wait()
            packet = packets.popleft()
            if isinstance(packet, Exception):
                raise packet
            return packet

        yield SimpleNamespace(send=send, recv=recv)


@pytest.fixture
def rig(monkeypatch):
    active = PrivateConnections(
        router_url="", camera_ipv4="", camera_mode="live",
        rtsp_url="rtsp://camera.invalid:8554/stream1",
        onvif_url="http://camera.invalid:2020/onvif/device_service",
        camera_username="local-user", camera_password="camera-secret",
        router_password="router-secret", transcode_audio=True, onvif_events_origin="",
    )
    transport = {"enabled": False, "state": "disabled", "observed_ipv4": None}
    network = SimpleNamespace(status=Mock(side_effect=lambda: dict(transport)),
                              ready=Mock(return_value=True), account=Mock(side_effect=lambda account: account),
                              hostname="")
    store = SimpleNamespace(active=active, value=active.model_copy(deep=True), revision=0,
                            lock=threading.Lock(), network=network, gateway_ready=Mock(return_value=True),
                            save=Mock(side_effect=AssertionError("diagnostics must not save")))
    gateway = FakeGateway()
    media = SimpleNamespace(upstream="ws://gateway.invalid:1984/api/ws?src=camera_" + "a" * 32,
                            connector=gateway.connect)
    onvif = Mock(spec=OnvifClient)
    onvif.check_connection.return_value = None
    factory = Mock(return_value=onvif)
    monkeypatch.setattr("camera_console.connection_status.OnvifClient", factory)
    router = Mock(spec=Router)
    router.page.return_value = Page.parse("<html>mappings unavailable</html>")
    routers = Mock(return_value=router)
    monkeypatch.setattr("camera_console.connection_status.Router", routers)
    diagnostics = ConnectionDiagnostics(store, media)
    diagnostics.video_timeout = 0.05
    return SimpleNamespace(diagnostics=diagnostics, store=store, network=network, transport=transport,
                           gateway=gateway, media=media, onvif=onvif, factory=factory, router=router, routers=routers)


def checks(result):
    assert {"checks"} <= set(result) <= {"checks", "discovered"}
    assert len(result["checks"]) == 5
    assert [item["id"] for item in result["checks"]] == CHECK_IDS
    for item in result["checks"]:
        assert set(item) == {"id", "status", "title", "detail", "fields"}
        assert item["status"] in {"ok", "error", "waiting", "unknown", "optional"}
        assert isinstance(item["title"], str) and item["title"]
        assert isinstance(item["detail"], str) and item["detail"]
        assert isinstance(item["fields"], list)
        assert set(item["fields"]) <= FIELDS
    assert ConnectionStatus.model_validate(result).model_dump(exclude_none=True) == result
    return {item["id"]: item for item in result["checks"]}


def inspect(rig):
    return checks(asyncio.run(rig.diagnostics.status()))


def assert_no_probes(rig):
    rig.store.gateway_ready.assert_not_called()
    rig.factory.assert_not_called()
    assert rig.gateway.connections == []
    rig.store.save.assert_not_called()


def test_exact_five_check_schema_and_success_does_not_claim_hardware_verification(rig):
    result = inspect(rig)
    assert {key: item["status"] for key, item in result.items()} == {
        "configuration": "ok", "discovery": "optional", "credentials": "ok", "video": "ok", "control": "ok",
    }
    assert "browser" in result["video"]["detail"].lower()
    assert any(word in result["video"]["detail"].lower() for word in ("separate", "not", "unverified"))
    assert any(phrase in result["control"]["detail"].lower() for phrase in ("no movement", "not tested"))
    rig.onvif.check_connection.assert_called_once_with()
    for method in (rig.onvif.probe, rig.onvif.move, rig.onvif.stop):
        method.assert_not_called()
    rig.store.save.assert_not_called()


@pytest.mark.parametrize("missing", [
    {"rtsp_url", "camera_username", "camera_password"},
    {"rtsp_url"}, {"camera_username"}, {"camera_password"}, set(),
])
def test_demo_configuration_is_actionable_error_and_highlights_only_missing_fields(rig, missing):
    updates = {"camera_mode": "demo", **{field: "" for field in missing}}
    if "camera_password" in missing:
        updates["camera_password"] = SecretStr("")
    rig.store.active = rig.store.active.model_copy(update=updates)
    rig.store.value = rig.store.active.model_copy(deep=True)
    result = inspect(rig)
    assert result["configuration"]["status"] == "error"
    assert set(result["configuration"]["fields"]) == {"camera_mode", *missing}
    assert result["credentials"]["status"] != "error"
    assert result["video"]["status"] != "ok"
    assert_no_probes(rig)


@pytest.mark.parametrize("updates,changed", [
    ({"camera_password": SecretStr("new-camera-secret")}, {"camera_password"}),
    ({"camera_username": "saved-user", "camera_password": SecretStr("new-camera-secret")},
     {"camera_username", "camera_password"}),
    ({"rtsp_url": "rtsp://camera.invalid:8554/stream2"}, {"rtsp_url"}),
])
def test_saved_pending_configuration_never_probes_or_blames_old_credentials(rig, updates, changed):
    rig.store.value = rig.store.value.model_copy(update=updates)
    rig.onvif.check_connection.side_effect = OnvifAuthRejected(RAW_ERROR)
    rig.gateway.packets = [json.dumps({"type": "error", "value": "401 Unauthorized " + RAW_ERROR})]
    result = inspect(rig)
    assert result["configuration"]["status"] == "waiting"
    assert set(result["configuration"]["fields"]) == changed
    assert result["credentials"]["status"] == "unknown"
    assert result["video"]["status"] == "waiting"
    assert result["control"]["status"] == "unknown"
    assert all(item["status"] != "error" for key, item in result.items() if key != "configuration")
    assert any(word in result["credentials"]["detail"].lower() for word in ("pending", "after", "applied"))
    assert_no_probes(rig)


def test_gateway_missing_active_generation_is_waiting_not_wrong_password(rig):
    rig.store.gateway_ready.return_value = False
    rig.onvif.check_connection.side_effect = OnvifUnavailable(RAW_ERROR)
    result = inspect(rig)
    assert result["configuration"]["status"] == result["video"]["status"] == "waiting"
    assert result["credentials"]["status"] == "unknown"
    assert result["video"]["fields"] == ["rtsp_url"]
    assert any(word in result["video"]["detail"].lower() for word in ("gateway", "video service"))
    assert rig.gateway.connections == []


@pytest.mark.parametrize("message", ["401 Unauthorized", "403 Forbidden", "not authorized", "not_authorised"])
def test_explicit_upstream_camera_auth_error_highlights_camera_account(rig, message):
    rig.gateway.packets = [json.dumps({"type": "error", "value": message + " " + RAW_ERROR})]
    rig.onvif.check_connection.side_effect = OnvifUnavailable(RAW_ERROR)
    result = inspect(rig)
    assert result["configuration"]["status"] == "ok"
    assert result["credentials"]["status"] == result["video"]["status"] == "error"
    assert set(result["video"]["fields"]) == {"camera_username", "camera_password"}
    assert "account" in result["credentials"]["detail"].lower()


@pytest.mark.parametrize("status", [401, 403])
def test_gateway_http_auth_rejection_is_not_camera_auth_rejection(rig, status):
    rig.gateway.error = InvalidStatus(Response(status, "Unauthorized " + RAW_ERROR, Headers()))
    rig.onvif.check_connection.side_effect = OnvifUnavailable(RAW_ERROR)
    result = inspect(rig)
    assert result["configuration"]["status"] == result["video"]["status"] == "waiting"
    assert result["credentials"]["status"] == "unknown"
    assert result["video"]["fields"] == ["rtsp_url"]


@pytest.mark.parametrize("message,video_status,configuration_status", [
    ("stream not found", "waiting", "waiting"),
    ("source does not exist", "waiting", "waiting"),
    ("404 Not Found", "error", "ok"),
    ("connection refused", "error", "ok"),
    ("dial tcp 192.168.1.20:401: connect: connection refused", "error", "ok"),
    ("dial tcp 192.168.1.20:403: connect: connection refused", "error", "ok"),
    ("dial tcp unauthorized.local:554: connect: connection refused", "error", "ok"),
    ("network unreachable", "error", "ok"),
    ("no route to host", "error", "ok"),
    ("RTSP connection timed out", "error", "ok"),
    ("unexpected upstream failure", "unknown", "ok"),
])
def test_missing_mapping_and_connectivity_do_not_mark_password_wrong(rig, message, video_status, configuration_status):
    rig.gateway.packets = [json.dumps({"type": "error", "value": message + " " + RAW_ERROR})]
    rig.onvif.check_connection.side_effect = OSError(RAW_ERROR)
    result = inspect(rig)
    assert result["configuration"]["status"] == configuration_status
    assert result["video"]["status"] == video_status
    assert result["credentials"]["status"] == result["control"]["status"] == "unknown"
    assert result["video"]["fields"] == ["rtsp_url"]


@pytest.mark.parametrize("error,status", [
    (OSError(RAW_ERROR), "error"), (EOFError(RAW_ERROR), "error"),
    (TimeoutError(RAW_ERROR), "waiting"), (ValueError(RAW_ERROR), "unknown"),
])
def test_transport_errors_are_not_credential_rejections(rig, error, status):
    rig.gateway.error = error
    rig.store.active = rig.store.active.model_copy(update={"onvif_url": ""})
    rig.store.value = rig.store.active.model_copy(deep=True)
    result = inspect(rig)
    assert result["video"]["status"] == status
    assert result["credentials"]["status"] == "unknown"
    assert result["control"]["status"] == "optional"
    rig.factory.assert_not_called()


@pytest.mark.parametrize("state,expected", [
    ("starting", "waiting"), ("changed", "waiting"), ("stale", "error"),
    ("unavailable", "error"), ("ambiguous", "error"),
])
def test_unready_named_router_skips_camera_requests_without_blaming_credentials(rig, state, expected):
    rig.store.active = rig.store.active.model_copy(update={"router_url": "http://192.168.1.46", "camera_ipv4": "192.168.4.2"})
    rig.store.value = rig.store.active.model_copy(deep=True)
    rig.network.hostname = "esp32-nat-router.local"
    rig.transport.update(enabled=True, state=state)
    rig.network.ready.return_value = False
    result = inspect(rig)
    assert result["discovery"]["status"] == expected
    assert not {"camera_username", "camera_password"} & set(result["discovery"]["fields"])
    assert result["video"]["status"] == "waiting"
    assert result["credentials"]["status"] == result["control"]["status"] == "unknown"
    assert_no_probes(rig)
    rig.routers.assert_not_called()
    assert "router_url" not in result["discovery"]["fields"]


def test_current_named_transport_alone_does_not_claim_camera_or_mapping_discovery(rig):
    rig.transport.update(enabled=True, state="ready", observed_ipv4="192.0.2.4")
    result = inspect(rig)
    assert result["discovery"]["status"] == "optional"
    assert "does not require" in result["discovery"]["detail"].lower()
    rig.routers.assert_not_called()
    assert rig.gateway.connections


@pytest.mark.parametrize("combined", [False, True])
def test_live_video_requires_h264_initialization_and_media_fragments(rig, combined):
    rig.onvif.check_connection.side_effect = OnvifUnavailable(RAW_ERROR)
    if combined:
        rig.gateway.packets = [live_packets()[0], b"".join(live_packets()[1:])]
    result = inspect(rig)
    assert result["video"]["status"] == result["credentials"]["status"] == "ok"
    uri, options = rig.gateway.connections[0]
    assert uri == rig.media.upstream
    assert options["proxy"] is None and options["compression"] is None
    assert 0 < options["open_timeout"] <= 2 and 0 < options["close_timeout"] <= 0.25
    assert options["max_size"] <= 4 * 1024 * 1024 and options["max_queue"] <= 2
    assert rig.gateway.sent == [{"type": "mse", "value": ",".join(sorted(CODECS))}]
    assert "camera-secret" not in uri and "local-user" not in uri


def test_initialization_without_live_fragments_times_out_without_claiming_video_or_credentials(rig):
    rig.gateway.packets = live_packets()[:2]
    rig.onvif.check_connection.side_effect = OnvifUnavailable(RAW_ERROR)
    result = inspect(rig)
    assert result["video"]["status"] == "waiting"
    assert result["credentials"]["status"] == "unknown"


@pytest.mark.parametrize("packets", [
    [box(b"ftyp") + box(b"moov") + box(b"moof") + box(b"mdat")],  # No MIME negotiation.
    [live_packets()[0], b"ftyp moov moof mdat", *[b"invalid"] * 6],
    [live_packets()[0], box(b"ftyp") + box(b"moov"), box(b"moof") + b"\x00\x00\xff\xffmdatx", *[b"bad"] * 5],
    [json.dumps({"type": "mse", "value": 'video/mp4; codecs="hvc1.1.6.L153.B0"'})],
    ["not-json " + RAW_ERROR], [json.dumps([RAW_ERROR])],
])
def test_malformed_or_unsupported_media_never_counts_as_live_or_authenticated(rig, packets):
    rig.gateway.packets = packets
    rig.onvif.check_connection.side_effect = OnvifUnavailable(RAW_ERROR)
    result = inspect(rig)
    assert result["video"]["status"] in {"error", "unknown", "waiting"}
    assert result["credentials"]["status"] == "unknown"


@pytest.mark.parametrize("outcome,control_status,credential_status", [
    (None, "ok", "ok"),
    (OnvifAuthRejected(RAW_ERROR), "error", "error"),
    (OnvifUnavailable(RAW_ERROR), "unknown", "unknown"),
    (OSError(RAW_ERROR), "unknown", "unknown"),
    (TimeoutError(RAW_ERROR), "unknown", "unknown"),
])
def test_onvif_accepted_rejected_and_unknown_are_distinguished(rig, outcome, control_status, credential_status):
    rig.gateway.error = OSError(RAW_ERROR)
    rig.onvif.check_connection.side_effect = outcome
    result = inspect(rig)
    assert result["control"]["status"] == control_status
    assert result["credentials"]["status"] == credential_status
    rig.factory.assert_called_once_with(rig.store.active.onvif_url, "local-user", "camera-secret")
    assert rig.onvif.network_ready is rig.network.ready
    if control_status == "error":
        assert set(result["control"]["fields"]) == {"onvif_url", "camera_username", "camera_password"}


@pytest.mark.parametrize("rejected_service", ["video", "control"])
def test_explicit_auth_rejection_takes_precedence_over_other_service_success(rig, rejected_service):
    if rejected_service == "video":
        rig.gateway.packets = [json.dumps({"type": "error", "value": "401 Unauthorized"})]
    else:
        rig.onvif.check_connection.side_effect = OnvifAuthRejected(RAW_ERROR)
    result = inspect(rig)
    assert result[rejected_service]["status"] == result["credentials"]["status"] == "error"
    assert result["control" if rejected_service == "video" else "video"]["status"] == "ok"


def test_onvif_uses_current_network_account_without_following_discovered_authorities(rig):
    account = CameraAccount("rtsp://192.0.2.4:8554/stream1", "local-user", "camera-secret",
                            "http://192.0.2.4:2020/onvif/device_service")
    rig.network.account.side_effect = None
    rig.network.account.return_value = account
    result = inspect(rig)
    assert result["control"]["status"] == "ok"
    rig.network.account.assert_called_once_with(rig.store.active.account())
    rig.factory.assert_called_once_with(account.onvif_url, account.username, account.password)


@pytest.fixture
def clock(monkeypatch):
    value = SimpleNamespace(now=100.0)
    # Replace this module's clock, not the global clock used by asyncio deadlines.
    monkeypatch.setattr("camera_console.connection_status.time", SimpleNamespace(monotonic=lambda: value.now))
    return value


def test_cache_singleflight_expiration_and_defensive_copies(rig, clock, monkeypatch):
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        original = rig.diagnostics.inspect

        async def held(snapshot):
            entered.set()
            await release.wait()
            return await original(snapshot)

        probe = AsyncMock(side_effect=held)
        monkeypatch.setattr(rig.diagnostics, "inspect", probe)
        first = asyncio.create_task(rig.diagnostics.status())
        await asyncio.wait_for(entered.wait(), 1)
        followers = [asyncio.create_task(rig.diagnostics.status()) for _ in range(7)]
        await asyncio.sleep(0)
        assert probe.await_count == 1
        release.set()
        results = await asyncio.gather(first, *followers)
        assert all(result == results[0] for result in results)
        results[0]["checks"][0]["fields"].append("router_password")
        results[0]["checks"][0]["status"] = "error"
        assert checks(results[1])["configuration"]["status"] == "ok"
        clock.now += 4.99
        cached = checks(await rig.diagnostics.status())
        assert cached["configuration"]["status"] == "ok"
        assert "router_password" not in cached["configuration"]["fields"]
        assert probe.await_count == 1 and len(rig.gateway.connections) == 1
        clock.now += 0.02
        checks(await rig.diagnostics.status())
        assert probe.await_count == 2 and len(rig.gateway.connections) == 2

    asyncio.run(scenario())


@pytest.mark.parametrize("service", ["video", "control"])
def test_auth_error_cache_lasts_sixty_seconds_but_revision_invalidates_immediately(rig, clock, service):
    if service == "video":
        rig.gateway.packets = [json.dumps({"type": "error", "value": "401 Unauthorized"})]
    else:
        rig.onvif.check_connection.side_effect = OnvifAuthRejected(RAW_ERROR)

    async def scenario():
        assert checks(await rig.diagnostics.status())["credentials"]["status"] == "error"
        for elapsed in (15, 30, 45, 59.99):
            clock.now = 100 + elapsed
            assert checks(await rig.diagnostics.status())["credentials"]["status"] == "error"
            assert rig.store.gateway_ready.call_count == 1
            assert rig.onvif.check_connection.call_count == 1
        clock.now = 160.01
        checks(await rig.diagnostics.status())
        assert rig.store.gateway_ready.call_count == 2
        assert rig.onvif.check_connection.call_count == 2
        # A coordinated activation has changed both active settings and revision.
        rig.store.value = rig.store.value.model_copy(update={"camera_password": SecretStr("replacement-secret")})
        rig.store.active = rig.store.value.model_copy(deep=True)
        rig.store.revision += 1
        rig.gateway.packets = live_packets()
        rig.onvif.check_connection.side_effect = None
        assert checks(await rig.diagnostics.status())["credentials"]["status"] == "ok"
        assert rig.store.gateway_ready.call_count == 3
        assert rig.onvif.check_connection.call_count == 3

    asyncio.run(scenario())


def test_save_invalidates_cached_old_auth_error_before_probe_of_pending_settings(rig, clock):
    rig.gateway.packets = [json.dumps({"type": "error", "value": "401 Unauthorized"})]

    async def scenario():
        assert checks(await rig.diagnostics.status())["credentials"]["status"] == "error"
        rig.store.value = rig.store.value.model_copy(update={"camera_password": SecretStr("replacement-secret")})
        rig.store.revision += 1
        result = checks(await rig.diagnostics.status())
        assert result["configuration"]["status"] == "waiting"
        assert result["credentials"]["status"] == "unknown"
        assert rig.store.gateway_ready.call_count == 1
        assert len(rig.gateway.connections) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("change", [
    {"state": "changed", "enabled": True}, {"observed_ipv4": "192.0.2.5"},
])
def test_network_snapshot_change_invalidates_cached_result(rig, clock, monkeypatch, change):
    probe = AsyncMock(wraps=rig.diagnostics.inspect)
    monkeypatch.setattr(rig.diagnostics, "inspect", probe)

    async def scenario():
        checks(await rig.diagnostics.status())
        rig.transport.update(change)
        checks(await rig.diagnostics.status())
        assert probe.await_count == 2

    asyncio.run(scenario())


def test_revision_change_during_singleflight_never_returns_or_starts_stale_camera_probe(rig, monkeypatch):
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        original = rig.diagnostics.inspect

        async def held(snapshot):
            result = await original(snapshot)
            entered.set()
            await release.wait()
            return result

        probe = AsyncMock(side_effect=held)
        monkeypatch.setattr(rig.diagnostics, "inspect", probe)
        old = asyncio.create_task(rig.diagnostics.status())
        await asyncio.wait_for(entered.wait(), 1)
        rig.store.revision += 1
        rig.store.value = rig.store.value.model_copy(update={"camera_password": SecretStr("replacement-secret")})
        while_old_is_running = checks(await rig.diagnostics.status())
        assert while_old_is_running["configuration"]["status"] == "waiting"
        assert while_old_is_running["credentials"]["status"] == "unknown"
        assert probe.await_count == 1
        release.set()
        stale = checks(await old)
        assert stale["configuration"]["status"] == "waiting"
        assert stale["credentials"]["status"] == "unknown"
        current = checks(await rig.diagnostics.status())
        assert current["configuration"]["fields"] == ["camera_password"]
        assert current["credentials"]["status"] == "unknown"
        assert len(rig.gateway.connections) == 1

    asyncio.run(scenario())


def test_cancelled_refresh_waiter_does_not_cancel_shared_probe(rig, monkeypatch):
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        original = rig.diagnostics.inspect

        async def held(snapshot):
            entered.set()
            await release.wait()
            return await original(snapshot)

        monkeypatch.setattr(rig.diagnostics, "inspect", AsyncMock(side_effect=held))
        first = asyncio.create_task(rig.diagnostics.status())
        await asyncio.wait_for(entered.wait(), 1)
        follower = asyncio.create_task(rig.diagnostics.status())
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        release.set()
        assert checks(await follower)["video"]["status"] == "ok"
        assert len(rig.gateway.connections) == 1

    asyncio.run(scenario())


def test_busy_store_lock_returns_five_checks_without_probes_or_blocking(rig):
    with rig.store.lock:
        result = inspect(rig)
    assert result["configuration"]["status"] == "waiting"
    assert result["credentials"]["status"] == "unknown"
    assert_no_probes(rig)


def test_bounded_control_timeout_reuses_worker_instead_of_spawning_more(rig):
    entered, release = threading.Event(), threading.Event()
    calls = Mock()

    def blocked():
        calls()
        entered.set()
        release.wait(2)
        return "ok"

    async def scenario():
        try:
            assert await rig.diagnostics.bounded_thread("control", blocked, 0.01, "unknown") == "unknown"
            assert await asyncio.to_thread(entered.wait, 1)
            assert await rig.diagnostics.bounded_thread("control", blocked, 0.01, "unknown") == "unknown"
            calls.assert_called_once_with()
        finally:
            release.set()
            if "control" in rig.diagnostics._workers:
                await rig.diagnostics._workers["control"]

    asyncio.run(scenario())


@pytest.mark.parametrize("status", [200, 401, 403, 500])
def test_real_onvif_read_only_device_request_classifies_http_results(rig, monkeypatch, caplog, status):
    client = OnvifClient(rig.store.active.onvif_url, "local-user", "camera-secret")
    marker = object()
    client._motion = marker
    client._unknown = client._stop_failed = True
    response = (f'<s:Envelope xmlns:s="{SOAP}"><s:Body><d:GetDeviceInformationResponse xmlns:d="{TDS}">'
                '<d:Model>RAW-DEVICE-ERROR</d:Model></d:GetDeviceInformationResponse></s:Body></s:Envelope>').encode()
    def respond(path, body, *args):
        operation = ET.fromstring(body).find(f"{{{SOAP}}}Body")[0]
        if operation.tag == f"{{{TDS}}}GetSystemDateAndTime":
            clock = (f'<s:Envelope xmlns:s="{SOAP}"><s:Body><d:GetSystemDateAndTimeResponse xmlns:d="{TDS}" '
                     'xmlns:t="http://www.onvif.org/ver10/schema"><d:SystemDateAndTime><t:UTCDateTime>'
                     '<t:Date><t:Year>2020</t:Year><t:Month>1</t:Month><t:Day>2</t:Day></t:Date>'
                     '<t:Time><t:Hour>3</t:Hour><t:Minute>4</t:Minute><t:Second>5</t:Second></t:Time>'
                     '</t:UTCDateTime></d:SystemDateAndTime></d:GetSystemDateAndTimeResponse></s:Body></s:Envelope>')
            return 200, "", clock.encode()
        # Authentication timestamps must use the camera's isolated clock, not the
        # host's time, so correct credentials don't become a false login error.
        created = next(el.text for el in ET.fromstring(body).iter() if el.tag.endswith("}Created"))
        assert created.startswith("2020-01-02T03:04:")
        return status, 'Digest realm="camera", nonce="fixture", qop="auth"', response if status == 200 else RAW_ERROR.encode()
    exchange = Mock(side_effect=respond)
    monkeypatch.setattr(client, "_exchange", exchange)
    rig.factory.return_value = client
    rig.gateway.error = OSError(RAW_ERROR)
    result = inspect(rig)
    expected = "ok" if status == 200 else "error" if status in {401, 403} else "unknown"
    assert result["control"]["status"] == result["credentials"]["status"] == expected
    assert exchange.call_count == (3 if status == 401 else 2)
    for call in exchange.call_args_list:
        path, body = call.args[:2]
        assert path == "/onvif/device_service"
        operation = ET.fromstring(body).find(f"{{{SOAP}}}Body")[0]
        assert operation.tag in {f"{{{TDS}}}GetSystemDateAndTime", f"{{{TDS}}}GetDeviceInformation"}
    assert client._motion is marker and client._unknown and client._stop_failed
    for secret in ("camera-secret", "router-secret", "RAW-DEVICE-ERROR", "camera.invalid"):
        assert secret not in json.dumps(result) + caplog.text


def test_fixed_gateway_connector_never_follows_redirects():
    error = InvalidStatus(Response(302, "Found", Headers({"Location": "http://other.invalid/private"})))
    assert FixedGatewayConnect("ws://gateway.invalid:1984/api/ws").process_redirect(error) is error


@pytest.fixture
def api_settings(tmp_path, monkeypatch):
    # Lifecycle pairing must not touch the real fixed gateway either.
    monkeypatch.setattr(ConnectionStore, "gateway_ready", lambda self: True)
    account = tmp_path / "camera.json"
    write_private(account, CameraAccount("rtsp://camera.invalid:8554/stream1", "local-user", "camera-secret",
                                        "http://camera.invalid:2020/onvif/device_service").private_json())
    secret = tmp_path / "router-password"
    write_private(secret, "router-secret\n")
    return Settings(ORIGIN, "admin", hash_password(PASSWORD), tmp_path / "sessions.sqlite3",
                    camera_mode="live", camera_account_file=account, router_password_file=secret)


def sign_in(client, disabled=False):
    response = (client.post("/api/session", headers={"Origin": ORIGIN}) if disabled else
                client.post("/api/login", json={"username": "admin", "password": PASSWORD},
                            headers={"Origin": ORIGIN}))
    assert response.status_code == 200
    return {"Origin": ORIGIN, "X-CSRF-Token": response.json()["csrf_token"]}


@pytest.mark.parametrize("disabled", [False, True])
def test_api_requires_session_is_get_only_and_does_not_mutate_configuration(api_settings, rig, monkeypatch, disabled):
    app = create_app(replace(api_settings, disable_auth=disabled))
    app.state.media_relay.connector = rig.gateway.connect
    app.state.connection_diagnostics.video_timeout = 0.05
    with TestClient(app, base_url=ORIGIN) as client:
        # Do not let a GET bootstrap an auth-disabled session.
        assert client.get(PATH).status_code == 401
        assert COOKIE not in client.cookies
        assert rig.gateway.connections == []
        rig.factory.assert_not_called()
        headers = sign_in(client, disabled)
        store = app.state.connections
        before = store.value.model_dump()
        active = store.active.model_dump()
        revision = store.revision
        files = {path: path.read_bytes() for path in api_settings.database.parent.rglob("*")
                 if path.is_file() and path.suffix != ".sqlite3" and not path.name.endswith(("-wal", "-shm"))}
        save = Mock(side_effect=AssertionError("GET must not persist configuration"))
        monkeypatch.setattr(store, "save", save)
        guards = []
        for service, method in ((app.state.firewall, "change"), (app.state.recordings, "change"),
                                (app.state.media_relay.camera.onvif, "probe"),
                                (app.state.media_relay.camera.onvif, "move"),
                                (app.state.media_relay.camera.onvif, "stop")):
            guard = Mock(side_effect=AssertionError("GET must be read only"))
            monkeypatch.setattr(service, method, guard)
            guards.append(guard)
        response = client.get(PATH)  # No mutation Origin or CSRF header is needed for a read.
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert "set-cookie" not in response.headers
        assert checks(response.json())["video"]["status"] == "ok"
        assert store.value.model_dump() == before and store.active.model_dump() == active
        assert store.revision == revision
        assert {path: path.read_bytes() for path in files} == files
        save.assert_not_called()
        for guard in guards:
            guard.assert_not_called()
        for method in (client.post, client.put, client.patch, client.delete):
            assert method(PATH, headers=headers).status_code == 405
        assert len(rig.gateway.connections) == 1
        assert client.post("/api/logout", headers=headers).status_code == 204
        assert client.get(PATH).status_code == 401
        assert len(rig.gateway.connections) == 1


def test_api_save_immediately_invalidates_cached_auth_error_without_testing_old_account(api_settings, rig):
    app = create_app(api_settings)
    app.state.media_relay.connector = rig.gateway.connect
    rig.gateway.packets = [json.dumps({"type": "error", "value": "401 Unauthorized " + RAW_ERROR})]
    with TestClient(app, base_url=ORIGIN) as client:
        headers = sign_in(client)
        assert checks(client.get(PATH).json())["credentials"]["status"] == "error"
        settings = client.get("/api/settings/connections").json()
        values = {**settings["values"], "camera_password": "replacement-secret", "router_password": None}
        saved = client.put("/api/settings/connections", json=values,
                           headers={**headers, "If-Match": str(settings["revision"])})
        assert saved.status_code == 200 and saved.json()["restart_required"]
        assert saved.json()["revision"] == settings["revision"] + 1
        current = checks(client.get(PATH).json())
        assert current["configuration"]["status"] == "waiting"
        assert current["configuration"]["fields"] == ["camera_password"]
        assert current["credentials"]["status"] == "unknown"
        assert current["video"]["status"] == "waiting"
        assert current["control"]["status"] == "unknown"
        assert len(rig.gateway.connections) == 1
        rig.onvif.check_connection.assert_called_once_with()



@pytest.mark.parametrize("kind", ["upstream-auth", "upstream-error", "gateway-exception", "onvif-exception"])
def test_api_redacts_secrets_wire_payloads_and_raw_exceptions(api_settings, rig, caplog, kind):
    app = create_app(api_settings)
    app.state.media_relay.connector = rig.gateway.connect
    app.state.connection_diagnostics.video_timeout = 0.05
    if kind.startswith("upstream"):
        rig.gateway.packets = [json.dumps({"type": "error", "value":
                                          ("401 Unauthorized " if kind == "upstream-auth" else "500 ") + RAW_ERROR})]
    elif kind == "gateway-exception":
        rig.gateway.error = OSError(RAW_ERROR)
    else:
        rig.onvif.check_connection.side_effect = RuntimeError(RAW_ERROR)
    with TestClient(app, base_url=ORIGIN) as client:
        sign_in(client)
        response = client.get(PATH)
        assert response.status_code == 200
        checks(response.json())
        for secret in (PASSWORD, "camera-secret", "router-secret", "local-user", "RAW-DEVICE-ERROR",
                       "camera.invalid", "rtsp://", "Traceback"):
            assert secret not in response.text + caplog.text


@pytest.fixture
def mapped_rig(rig):
    # The policy address intentionally differs from the watcher's live address.
    rig.store.value = rig.store.value.model_copy(update={
        "router_url": "http://192.168.1.46", "camera_ipv4": "192.168.4.2",
    })
    rig.network.hostname = "esp32-nat-router.local"
    rig.transport.update(enabled=True, state="ready", observed_ipv4="192.168.1.42")
    rig.router.page.return_value = mapping_page()
    return rig


def mapping_page(rows=None):
    page = Page()
    page.tables = [
        [["MAC Address", "IP Address", "Device Name"],
         ["58:D8:12:26:A5:DD", "192.168.4.2", "C200C"]],
        [["Interface", "Protocol", "Ext. Port", "Internal IP", "Int. Port"], *(
            rows if rows is not None else [
                ["STA", "TCP", "9554", "C200C", "554"],
                ["STA", "TCP", "9020", "C200C", "2020"],
                ["STA", "TCP", "9024", "C200C", "1024"],
            ])],
    ]
    return page


DETECTED = {
    "camera_ipv4": "192.168.4.2", "rtsp_url": "rtsp://esp32-nat-router.local:9554/stream1",
    "onvif_url": "http://esp32-nat-router.local:9020/onvif/device_service",
    "onvif_events_origin": "http://esp32-nat-router.local:9024",
}
LOGIN_REQUIRED = "Router login required. Set ESP32_ROUTER_PASSWORD or use --ask-password."
LOGIN_REJECTED = "Router login failed or is rate-limited; check the password."


def test_mapping_discovery_uses_saved_credentials_but_returns_effective_transport_urls(mapped_rig, monkeypatch):
    rig = mapped_rig
    rig.store.value = rig.store.value.model_copy(update={"router_password": SecretStr("new-router-secret")})
    parser = Mock(wraps=camera_from_mappings)
    monkeypatch.setattr("camera_console.connection_status.camera_from_mappings", parser)
    result = asyncio.run(rig.diagnostics.status())
    assert checks(result)["discovery"]["status"] == "ok"
    assert result["discovered"] == DETECTED
    rig.routers.assert_called_once_with("http://192.168.1.46", password="new-router-secret", timeout=2,
                                        connect_host="esp32-nat-router.local")
    assert rig.router.network_ready is rig.network.ready
    rig.router.page.assert_called_once_with("/mappings")
    parser.assert_called_once_with(rig.router.page.return_value, "http://esp32-nat-router.local", "192.168.4.2")
    assert "192.168.1.46" not in json.dumps(result)
    assert rig.store.value.router_url == "http://192.168.1.46"
    assert "192.168.1.42" not in json.dumps(result)
    assert "router_url" not in checks(result)["configuration"]["fields"]
    rig.router.rules.assert_not_called()
    rig.router.request.assert_not_called()
    rig.router.add.assert_not_called()
    rig.router.delete.assert_not_called()
    rig.store.save.assert_not_called()


@pytest.mark.parametrize("mode,pending", [("demo", False), ("live", True)])
def test_discovery_runs_in_demo_and_with_pending_camera_setup(mapped_rig, mode, pending):
    rig = mapped_rig
    rig.store.active = rig.store.active.model_copy(update={"camera_mode": mode})
    rig.store.value = rig.store.value.model_copy(update={"camera_mode": mode})
    if pending:
        rig.store.value = rig.store.value.model_copy(update={"camera_password": SecretStr("next-camera-secret")})
    result = asyncio.run(rig.diagnostics.status())
    assert checks(result)["discovery"]["status"] == "ok"
    assert result["discovered"] == DETECTED
    assert_no_probes(rig)
    rig.router.page.assert_called_once_with("/mappings")


@pytest.mark.parametrize("password,error,word", [("", LOGIN_REQUIRED, "required"),
                                                  ("bad-password", LOGIN_REJECTED, "rejected")])
@pytest.mark.parametrize("live", [False, True])
def test_router_auth_required_and_rejected_are_distinct_and_optional_for_working_video(mapped_rig, password, error, word, live):
    rig = mapped_rig
    rig.store.value = rig.store.value.model_copy(update={"router_password": SecretStr(password)})
    rig.router.page.side_effect = FirewallError(error)
    if not live:
        rig.gateway.error = OSError(RAW_ERROR)
    result = asyncio.run(rig.diagnostics.status())
    discovery = checks(result)["discovery"]
    assert discovery["status"] == ("optional" if live else "error")
    assert discovery["fields"] == ([] if live else ["router_password"])
    assert word in discovery["detail"].lower() or (live and "optional" in discovery["detail"].lower())
    assert "discovered" not in result
    assert "router_url" not in discovery["fields"]
    assert checks(result)["credentials"]["status"] == "ok"  # Camera auth is independent.
    assert rig.routers.call_args.kwargs["password"] == (password or None)


@pytest.mark.parametrize("password", ["", "router-secret"])
def test_login_pages_never_become_detected_endpoints(mapped_rig, password):
    rig = mapped_rig
    rig.store.value = rig.store.value.model_copy(update={"router_password": SecretStr(password)})
    page = mapping_page()
    page.login = True
    rig.router.page.return_value = page
    rig.gateway.error = OSError(RAW_ERROR)
    result = asyncio.run(rig.diagnostics.status())
    assert checks(result)["discovery"]["fields"] == ["router_password"]
    assert "discovered" not in result


def test_unprotected_configured_router_does_not_require_a_password(mapped_rig):
    rig = mapped_rig
    rig.store.value = rig.store.value.model_copy(update={"router_password": SecretStr("")})
    result = asyncio.run(rig.diagnostics.status())
    assert result["discovered"] == DETECTED
    assert checks(result)["discovery"]["status"] == "ok"
    assert rig.routers.call_args.kwargs["password"] is None


@pytest.mark.parametrize("error", [FirewallError(RAW_ERROR), FirewallError("401 Unauthorized " + RAW_ERROR),
                                   FirewallError("Named router transport is not current; no request sent."),
                                   OSError(RAW_ERROR), TimeoutError(RAW_ERROR), ValueError(RAW_ERROR)])
def test_router_unavailable_never_highlights_password_or_exposes_exception(mapped_rig, error, caplog):
    rig = mapped_rig
    rig.router.page.side_effect = error
    rig.gateway.error = OSError(RAW_ERROR)
    result = asyncio.run(rig.diagnostics.status())
    discovery = checks(result)["discovery"]
    assert discovery["status"] == "error" and discovery["fields"] == []
    assert "could not be read" in discovery["detail"]
    assert "discovered" not in result
    assert RAW_ERROR not in json.dumps(result) + caplog.text


@pytest.mark.parametrize("rows,ambiguous", [
    ([], False),
    ([["STA", "TCP", "9554", "192.168.4.3", "554"]], False),  # Saved selector must be respected.
    ([["STA", "TCP", "9554", "unresolved-name", "554"]], False),
    ([["STA", "TCP", "9554", "C200C", "554"], ["STA", "TCP", "8554", "C200C", "554"]], True),
    ([["STA", "TCP", "9554", "C200C", "554"], ["STA", "TCP", "9020", "C200C", "2020"],
      ["STA", "TCP", "8020", "C200C", "2020"]], True),
])
def test_missing_malformed_or_ambiguous_mappings_are_not_guessed(mapped_rig, rows, ambiguous):
    rig = mapped_rig
    rig.router.page.return_value = mapping_page(rows)
    rig.gateway.error = OSError(RAW_ERROR)
    result = asyncio.run(rig.diagnostics.status())
    discovery = checks(result)["discovery"]
    assert discovery["status"] == "error"
    assert discovery["fields"] == ["camera_ipv4", "rtsp_url"]
    assert ("ambiguous" in discovery["detail"]) == ambiguous
    assert "discovered" not in result


def test_rtsp_only_mapping_returns_empty_optional_control_endpoints(mapped_rig):
    rig = mapped_rig
    rig.router.page.return_value = mapping_page([["STA", "TCP", "9554", "C200C", "554"]])
    result = asyncio.run(rig.diagnostics.status())
    assert result["discovered"] == {**DETECTED, "onvif_url": "", "onvif_events_origin": ""}


@pytest.mark.parametrize("rejected", [False, True])
def test_router_cache_is_independent_of_five_second_camera_poll_and_keyed_by_revision(mapped_rig, clock, rejected):
    rig = mapped_rig
    if rejected:
        rig.router.page.side_effect = FirewallError(LOGIN_REJECTED)
        rig.gateway.error = OSError(RAW_ERROR)

    async def scenario():
        first = await rig.diagnostics.status()
        for elapsed in (15, 30, 45, 59.99):
            clock.now = 100 + elapsed
            result = await rig.diagnostics.status()
            assert result.get("discovered") == first.get("discovered")
            rig.router.page.assert_called_once_with("/mappings")
        assert rig.store.gateway_ready.call_count == 5
        # Watcher observations invalidate camera checks, not the login cooldown.
        rig.transport["observed_ipv4"] = "192.168.1.43"
        await rig.diagnostics.status()
        assert rig.router.page.call_count == 1
        clock.now = 165.01  # Also expire the last five-second camera snapshot.
        await rig.diagnostics.status()
        assert rig.router.page.call_count == 2
        rig.store.revision += 1
        rig.store.value = rig.store.value.model_copy(update={"router_password": SecretStr("replacement-router-secret")})
        rig.router.page.side_effect = None
        result = await rig.diagnostics.status()
        assert result["discovered"] == DETECTED
        assert rig.router.page.call_count == 3
        assert rig.routers.call_args.kwargs["password"] == "replacement-router-secret"

    asyncio.run(scenario())


def test_router_timeout_retains_worker_and_caches_late_completion(mapped_rig, clock):
    rig = mapped_rig
    rig.diagnostics.discovery_timeout = 0.01
    entered, release = threading.Event(), threading.Event()

    def blocked(path):
        assert path == "/mappings"
        entered.set()
        release.wait(2)
        return mapping_page()

    rig.router.page.side_effect = blocked

    async def scenario():
        try:
            first = await asyncio.wait_for(rig.diagnostics.status(), 0.5)
            assert "discovered" not in first
            assert checks(first)["video"]["status"] == "ok"
            assert entered.is_set()
            for _ in range(3):
                clock.now += 15
                await asyncio.wait_for(rig.diagnostics.status(), 0.5)
            rig.router.page.assert_called_once_with("/mappings")
            release.set()
            await rig.diagnostics._workers["discovery"]
            clock.now += 15
            late = await rig.diagnostics.status()
            assert late["discovered"] == DETECTED
            late["discovered"]["rtsp_url"] = "rtsp://unsaved.invalid/stream1"
            clock.now += 15
            assert (await rig.diagnostics.status())["discovered"] == DETECTED
            rig.router.page.assert_called_once_with("/mappings")
        finally:
            release.set()
            await rig.diagnostics.close()

    asyncio.run(scenario())


def test_old_retained_router_worker_cannot_publish_endpoints_after_revision_change(mapped_rig, clock, monkeypatch):
    rig = mapped_rig
    rig.diagnostics.discovery_timeout = 0.01
    release = threading.Event()

    def blocked(path):
        release.wait(2)
        return mapping_page()

    rig.router.page.side_effect = blocked

    async def scenario():
        try:
            assert "discovered" not in await rig.diagnostics.status()
            waiting = asyncio.Event()
            bounded_thread = rig.diagnostics.bounded_thread

            async def retained(name, *args):
                if name == "discovery":
                    waiting.set()
                return await bounded_thread(name, *args)

            monkeypatch.setattr(rig.diagnostics, "bounded_thread", retained)
            rig.store.revision += 1
            rig.store.value = rig.store.value.model_copy(update={"router_password": SecretStr("new-password")})
            pending = asyncio.create_task(rig.diagnostics.status())
            await asyncio.wait_for(waiting.wait(), 1)
            release.set()
            stale = await pending
            assert "discovered" not in stale
            assert rig.routers.call_count == 1
            clock.now += 5.01
            current = await rig.diagnostics.status()
            assert current["discovered"] == DETECTED
            assert rig.routers.call_count == 2
            assert rig.routers.call_args.kwargs["password"] == "new-password"
        finally:
            release.set()
            await rig.diagnostics.close()

    asyncio.run(scenario())


def test_api_detected_endpoints_are_optional_authenticated_and_read_only(api_settings, rig, monkeypatch):
    app = create_app(api_settings)
    app.state.media_relay.connector = rig.gateway.connect
    scan = Mock(side_effect=AssertionError("GET must not scan LAN hosts"))
    monkeypatch.setattr("camera_console.discovery.scan_routers", scan)
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.get(PATH).status_code == 401
        rig.routers.assert_not_called()
        sign_in(client)
        absent = client.get(PATH)
        assert absent.status_code == 200 and "discovered" not in absent.json()
        store = app.state.connections
        with store.lock:
            store.value = store.value.model_copy(update={"router_url": "http://192.168.1.46",
                                                        "camera_ipv4": "192.168.4.2"})
            store.revision += 1
        rig.router.page.return_value = mapping_page()
        before, active, revision = store.value.model_dump(), store.active.model_dump(), store.revision
        files = {path: path.read_bytes() for path in api_settings.database.parent.rglob("*")
                 if path.is_file() and path.suffix != ".sqlite3" and not path.name.endswith(("-wal", "-shm"))}
        response = client.get(PATH)
        assert response.status_code == 200
        assert checks(response.json())["discovery"]["status"] == "ok"
        assert response.json()["discovered"] == {
            key: value.replace("esp32-nat-router.local", "192.168.1.46") for key, value in DETECTED.items()
        }
        assert response.headers["cache-control"] == "no-store"
        assert store.value.model_dump() == before and store.active.model_dump() == active
        assert store.revision == revision
        assert {path: path.read_bytes() for path in files} == files
        rig.routers.assert_called_once_with("http://192.168.1.46", password="router-secret", timeout=2, connect_host="")
        rig.router.page.assert_called_once_with("/mappings")
        scan.assert_not_called()
        for secret in ("router-secret", "camera-secret", "local-user", "192.168.1.42"):
            assert secret not in response.text


@pytest.mark.parametrize("password,error,expected_fields", [
    ("", LOGIN_REQUIRED, ["router_password"]),
    ("rejected-password", LOGIN_REJECTED, ["router_password"]),
    ("", "Router request failed: " + RAW_ERROR, []),
])
def test_api_ready_watcher_diagnoses_actual_router_input_not_managed_policy_ip(api_settings, rig, password, error, expected_fields):
    app = create_app(api_settings)
    app.state.media_relay.connector = rig.gateway.connect
    rig.gateway.error = OSError(RAW_ERROR)
    rig.router.page.side_effect = FirewallError(error)
    with TestClient(app, base_url=ORIGIN) as client:
        sign_in(client)
        store = app.state.connections
        rig.network.hostname = "esp32-nat-router.local"
        rig.transport.update(enabled=True, state="ready", observed_ipv4="192.168.1.42")
        store.network = rig.network
        with store.lock:
            store.value = store.value.model_copy(update={"router_url": "http://192.168.1.46",
                                                        "camera_ipv4": "192.168.4.2",
                                                        "router_password": SecretStr(password)})
            store.revision += 1
        # active still has router-secret; router fields must not wait for apply.
        assert store.active.router_password.get_secret_value() == "router-secret"
        response = client.get(PATH)
        assert response.status_code == 200 and "discovered" not in response.json()
        discovery = checks(response.json())["discovery"]
        assert discovery["status"] == "error" and discovery["fields"] == expected_fields
        rig.routers.assert_called_once_with("http://192.168.1.46", password=password or None,
                                            timeout=2, connect_host="esp32-nat-router.local")
        assert rig.router.network_ready is rig.network.ready
        assert all("router_url" not in item["fields"] for item in response.json()["checks"])
        assert store.value.router_url == "http://192.168.1.46"
        for secret in ("router-secret", "rejected-password", "camera-secret", "RAW-DEVICE-ERROR", "192.168.1.42"):
            assert secret not in response.text




@pytest.mark.parametrize("value,configuration", [
    ("mse: stream not found", "waiting"),
    # Camera-side failures carry the gateway's "streams:" prefix; they are not a missing gateway stream.
    ('mse: streams: dial tcp 192.168.1.42:8554: connect: connection refused, exec: "ffmpeg": executable file not found', "ok"),
    ("mse: streams: wrong response on DESCRIBE: 404 Not Found", "ok"),
])
def test_camera_failures_are_not_blamed_on_the_video_service(rig, value, configuration):
    rig.gateway.packets = [json.dumps({"type": "error", "value": value})]
    result = checks(asyncio.run(rig.diagnostics.status()))
    assert result["configuration"]["status"] == configuration
    assert result["video"]["status"] == ("waiting" if configuration == "waiting" else "error")


def test_mapped_but_disconnected_camera_is_reported_offline_until_it_returns(mapped_rig, clock):
    rig = mapped_rig
    page = mapping_page([["STA", "TCP", "9554", "192.168.4.2", "554"]])
    page.tables[0] = [["MAC Address", "IP Address", "Device Name", "Action"], ["No clients connected"]]
    rig.router.page.return_value = page
    rig.gateway.error = OSError(RAW_ERROR)
    rig.onvif.check_connection.side_effect = RuntimeError(RAW_ERROR)

    async def scenario():
        result = checks(await rig.diagnostics.status())
        assert result["discovery"]["title"] == "Camera offline" and result["discovery"]["status"] == "error"
        assert result["credentials"]["status"] == "unknown" and result["video"]["status"] == "waiting"
        rig.router.page.return_value = mapping_page()
        clock.now += 13  # Sooner than the normal 60 second mapping cache.
        assert checks(await rig.diagnostics.status())["discovery"]["status"] == "ok"

    asyncio.run(scenario())


def test_working_video_overrides_a_stale_client_list(mapped_rig):
    page = mapping_page()
    page.tables[0] = [["MAC Address", "IP Address", "Device Name", "Action"], ["No clients connected"]]
    page.tables[1] = [["Interface", "Protocol", "Ext. Port", "Internal IP", "Int. Port"], ["STA", "TCP", "9554", "192.168.4.2", "554"]]
    mapped_rig.router.page.return_value = page
    result = checks(asyncio.run(mapped_rig.diagnostics.status()))
    assert result["video"]["status"] == "ok" and result["discovery"]["status"] == "ok"
