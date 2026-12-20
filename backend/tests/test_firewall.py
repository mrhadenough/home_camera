"""Offline-only firewall tests. Never contact or mutate a real ESP32."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
import json
import stat
import time

import pytest
from fastapi.testclient import TestClient

from camera_console.app import create_app
from camera_console.auth import hash_password
from camera_console.config import Settings
from camera_console.firewall import CameraFirewall
from camera_console.router_firewall import FirewallError, Page, Router, Rule, decode

ORIGIN = "http://localhost:8080"
PASSWORD = "a-test-console-password"
CAMERA = "192.168.4.2"


class FakeRouter:
    def __init__(self):
        self.base = "http://router.test"
        self.policy = [
            [Rule(6, "192.168.1.39", 0, "192.168.1.46", 8554, 1)],
            [],
            [Rule(17, "any", 68, "192.168.4.1", 67, 1),
             Rule(6, CAMERA, 554, "192.168.1.39", 0, 1),
             Rule(0, CAMERA, 0, "any", 0, 0)],
            [],
        ]
        self.original = deepcopy(self.policy)
        self.mutations = []
        self.fail_reads = False
        self.fail_delete_after_apply = False
        self.before_delete = lambda: None

    def rules(self):
        if self.fail_reads:
            raise FirewallError("private router credentials must not reach the browser")
        return deepcopy(self.policy)

    def delete(self, index):
        self.before_delete()
        self.mutations.append(("delete", index))
        self.policy[2].pop(index)
        if self.fail_delete_after_apply:
            raise FirewallError("Ambiguous transport failure")

    def add(self, rule):
        self.mutations.append(("add", rule))
        self.policy[2].append(rule)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    router = FakeRouter()
    monkeypatch.setattr("camera_console.firewall.Router", lambda *a, **kw: router)
    settings = Settings(ORIGIN, "admin", hash_password(PASSWORD), tmp_path / "console.sqlite3",
                        router_url=router.base, camera_ipv4=CAMERA)
    clock = [int(time.time())]
    monkeypatch.setattr("camera_console.firewall.time.time", lambda: clock[0])
    return settings, router, CameraFirewall(settings), clock


def test_status_is_read_only_and_disabled_does_not_contact_router(rig):
    settings, router, service, _ = rig
    assert service.status()["access"] == "blocked"
    assert router.mutations == []
    assert not service.snapshot.path.exists()
    disabled = CameraFirewall(replace(settings, router_url="", camera_ipv4=""))
    assert disabled.status()["mode"] == "not_configured"
    with pytest.raises(FirewallError):
        disabled.change("allow_persistent")


def test_temporary_access_is_durable_before_delete_and_only_changes_one_rule(rig):
    _, router, service, clock = rig

    def check_durability():
        assert service.read_plan()["phase"] == "prepared"
        assert service.read_plan()["restore_at"] == clock[0] + 180
        assert decode(service.snapshot.load()["before"]) == router.original
        assert stat.S_IMODE(service.snapshot.path.stat().st_mode) == 0o600
        assert stat.S_IMODE(service.plan.path.stat().st_mode) == 0o600

    router.before_delete = check_durability
    result = service.change("allow_temporary", 180)
    assert result["access"] == "allowed" and result["mode"] == "temporary"
    assert router.policy[2] == router.original[2][:-1]
    assert [router.policy[i] for i in (0, 1, 3)] == [router.original[i] for i in (0, 1, 3)]
    clock[0] += 179
    service.reconcile()
    assert service.status()["access"] == "allowed"
    clock[0] += 1
    service.reconcile()
    assert service.status()["access"] == "blocked"
    assert router.policy == router.original


def test_persistent_access_survives_restart_and_old_temporary_deadline(rig):
    settings, router, service, clock = rig
    service.change("allow_temporary", 30)
    service.change("block")
    service.change("allow_persistent")
    clock[0] += 3600
    restarted = CameraFirewall(settings)
    restarted.start()
    try:
        restarted.reconcile(recover=True)
        assert restarted.status()["mode"] == "persistent"
        assert restarted.status()["restore_at"] is None
    finally:
        restarted.stop()
    assert router.policy[2] == router.original[2][:-1]
    restarted.change("block")
    assert router.policy == router.original


def test_restart_and_normal_shutdown_close_temporary_windows_early(rig):
    settings, router, service, _ = rig
    service.change("allow_temporary", 3600)
    restarted = CameraFirewall(settings)
    restarted.start()
    try:
        assert router.policy == router.original
        restarted.change("allow_temporary", 3600)
    finally:
        restarted.stop()
    assert router.policy == router.original


def test_restore_outage_keeps_deadline_and_retries(rig):
    _, router, service, clock = rig
    service.change("allow_temporary", 30)
    clock[0] += 31
    router.fail_reads = True
    service.reconcile()
    assert service.status()["access"] == "unknown"
    assert service.read_plan()["mode"] == "temporary"
    router.fail_reads = False
    assert "restoration" in service.status()["message"]
    service.reconcile()
    assert router.policy == router.original
    assert service.read_plan()["mode"] == "blocked"


def test_snapshot_save_failure_prevents_opening(rig, monkeypatch):
    _, router, service, _ = rig
    monkeypatch.setattr(service.snapshot, "save", lambda data: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        service.change("allow_persistent")
    assert router.policy == router.original and router.mutations == []


def test_crash_before_commit_restores_even_pending_persistent_access(rig, monkeypatch):
    settings, router, service, _ = rig
    save = service.plan.save

    def fail_commit(data):
        if data["mode"] == "persistent" and data["phase"] == "active":
            raise OSError("disk full")
        save(data)

    monkeypatch.setattr(service.plan, "save", fail_commit)
    with pytest.raises(OSError):
        service.change("allow_persistent")
    assert service.status()["access"] == "unknown"
    restarted = CameraFirewall(settings)
    restarted.reconcile(recover=True)
    assert router.policy == router.original


def test_ambiguous_delete_is_not_retried_and_restores_block(rig):
    _, router, service, _ = rig
    router.fail_delete_after_apply = True
    with pytest.raises(FirewallError):
        service.change("allow_persistent")
    assert [op for op, _ in router.mutations].count("delete") == 1
    assert router.policy == router.original


def test_external_drift_is_unknown_and_never_overwrites_other_rules(rig):
    _, router, service, _ = rig
    service.change("allow_persistent")
    extra = Rule(1, "192.168.1.99", 0, "any", 0, 0)
    router.policy[0].append(extra)
    assert service.status()["access"] == "unknown"
    with pytest.raises(FirewallError):
        service.change("block")
    assert router.policy[2][-1].blocks_camera(CAMERA)
    assert extra in router.policy[0]


def test_nonterminal_deny_and_corrupt_state_never_allow(rig):
    _, router, service, _ = rig
    router.policy[2].append(Rule(6, "any", 0, "any", 80, 0))
    assert service.status()["access"] == "unknown"
    with pytest.raises(FirewallError):
        service.change("allow_persistent")
    assert router.mutations == []
    service.plan.save({"mode": "persistent"})
    assert service.status()["access"] == "unknown"
    with pytest.raises(FirewallError):
        service.change("allow_persistent")
    assert router.mutations == []


def test_concurrent_enables_delete_only_once(rig):
    settings, router, service, _ = rig

    def enable(controller):
        try:
            return controller.change("allow_persistent")["access"]
        except FirewallError:
            return "rejected"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(enable, [service, CameraFirewall(settings)]))
    assert sorted(results) == ["allowed", "rejected"]
    assert [op for op, _ in router.mutations].count("delete") == 1


@pytest.fixture
def client(rig):
    settings, _, _, _ = rig
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        yield client


def login(client):
    result = client.post("/api/login", json={"username": "admin", "password": PASSWORD}, headers={"Origin": ORIGIN})
    assert result.status_code == 200
    return {"Origin": ORIGIN, "X-CSRF-Token": result.json()["csrf_token"]}


def test_firewall_api_requires_session_origin_csrf_and_confirmation(client, rig):
    _, router, _, _ = rig
    path = "/api/camera-internet"
    assert client.get(path).status_code == 401
    assert client.post(path, json={"action": "block"}, headers={"Origin": ORIGIN}).status_code == 401
    headers = login(client)
    assert client.get(path).json()["access"] == "blocked"
    assert client.post(path, json={"action": "allow_persistent", "confirm": True}, headers={"Origin": ORIGIN}).status_code == 403
    assert client.post(path, json={"action": "allow_persistent", "confirm": True}, headers={**headers, "Origin": "http://evil.example"}).status_code == 403
    assert client.post(path, json={"action": "allow_persistent"}, headers=headers).status_code == 422
    assert router.mutations == []
    response = client.post(path, json={"action": "allow_persistent", "confirm": True}, headers=headers)
    assert response.status_code == 200 and response.json()["mode"] == "persistent"
    assert response.headers["cache-control"] == "no-store"
    assert client.post(path, json={"action": "block"}, headers=headers).json()["access"] == "blocked"
    assert router.policy == router.original


@pytest.mark.parametrize("payload", [
    {"action": "allow_temporary", "confirm": True},
    {"action": "allow_persistent", "confirm": "true"},
    {"action": "block", "duration_seconds": 180},
    {"action": "allow_persistent", "confirm": True, "router": "http://evil.example"},
] + [{"action": "allow_temporary", "confirm": True, "duration_seconds": n}
     for n in (29, 3601, True, "180", 0, None)])
def test_invalid_firewall_requests_never_mutate(client, rig, payload):
    _, router, _, _ = rig
    response = client.post("/api/camera-internet", json=payload, headers=login(client))
    assert response.status_code == 422
    assert router.mutations == []


def test_router_failure_is_unknown_and_errors_do_not_leak_details(client, rig):
    _, router, _, _ = rig
    headers = login(client)
    router.fail_reads = True
    response = client.get("/api/camera-internet")
    assert response.json()["access"] == "unknown"
    assert "private router credentials" not in response.text
    response = client.post("/api/camera-internet", json={"action": "block"}, headers=headers)
    assert response.status_code == 502
    assert "private router credentials" not in response.text


def test_temporary_api_action_returns_persisted_deadline(client, rig):
    _, router, _, clock = rig
    response = client.post("/api/camera-internet",
                           json={"action": "allow_temporary", "confirm": True, "duration_seconds": 180},
                           headers=login(client))
    assert response.status_code == 200
    assert response.json()["restore_at"] == clock[0] + 180
    assert type(response.json()["restore_at"]) is int
    assert router.policy[2] == router.original[2][:-1]


@pytest.mark.parametrize("changes", [
    {"router_url": ""}, {"camera_ipv4": ""}, {"camera_ipv4": "C200C"},
    {"router_url": "http://admin:password@router.test"},
    {"router_url": "http://router.test/firewall"},
    {"router_url": "http://router.test:99999"},
])
def test_invalid_router_configuration_fails_before_network_access(rig, changes):
    settings, router, _, _ = rig
    with pytest.raises(ValueError):
        replace(settings, **changes)
    assert router.mutations == []


def table(rows):
    return '<table class="data-table">' + ''.join(
        '<tr>' + ''.join(f'<td>{cell}</td>' for cell in row) + '</tr>' for row in rows
    ) + '</table>'


def test_real_router_parser_resolves_alias_and_preserves_monitor_action(monkeypatch):
    router = Router("http://router.test")
    mapping = Page.parse(table([["aa:bb:cc:dd:ee:ff", CAMERA, "C200C"]]))
    header = ["#", "Proto", "Source", "SPort", "Dest", "DPort", "Action", "Hits", ""]
    empty = table([header, ["No rules (all packets allowed)"]])
    firewall = Page.parse(empty + empty + table([header,
        [0, "TCP", "C200C", 554, "192.168.1.39", "*", "Allow+M", 999, "Del"],
        [1, "IP", "C200C", "*", "any", "*", "Deny", 3, "Del"]]) + empty)
    monkeypatch.setattr(router, "page", lambda path: mapping if path == "/mappings" else firewall)
    rules = router.rules()
    assert rules[2] == [Rule(6, CAMERA, 554, "192.168.1.39", 0, 3), Rule(0, CAMERA, 0, "any", 0, 0)]


def test_router_mutations_target_only_to_ap_and_never_clear(monkeypatch):
    router = Router("http://router.test")
    calls = []
    monkeypatch.setattr(router, "request", lambda path, **kwargs: calls.append((path, kwargs)) or Page.parse(""))
    router.delete(10)
    router.add(Rule(0, CAMERA, 0, "any", 0, 0))
    assert calls[0] == ("/firewall", {"query": {"del_acl": "2", "del_idx": "10"}})
    query = calls[1][1]["query"]
    assert query["acl_list"] == "2" and query["src_ip"] == CAMERA
    assert query["action"] == "0" and "clear" not in json.dumps(calls).lower()


def test_unsupported_router_page_never_guesses_rules(monkeypatch):
    router = Router("http://router.test")
    monkeypatch.setattr(router, "page", lambda path: Page.parse("<html>unsupported firmware</html>"))
    with pytest.raises(FirewallError, match="expected four ACL tables"):
        router.rules()


def test_orphaned_open_snapshot_recovers_fail_closed(rig):
    _, router, service, _ = rig
    service.change("allow_persistent")
    service.plan.path.unlink()
    assert service.status()["access"] == "unknown"
    service.reconcile(recover=True)
    assert router.policy == router.original


def test_unconfigured_api_never_operates_router(rig):
    settings, router, _, _ = rig
    settings = replace(settings, router_url="", camera_ipv4="")
    with TestClient(create_app(settings), base_url=ORIGIN) as client:
        headers = login(client)
        status = client.get("/api/camera-internet").json()
        assert status["configured"] is False and status["access"] == "unknown"
        assert client.post("/api/camera-internet", json={"action": "block"}, headers=headers).status_code == 503
    assert router.mutations == []


def test_server_environment_and_secret_file_configure_router_without_exposing_password(rig, monkeypatch, tmp_path):
    settings, router, _, _ = rig
    console_secret = tmp_path / "console_hash"
    console_secret.write_text(settings.password_hash)
    router_secret = tmp_path / "router_password"
    router_secret.write_text("router-only-password\n")
    for key, value in {
        "CAMERA_MODE": "demo", "APP_ORIGIN": ORIGIN,
        "APP_PASSWORD_HASH_FILE": str(console_secret), "APP_DATABASE": str(settings.database),
        "ESP32_ROUTER_URL": router.base, "CAMERA_IPV4": CAMERA,
        "ESP32_ROUTER_PASSWORD_FILE": str(router_secret),
    }.items():
        monkeypatch.setenv(key, value)
    arguments = []

    def make_router(*args, **kwargs):
        arguments.append((args, kwargs))
        return router

    monkeypatch.setattr("camera_console.firewall.Router", make_router)
    configured = Settings.from_env()
    service = CameraFirewall(configured)
    assert arguments[0][1]["password"] == "router-only-password"
    service.change("allow_persistent")
    assert "router-only-password" not in json.dumps(service.status())
    assert "router-only-password" not in service.plan.path.read_text()
    assert "router-only-password" not in service.snapshot.path.read_text()


def test_failed_early_restart_restore_retries_before_original_deadline(rig):
    settings, router, service, clock = rig
    service.change("allow_temporary", 3600)
    restarted = CameraFirewall(settings)
    router.fail_reads = True
    restarted.reconcile(recover=True)
    assert restarted.restore_failed is True
    assert restarted.read_plan()["restore_at"] == clock[0] + 3600
    router.fail_reads = False
    restarted.reconcile()  # Normal worker retry, with the original deadline still far away.
    assert router.policy == router.original
    assert restarted.status()["access"] == "blocked"
    assert restarted.restore_failed is False


def test_automatic_health_monitor_observes_outage_drift_and_recovery_without_acl_writes(rig, caplog):
    _, router, service, clock = rig
    assert service.monitor()["access"] == "blocked"
    assert service.health_checked_at == clock[0]
    router.fail_reads = True
    with caplog.at_level("INFO"):
        assert service.monitor()["access"] == "unknown"
        assert service.monitor()["access"] == "unknown"
        assert caplog.text.count("health is unknown") == 1
        router.fail_reads = False
        assert service.monitor()["access"] == "blocked"
        assert "observable again" in caplog.text
    router.policy[2].clear()
    assert service.monitor()["access"] == "unknown"
    assert router.mutations == []
    assert not service.plan.path.exists()
    assert not service.snapshot.path.exists()
    assert "private router credentials" not in caplog.text


def test_automatic_health_monitor_preserves_existing_restoration_plan(rig):
    _, router, service, clock = rig
    service.change("allow_temporary", 30)
    plan, snapshot = service.plan.path.read_bytes(), service.snapshot.path.read_bytes()
    router.fail_reads = True
    clock[0] += 31
    service.reconcile()
    assert service.monitor()["access"] == "unknown"
    assert service.plan.path.read_bytes() == plan
    assert service.snapshot.path.read_bytes() == snapshot
    router.fail_reads = False
    service.reconcile()
    assert service.monitor()["access"] == "blocked"
    assert router.policy == router.original


def test_worker_checks_health_periodically_without_delaying_restoration_loop(rig, monkeypatch):
    _, _, service, _ = rig
    ticks = iter(range(0, 27, 2))
    now = [0]
    def wait(seconds):
        assert seconds == 2
        now[0] = next(ticks)
        return now[0] >= 26
    monkeypatch.setattr(service.stop_event, "wait", wait)
    monkeypatch.setattr("camera_console.firewall.time.monotonic", lambda: now[0])
    restored, checked = [], []
    monkeypatch.setattr(service, "reconcile", lambda: restored.append(now[0]))
    monkeypatch.setattr(service, "monitor", lambda: checked.append(now[0]))
    service.run()
    assert restored == list(range(0, 26, 2))
    assert checked == [0, 10, 20]
