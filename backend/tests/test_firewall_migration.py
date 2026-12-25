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
from camera_console.firewall_migration import ClientMigration, DestinationMigration, NothingToMigrate, detected_proposal, service_suffix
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
    return build_rig(tmp_path, monkeypatch, MigrationRouter())


def build_rig(tmp_path, monkeypatch, router):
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


def follow(service, monkeypatch, address):
    monkeypatch.setattr(service.network, "status", lambda: {"enabled": True, "state": "ready", "active_ipv4": address})


def test_monitor_moves_service_rules_to_a_new_router_address_automatically(rig, monkeypatch, caplog):
    service, router, migration = rig
    original = deepcopy(router.policy)
    plan = service.plan.path.read_bytes()
    follow(service, monkeypatch, NEW)
    with caplog.at_level("INFO"):
        status = service.monitor()
        service.monitor()
    assert status["access"] == "blocked" and status["mode"] == "blocked"
    assert "destination_migration" not in status
    expected = deepcopy(original)
    expected[0][1:] = [replace(r, dst=NEW) for r in original[0][1:]]
    assert router.policy == expected
    assert len(router.mutations) == 26
    assert service.plan.path.read_bytes() == plan
    assert migration.journal.load()["phase"] == "complete"
    assert caplog.text.count(f"moved to {NEW}") == 1
    # A later address change is followed again, still keeping the stable lock identity.
    next_ip = "192.168.1.44"
    follow(service, monkeypatch, next_ip)
    assert service.monitor()["access"] == "blocked"
    assert all(r.dst == next_ip for r in router.policy[0][1:])
    assert service.toggle.router.base == "http://" + OLD


def test_pending_status_message_says_the_repair_is_automatic(rig, monkeypatch):
    service, _, _ = rig
    follow(service, monkeypatch, NEW)
    status = service.status()
    assert status["destination_migration"] == dict(source=OLD, target=NEW, rule_count=10)
    assert "automatically" in status["message"]
    assert "migrate_firewall" not in status["message"]


def test_persistent_access_is_reopened_after_the_rules_move(rig, monkeypatch):
    service, router, _ = rig
    service.change("allow_persistent")
    follow(service, monkeypatch, NEW)
    status = service.monitor()
    assert status["access"] == "allowed" and status["mode"] == "persistent"
    assert all(r.dst == NEW for r in router.policy[0][1:])
    assert not router.policy[2][-1].blocks_camera(CAMERA)
    assert not service.reopen.path.exists()
    service.change("block")
    assert router.policy[2][-1].blocks_camera(CAMERA)


def test_temporary_access_is_closed_early_to_move_the_rules(rig, monkeypatch):
    service, router, _ = rig
    service.change("allow_temporary", 600)
    follow(service, monkeypatch, NEW)
    status = service.monitor()
    assert status["access"] == "blocked"
    assert all(r.dst == NEW for r in router.policy[0][1:])


@pytest.mark.parametrize("step", [1, 4, 14, 26])
def test_interrupted_repair_resumes_on_the_next_check_and_keeps_persistent_access(rig, monkeypatch, step):
    service, router, migration = rig
    service.change("allow_persistent")
    follow(service, monkeypatch, NEW)
    count = len(router.mutations)
    router.fail_at = count + 1 + step  # +1: the block restored before moving rules.
    status = service.monitor()
    assert status["access"] != "allowed"
    assert migration.journal.load()["phase"] == "prepared"
    router.fail_at = None
    status = service.monitor()
    assert status["access"] == "allowed" and status["mode"] == "persistent"
    assert all(r.dst == NEW for r in router.policy[0][1:])
    assert migration.journal.load()["phase"] == "complete"


def test_unexpected_rule_changes_stop_the_repair_without_guessing(rig, monkeypatch, caplog):
    service, router, migration = rig
    follow(service, monkeypatch, NEW)
    router.drift_at = 4
    with caplog.at_level("WARNING"):
        status = service.monitor()
        count = len(router.mutations)
        service.monitor()
        service.monitor()
    assert count == 4 and len(router.mutations) == 4
    assert status["access"] == "unknown"
    assert caplog.text.count("could not be moved") == 1


def test_failed_repair_restores_persistent_access_and_backs_off(rig, monkeypatch):
    service, router, migration = rig
    service.change("allow_persistent")
    follow(service, monkeypatch, NEW)
    monkeypatch.setattr(service.migration, "preview", lambda *a: (_ for _ in ()).throw(FirewallError("router busy")))
    status = service.monitor()
    assert status["access"] == "allowed" and status["mode"] == "persistent"
    assert "could not be updated automatically" in status["message"]
    count = len(router.mutations)
    service.monitor()
    assert len(router.mutations) == count  # No block/reopen flapping while backing off.


def test_a_move_that_stops_partway_keeps_access_closed_until_it_resumes(rig, monkeypatch):
    service, router, migration = rig
    service.change("allow_persistent")
    follow(service, monkeypatch, NEW)
    router.capacity = len(router.policy[0]) + 1  # Fails verification after a router write.
    service.monitor()
    assert migration.journal.load()["phase"] == "prepared"
    assert all(kind == "add" for kind, acl, _ in router.mutations[-2:] if acl == 0)
    assert router.policy[2][-1].blocks_camera(CAMERA)
    assert service.reopen.load() == {"mode": "persistent"}


def test_user_choice_replaces_a_pending_reopen(rig, monkeypatch):
    service, router, _ = rig
    service.reopen.save({"mode": "persistent"})
    service.change("block")
    assert not service.reopen.path.exists()
    follow(service, monkeypatch, NEW)
    assert service.monitor()["access"] == "blocked"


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



SERVER = "192.168.1.100"


def camera_internet_blocked(rules):
    for r in rules[2]:
        if r.src in (CAMERA, "any") and r.dst == "any" and r.proto in (0, 6, 17):
            return r.action in (0, 2)
    return False


def test_client_move_replaces_only_the_old_server_address_and_stays_fail_closed(rig):
    service, router, _ = rig
    original = deepcopy(router.policy)
    move = ClientMigration(service)
    proposal = move.preview(CLIENTS[0], SERVER)
    assert router.mutations == []
    assert len(proposal["changes"]) == 6 and proposal["kind"] == "client"
    result = move.apply(CLIENTS[0], SERVER, proposal["approval"])
    assert result["access"] == "blocked"
    swap = lambda value: SERVER if value == CLIENTS[0] else value
    assert router.policy[0] == [replace(r, src=swap(r.src)) for r in original[0]]
    assert sorted(map(repr, router.policy[2])) == sorted(repr(replace(r, dst=swap(r.dst))) for r in original[2])
    assert router.policy[2][-1].blocks_camera(CAMERA)
    assert len(router.mutations) == 34
    for state in router.states:
        assert camera_internet_blocked(state)
        assert state[1:2] == original[1:2] and state[3:] == original[3:]
        assert state[0][0] == original[0][0]
    for port in (8554, 2020, 1024):
        assert not permitted([[replace(r, dst=NEW if r.dst == OLD else r.dst) for r in router.policy[0]]], CLIENTS[0], port)
    assert decode(service.toggle.saved()["before"]) == router.policy
    assert service.status()["access"] == "blocked"
    service.change("allow_temporary", 30)  # The saved policies now carry the new client.
    service.change("block")
    assert decode(service.toggle.saved()["before"]) == router.policy


def test_client_move_refuses_unknown_or_unsafe_requests(rig):
    service, router, _ = rig
    move = ClientMigration(service)
    with pytest.raises(NothingToMigrate):
        move.preview("192.168.1.77", SERVER)
    with pytest.raises(FirewallError, match="already appears"):
        move.preview(CLIENTS[0], CLIENTS[1])
    with pytest.raises(FirewallError, match="distinct"):
        move.preview(CLIENTS[0], CAMERA)
    service.change("allow_persistent")
    count = len(router.mutations)
    with pytest.raises(FirewallError):
        move.preview(CLIENTS[0], SERVER)
    assert len(router.mutations) == count


def test_client_move_fits_the_esp32_sixteen_rule_lists(tmp_path, monkeypatch):
    router = MigrationRouter()
    # The live camera list: DHCP, AP-local and discovery rules before the returns (15 rules).
    router.policy[2][:0] = [Rule(17, "any", 68, "192.168.4.1", 67, 1), Rule(17, "any", 68, "255.255.255.255", 67, 1),
                            Rule(0, CAMERA, 0, "192.168.4.1", 0, 0), Rule(0, CAMERA, 0, "192.168.4.0/24", 0, 1),
                            Rule(17, CAMERA, 0, "224.0.0.251", 5353, 1), Rule(17, CAMERA, 0, "239.255.255.250", 3702, 1),
                            Rule(17, CAMERA, 0, "255.255.255.255", 20002, 1)]
    assert len(router.policy[2]) == 15
    router.capacity = 16
    service, router, _ = build_rig(tmp_path, monkeypatch, router)
    move = ClientMigration(service)
    proposal = move.preview(CLIENTS[0], SERVER)
    move.apply(CLIENTS[0], SERVER, proposal["approval"])
    assert router.policy == decode(proposal["after"])
    assert max(len(state[2]) for state in router.states) == 16
    assert all(camera_internet_blocked(state) for state in router.states)
    assert router.policy[2][-1].blocks_camera(CAMERA) and len(router.policy[2]) == 15


@pytest.mark.parametrize("step", [1, 4, 5, 6, 20, 31, 34])
def test_interrupted_client_move_is_resumed_by_the_background_monitor(rig, monkeypatch, step):
    service, router, _ = rig
    move = ClientMigration(service)
    proposal = move.preview(CLIENTS[0], SERVER)
    router.fail_at = step
    with pytest.raises(FirewallError, match="Ambiguous"):
        move.apply(CLIENTS[0], SERVER, proposal["approval"])
    assert camera_internet_blocked(router.policy)
    router.fail_at = None
    monkeypatch.setattr(service.network, "status", lambda: {"enabled": False, "state": "disabled"})
    assert service.monitor()["access"] == "blocked"
    assert router.policy == decode(proposal["after"])
    assert len(router.mutations) == 34


def test_cli_client_mode_previews_then_applies_through_the_router_address(rig, tmp_path, monkeypatch, capsys):
    service, router, _ = rig
    spec = importlib.util.spec_from_file_location("migrate_firewall", Path(__file__).resolve().parents[2] / "scripts/migrate_firewall.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    values = dict(router_url=router.base, camera_ipv4=CAMERA, camera_mode="demo", rtsp_url="", onvif_url="",
                  camera_username="", transcode_audio=False, onvif_events_origin="",
                  router_password="private-router-secret", camera_password="private-camera-secret")
    (tmp_path / "console.connections.json").write_text(json.dumps(dict(version=1, values=values)))
    monkeypatch.setattr(cli, "CameraFirewall", lambda settings, *, password: service)
    args = ["--data-dir", str(tmp_path), "--client", "--router-ip", NEW, "--from-ip", CLIENTS[0], "--to-ip", SERVER]
    assert cli.main(args) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["management_ipv4"] == NEW and "warning" not in preview
    assert router.transport_base == "http://" + NEW and router.mutations == []
    assert cli.main([*args, "--approve", preview["approval"]]) == 0
    assert json.loads(capsys.readouterr().out)["changed_rules"] == 6
    assert not any(CLIENTS[0] in (r.src, r.dst) for table in router.policy for r in table)
    assert cli.main(args) == 0
    assert "Nothing to do" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["--data-dir", str(tmp_path), "--client", "--from-ip", CLIENTS[0], "--to-ip", SERVER])
