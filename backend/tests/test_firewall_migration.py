"""Offline-only: no real router access, including migration/resumption tests."""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
import stat
import importlib.util
import json
from pathlib import Path

import pytest

from camera_console.firewall import CameraFirewall
from camera_console.firewall_migration import DestinationMigration, detected_proposal, service_suffix
from camera_console.router_firewall import FirewallError, Router, Rule, decode

OLD, NEW, CAMERA = "192.168.1.46", "192.168.1.42", "192.168.4.2"
CLIENTS = ("192.168.1.43", "192.168.1.49", "192.168.1.39")


class MigrationRouter:
    def __init__(self):
        self.base = "http://" + OLD
        self.policy = [[Rule(0, CAMERA, 0, "any", 0, 3)], [], [], []]
        for external, internal in ((8554, 554), (2020, 2020), (1024, 1024)):
            for client in (CLIENTS if external != 1024 else CLIENTS[:1]):
                self.policy[0].append(Rule(6, client, 0, OLD, external, 1))
                self.policy[2].append(Rule(6, CAMERA, internal, client, 0, 1))
            self.policy[0].append(Rule(6, "any", 0, OLD, external, 0))
        self.policy[2].append(Rule(0, CAMERA, 0, "any", 0, 0))
        self.mutations, self.states = [], []
        self.fail_at = None
        self.capacity = 32
        self.drift_at = None
        self.noop_at = None

    def rules(self):
        return deepcopy(self.policy)

    def changed(self):
        self.states.append(deepcopy(self.policy))
        if len(self.mutations) == self.drift_at:
            self.policy[1].append(Rule(0, "any", 0, "any", 0, 1))
        if len(self.mutations) == self.fail_at:
            raise FirewallError("Ambiguous applied request, never retry automatically")

    def add(self, rule, *, acl=2):
        self.mutations.append(("add", acl, rule))
        if len(self.policy[acl]) < self.capacity and len(self.mutations) != self.noop_at:
            self.policy[acl].append(rule)
        self.changed()

    def delete(self, index, *, acl=2):
        self.mutations.append(("delete", acl, index))
        if len(self.mutations) != self.noop_at:
            self.policy[acl].pop(index)
        self.changed()


@pytest.fixture
def rig(tmp_path, monkeypatch):
    router = MigrationRouter()
    monkeypatch.setattr("camera_console.firewall.Router", lambda *a, **k: router)
    settings = SimpleNamespace(router_url=router.base, camera_ipv4=CAMERA, router_password_file=None,
                               database=tmp_path / "console.sqlite3", router_hostname="", router_resolved_ipv4="")
    service = CameraFirewall(settings)
    service.toggle.off()
    service.toggle.on()
    service.save_plan("blocked")
    router.mutations.clear()
    router.states.clear()
    return service, router, DestinationMigration(service)


def permitted(rules, client, port):
    for r in rules[0]:
        if (r.proto in (0, 6) and r.src in ("any", client) and r.dst in ("any", NEW)
                and r.sport == 0 and r.dport in (0, port)):
            return r.action in (1, 3)
    return True  # Firmware default: no match allows.


def test_exact_destination_diff_and_every_intermediate_is_fail_closed(rig):
    service, router, migration = rig
    original = deepcopy(router.policy)
    plan, snapshot = service.plan.path.read_bytes(), service.snapshot.path.read_bytes()
    proposal = migration.preview(OLD, NEW)
    assert len(proposal["changes"]) == 10
    assert not migration.journal.path.exists()
    assert service.snapshot.path.read_bytes() == snapshot
    assert router.mutations == []
    result = migration.apply(OLD, NEW, proposal["approval"])
    assert result["changed_rules"] == 10 and result["access"] == "blocked"
    expected = deepcopy(original)
    expected[0][1:] = [replace(r, dst=NEW) for r in original[0][1:]]
    assert router.policy == expected
    assert len(router.mutations) == 26
    for state in router.states:
        assert state[1:] == original[1:]
        assert state[0][0] == original[0][0]
    # Once all three guards are installed, unauthorized clients never get a window.
    for state in router.states[2:]:
        for port in (8554, 2020, 1024):
            assert not permitted(state, "192.168.1.88", port)
    assert permitted(expected, CLIENTS[0], 1024)
    assert not permitted(expected, CLIENTS[1], 1024)
    assert permitted(expected, CLIENTS[2], 8554)
    assert service.plan.path.read_bytes() == plan
    assert decode(service.toggle.saved()["before"]) == expected
    assert decode(service.toggle.saved()["off"])[2] == expected[2][:-1]
    assert migration.journal.load()["phase"] == "complete"
    assert stat.S_IMODE(migration.journal.path.stat().st_mode) == 0o600
    # Future toggles use the new destination; they cannot restore stale services.
    service.change("allow_temporary", 30)
    service.change("block")
    assert router.policy == expected


def test_wrong_or_stale_approval_does_not_mutate(rig):
    service, router, migration = rig
    proposal = migration.preview(OLD, NEW)
    with pytest.raises(FirewallError, match="Approval"):
        migration.apply(OLD, NEW, "not-approved")
    service.plan.path.unlink()  # Even a changed but otherwise valid intent invalidates approval.
    with pytest.raises(FirewallError, match="Approval"):
        migration.apply(OLD, NEW, proposal["approval"])
    assert router.mutations == []


@pytest.mark.parametrize("mode", ["allow_temporary", "allow_persistent"])
def test_open_access_plans_are_never_migrated(rig, mode):
    service, router, migration = rig
    service.change(mode, 180 if mode == "allow_temporary" else None)
    count = len(router.mutations)
    with pytest.raises(FirewallError):
        migration.preview(OLD, NEW)
    assert len(router.mutations) == count


@pytest.mark.parametrize("step", [1, 3, 4, 13, 14, 23, 24, 26])
def test_ambiguous_request_stops_then_explicit_resume_does_not_replay_it(rig, step):
    service, router, migration = rig
    proposal = migration.preview(OLD, NEW)
    router.fail_at = step
    with pytest.raises(FirewallError, match="Ambiguous"):
        migration.apply(OLD, NEW, proposal["approval"])
    assert len(router.mutations) == step
    assert service.toggle.saved() == proposal["snapshot"]
    with pytest.raises(FirewallError, match="Unfinished"):
        migration.preview(OLD, NEW)
    migration.apply(OLD, NEW, proposal["approval"], resume=True)
    assert len(router.mutations) == 26
    assert router.policy == decode(proposal["after"])


def test_capacity_failure_never_deletes_original_rules(rig):
    service, router, migration = rig
    proposal = migration.preview(OLD, NEW)
    router.capacity = len(router.policy[0]) + 1
    with pytest.raises(FirewallError, match="step could not be verified"):
        migration.apply(OLD, NEW, proposal["approval"])
    assert all(kind == "add" for kind, *_ in router.mutations)
    assert router.policy[0][:11] == decode(proposal["before"])[0]
    assert service.toggle.saved() == proposal["snapshot"]


@pytest.mark.parametrize("step", [1, 4, 14, 24])
def test_unexpected_changes_stop_and_resume_refuses_to_guess(rig, step):
    service, router, migration = rig
    proposal = migration.preview(OLD, NEW)
    router.drift_at = step
    with pytest.raises(FirewallError):
        migration.apply(OLD, NEW, proposal["approval"])
    assert len(router.mutations) == step
    with pytest.raises(FirewallError, match="unexpectedly"):
        migration.apply(OLD, NEW, proposal["approval"], resume=True)
    assert len(router.mutations) == step
    assert service.toggle.saved() == proposal["snapshot"]


def test_snapshot_commit_failure_can_resume_without_more_router_writes(rig, monkeypatch):
    service, router, migration = rig
    proposal = migration.preview(OLD, NEW)
    save = service.snapshot.save
    monkeypatch.setattr(service.snapshot, "save", lambda _: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        migration.apply(OLD, NEW, proposal["approval"])
    assert len(router.mutations) == 26
    monkeypatch.setattr(service.snapshot, "save", save)
    migration.apply(OLD, NEW, proposal["approval"], resume=True)
    assert len(router.mutations) == 26
    assert service.status()["access"] == "blocked"


def test_durable_journal_failure_prevents_any_router_writes(rig, monkeypatch):
    _, router, migration = rig
    proposal = migration.preview(OLD, NEW)
    monkeypatch.setattr(migration.journal, "save", lambda _: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        migration.apply(OLD, NEW, proposal["approval"])
    assert router.mutations == []


@pytest.mark.parametrize("problem", ["unrelated_suffix", "missing_deny", "new_destination", "broad_client", "no_return", "port_order"])
def test_unknown_layouts_are_not_adopted(rig, problem):
    _, router, _ = rig
    if problem == "unrelated_suffix":
        router.policy[0].append(Rule(1, "any", 0, "any", 0, 0))
    elif problem == "missing_deny":
        router.policy[0].pop()
    elif problem == "new_destination":
        router.policy[0].insert(0, Rule(6, "any", 0, NEW, 2020, 0))
    elif problem == "broad_client":
        router.policy[0][1] = replace(router.policy[0][1], src="any")
    elif problem == "no_return":
        router.policy[2].pop(0)
    else:
        router.policy[0][2] = replace(router.policy[0][2], dport=2020)
    with pytest.raises((FirewallError, ValueError)):
        service_suffix(router.policy, CAMERA, OLD, NEW)
    assert router.mutations == []


def test_existing_file_lock_serializes_migration(rig):
    service, router, migration = rig
    proposal = migration.preview(OLD, NEW)
    with service.router_lock.locked():
        with pytest.raises(FirewallError, match="Another toggle"):
            migration.apply(OLD, NEW, proposal["approval"])
    assert router.mutations == []


def test_automatic_detection_only_proposes_and_handles_repeated_ip_changes(rig, monkeypatch, caplog):
    service, router, migration = rig
    monkeypatch.setattr(service.network, "status", lambda: {"enabled": True, "state": "ready", "active_ipv4": NEW})
    plan, snapshot = service.plan.path.read_bytes(), service.snapshot.path.read_bytes()
    with caplog.at_level("WARNING"):
        status = service.monitor()
        service.monitor()
    assert status["access"] == "blocked"
    assert status["destination_migration"] == dict(source=OLD, target=NEW, rule_count=10, authorization_required=True)
    assert "explicit operator approval required" in caplog.text
    assert caplog.text.count("migration proposed") == 1
    assert router.mutations == []
    assert service.plan.path.read_bytes() == plan
    assert service.snapshot.path.read_bytes() == snapshot
    proposal = migration.preview(OLD, NEW)
    migration.apply(OLD, NEW, proposal["approval"])
    assert "destination_migration" not in service.status()
    next_ip = "192.168.1.44"
    assert detected_proposal(router.policy, CAMERA, next_ip)["source"] == NEW
    proposal = migration.preview(NEW, next_ip)
    migration.apply(NEW, next_ip, proposal["approval"])
    assert all(r.dst == next_ip for r in router.policy[0][1:])
    assert service.toggle.router.base == "http://" + OLD  # Stable restoration/lock identity.


@pytest.mark.parametrize("state", ["starting", "changed", "unavailable", "error"])
def test_stale_transport_never_generates_an_actionable_proposal(rig, monkeypatch, state):
    service, router, _ = rig
    monkeypatch.setattr(service.network, "status", lambda: {"enabled": True, "state": state})
    assert "destination_migration" not in service.status()
    assert router.mutations == []


def test_router_acl_selector_is_explicit_and_toggle_defaults_are_unchanged(monkeypatch):
    router = Router("http://router.test")
    requests = []
    monkeypatch.setattr(router, "page_mutation", requests.append)
    rule = Rule(6, CLIENTS[0], 0, NEW, 8554, 1)
    router.add(rule)
    router.delete(5)
    router.add(rule, acl=0)
    router.delete(7, acl=0)
    assert [r.get("acl_list", r.get("del_acl")) for r in requests] == ["2", "2", "0", "0"]
    for acl in (1, 3, -1, True, "0"):
        with pytest.raises(FirewallError):
            router.add(rule, acl=acl)
        with pytest.raises(FirewallError):
            router.delete(0, acl=acl)
    assert len(requests) == 4


@pytest.mark.parametrize("destination", ["any", "192.168.1.0/24", NEW, OLD])
@pytest.mark.parametrize("proto,port", [(0, 0), (6, 8554), (6, 0)])
def test_earlier_wildcard_or_subnet_rules_cannot_shadow_staged_guards(rig, destination, proto, port):
    _, router, _ = rig
    router.policy[0].insert(0, Rule(proto, "any", 0, destination, port, 1))
    with pytest.raises(FirewallError):
        service_suffix(router.policy, CAMERA, OLD, NEW)


@pytest.mark.parametrize("port", [8554, 2020, 1024])
def test_missing_entire_service_group_requires_manual_review(rig, port):
    _, router, _ = rig
    router.policy[0] = [r for r in router.policy[0] if r.dport != port]
    with pytest.raises(FirewallError, match="All three"):
        service_suffix(router.policy, CAMERA, OLD, NEW)


def test_allow_mode_still_gets_read_only_migration_warning(rig, monkeypatch):
    service, router, _ = rig
    service.change("allow_persistent")
    monkeypatch.setattr(service.network, "status", lambda: {"enabled": True, "state": "ready", "active_ipv4": NEW})
    count = len(router.mutations)
    status = service.monitor()
    assert status["access"] == "allowed"
    assert status["destination_migration"]["source"] == OLD
    assert len(router.mutations) == count


@pytest.mark.parametrize("save_number", [2, 15, 27, 28])
def test_journal_write_failure_and_fresh_instance_resume(rig, monkeypatch, save_number):
    service, router, migration = rig
    proposal = migration.preview(OLD, NEW)
    save = migration.journal.save
    calls = [0]

    def fail(data):
        calls[0] += 1
        if calls[0] == save_number:
            raise OSError("disk")
        save(data)

    monkeypatch.setattr(migration.journal, "save", fail)
    with pytest.raises(OSError):
        migration.apply(OLD, NEW, proposal["approval"])
    fresh = CameraFirewall(SimpleNamespace(router_url=router.base, camera_ipv4=CAMERA, router_password_file=None,
                                          database=service.snapshot.path.parent.parent / "console.sqlite3",
                                          router_hostname="", router_resolved_ipv4=""))
    DestinationMigration(fresh).apply(OLD, NEW, proposal["approval"], resume=True)
    assert len(router.mutations) == 26
    assert router.policy == decode(proposal["after"])
    assert fresh.status()["access"] == "blocked"


def test_cli_preview_apply_resume_transport_and_secret_non_disclosure(rig, tmp_path, monkeypatch, capsys):
    service, router, migration = rig
    spec = importlib.util.spec_from_file_location("migrate_firewall", Path(__file__).resolve().parents[2] / "scripts/migrate_firewall.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    values = dict(router_url=router.base, camera_ipv4=CAMERA, camera_mode="demo", rtsp_url="", onvif_url="",
                  camera_username="", transcode_audio=False, onvif_events_origin="",
                  router_password="private-router-secret", camera_password="private-camera-secret")
    path = tmp_path / "console.connections.json"
    path.write_text(json.dumps(dict(version=1, values=values)))
    original = path.read_bytes()
    captured = []

    def factory(settings, *, password):
        captured.append(password)
        return service

    monkeypatch.setattr(cli, "CameraFirewall", factory)
    args = ["--data-dir", str(tmp_path), "--from-ip", OLD, "--to-ip", NEW]
    assert cli.main(args) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["management_ipv4"] == NEW
    assert router.transport_base == "http://" + NEW
    assert router.base == "http://" + OLD
    assert router.mutations == []
    router.fail_at = 4
    assert cli.main([*args, "--approve", preview["approval"]]) == 1
    output = capsys.readouterr()
    assert "private-router-secret" not in output.out + output.err
    assert "private-camera-secret" not in output.out + output.err
    assert cli.main([*args, "--approve", preview["approval"], "--resume", "--connect-ip", "192.168.1.44"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["management_ipv4"] == "192.168.1.44"
    assert "ORIGINAL target" in result["warning"]
    assert router.transport_base == "http://192.168.1.44"
    assert len(router.mutations) == 26
    assert path.read_bytes() == original
    assert captured == ["private-router-secret"] * 3

