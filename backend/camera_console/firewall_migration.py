"""Explicit, fail-closed migration of an adopted camera-service ingress suffix.

No list clearing, positional insert, credential migration, or camera-side writes.
A complete-policy approval digest and durable journal permit explicit resumption;
background monitoring only proposes changes. Other ACL layouts need manual review.
"""
from copy import deepcopy
from dataclasses import asdict, replace
import hashlib
import ipaddress
import json

from .router_firewall import FirewallError, Rule, State, decode, encode
from .router_network import private_ipv4

SERVICES = {8554: 554, 2020: 2020, 1024: 1024}


class NothingToMigrate(FirewallError):
    """No camera-service rule points at the old address."""


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def service_suffix(rules, camera, source, target, *, require_block=True):
    """Validate the operator-adopted suffix; never infer ownership from a port alone."""
    source, target = private_ipv4(source), private_ipv4(target)
    if source == target or target == camera:
        raise FirewallError("Migration requires distinct router addresses, not the camera address.")
    blocked = bool(rules[2] and rules[2][-1].blocks_camera(camera))
    if require_block and not blocked:
        raise FirewallError("Migration requires the camera Internet block to remain present.")
    matches = [i for i, rule in enumerate(rules[0]) if rule.dst == source and rule.dport in SERVICES]
    if not matches:
        raise NothingToMigrate("No managed service destination candidates found.")
    start = matches[0]
    suffix = rules[0][start:]
    # Never move/copy unrelated rules, including a same-port rule for another host.
    if matches != list(range(start, len(rules[0]))):
        raise FirewallError("Service candidates must be a contiguous ingress suffix; review manually.")
    for rule in rules[0][:start]:
        # Preserve the existing AP camera monitor exception, but do not adopt
        # a layout where earlier uplink grants/denies shadow the service suffix
        # or its staged guards (including wildcard/CIDR destinations).
        overlaps = rule.dst == "any" or any(ipaddress.IPv4Address(address) in ipaddress.IPv4Network(rule.dst)
                                           for address in (source, target))
        if (rule.src != camera and rule.proto in (0, 6) and rule.dport in (0, *SERVICES) and overlaps):
            raise FirewallError("Earlier ingress rules overlap the services; review manually.")
    if any(rule.dst == target for rule in rules[0]):
        raise FirewallError("Target already has ingress rules; review overlaps manually.")
    ports, group, seen = [], [], set()
    for rule in suffix:
        if rule.proto != 6 or rule.sport != 0:
            raise FirewallError("Only exact TCP service rules with wildcard source ports can migrate.")
        if group and group[0].dport != rule.dport:
            raise FirewallError("Each service must end with a deny before the next service.")
        if rule.action in (1, 3):
            private_ipv4(rule.src)  # No any/subnet/broadened client grants.
            if any(previous.src == rule.src for previous in group):
                raise FirewallError("Duplicate authorized client; review manually.")
            internal = SERVICES[rule.dport]
            if not any(r.proto == 6 and r.src == camera and r.sport == internal
                       and r.dst == rule.src and r.dport == 0 and r.action in (1, 3)
                       for r in (rules[2][:-1] if blocked else rules[2])):
                raise FirewallError("Authorized client lacks a matching camera return exception.")
            group.append(rule)
        elif rule.action in (0, 2) and rule.src == "any" and group:
            if rule.dport in seen:
                raise FirewallError("Repeated service group; review manually.")
            ports.append(rule.dport)
            seen.add(rule.dport)
            group = []
        else:
            raise FirewallError("Service allows must precede one catch-all deny.")
    if group:
        raise FirewallError("Service suffix is missing a terminal service deny.")
    if set(ports) != set(SERVICES):
        raise FirewallError("All three adopted services require complete allow/deny groups; review missing services manually.")
    migrated = [replace(rule, dst=target) for rule in suffix]
    guards = [Rule(6, "any", 0, target, port, 0) for port in ports]
    return start, migrated, guards


def operations(rules, start, migrated, guards):
    """Only append guards/new rules and delete adopted suffix/guards by index.

    Peak size is original ingress length + number of service guards. Every append
    is read back before deleting anything. Capacity failure stops without a delete.
    New services remain denied until the complete replacement is verified.
    """
    result, current = [], deepcopy(rules)

    def add(rule):
        current[0].append(rule)
        result.append(("add", asdict(rule), encode(current)))

    def delete(index):
        current[0].pop(index)
        result.append(("delete", index, encode(current)))

    for rule in guards:
        add(rule)
    for index in reversed(range(start, len(rules[0]))):
        delete(index)
    for rule in migrated:
        add(rule)
    for index in reversed(range(start, start + len(guards))):
        delete(index)
    return result


class DestinationMigration:
    def __init__(self, service):
        self.service = service
        self.journal = State(service.snapshot.path.with_suffix(".migration.json"))

    def preview_locked(self, source, target):
        service = self.service
        journal = self.journal.load()
        if journal is not None and journal.get("phase") != "complete":
            raise FirewallError("Unfinished destination migration; inspect journal and explicitly resume it.")
        if service.status_locked()["access"] != "blocked":
            raise FirewallError("Migration requires a verified blocked policy.")
        snapshot, plan = service.toggle.saved(), service.read_plan()
        if snapshot is None or snapshot["phase"] != "on" or (plan is not None and (
                plan["mode"] != "blocked" or plan["phase"] != "active")):
            raise FirewallError("Adopt a saved blocked baseline first; open/interrupted access plans cannot migrate.")
        before = service.toggle.router.rules()
        if before != decode(snapshot["before"]):
            raise FirewallError("Router differs from the saved policy; no migration prepared.")
        start, migrated, guards = service_suffix(before, service.toggle.camera, source, target)
        steps = operations(before, start, migrated, guards)
        after = decode(steps[-1][2])
        updated = deepcopy(snapshot)
        updated["before"] = encode(after)
        off = deepcopy(after)
        off[2].pop()
        updated["off"] = encode(off)
        proposal = dict(version=1, router=service.toggle.router.base, camera=service.toggle.camera,
                        source=source, target=target, snapshot=snapshot, updated_snapshot=updated,
                        plan=plan, before=encode(before), after=encode(after), steps=steps,
                        changes=[dict(acl=0, index=start + i, before=asdict(old), after=asdict(new))
                                 for i, (old, new) in enumerate(zip(before[0][start:], migrated))])
        return {**proposal, "approval": digest(proposal)}

    def preview(self, source, target):
        with self.service.locked():
            return self.preview_locked(source, target)

    def apply(self, source, target, approval, *, resume=False):
        with self.service.locked():
            if resume:
                data = self.journal.load()
                if not isinstance(data, dict):
                    raise FirewallError("No migration journal to resume.")
                proposal = data["proposal"]
            else:
                proposal = self.preview_locked(source, target)
                data = dict(version=1, phase="prepared", step=0, proposal=proposal)
            body = {k: v for k, v in proposal.items() if k != "approval"}
            if (proposal["source"] != source or proposal["target"] != target
                    or proposal["approval"] != approval or digest(body) != approval):
                raise FirewallError("Approval does not match the exact policy/destination proposal.")
            service = self.service
            if proposal["router"] != service.toggle.router.base or proposal["camera"] != service.toggle.camera:
                raise FirewallError("Migration journal belongs to another router/camera.")
            if service.read_plan() != proposal["plan"]:
                raise FirewallError("Access restoration intent changed; migration aborted.")
            if service.toggle.saved() not in (proposal["snapshot"], proposal["updated_snapshot"]):
                raise FirewallError("Saved policy changed; migration aborted.")
            if not resume:
                self.journal.save(data)  # Durable exact approval/baseline BEFORE any mutation.
            steps = proposal["steps"]
            while data["step"] < len(steps):
                index = data["step"]
                expected = decode(proposal["before"] if index == 0 else steps[index - 1][2])
                kind, argument, after = steps[index]
                current = service.toggle.router.rules()
                # Explicit resume may acknowledge an applied-but-uncommitted request.
                if not (resume and current == decode(after)):
                    if current != expected:
                        raise FirewallError("Rules changed unexpectedly; stopped without further writes. Inspect migration journal.")
                    if kind == "add":
                        service.toggle.router.add(Rule(**argument), acl=0)
                    else:
                        service.toggle.router.delete(argument, acl=0)
                    if service.toggle.router.rules() != decode(after):
                        raise FirewallError("Migration step could not be verified; no further writes. Inspect/resume explicitly.")
                data["step"] += 1
                self.journal.save(data)
            if service.toggle.router.rules() != decode(proposal["after"]):
                raise FirewallError("Final policy changed; restoration records were not committed.")
            service.snapshot.save(proposal["updated_snapshot"])
            if service.status_locked()["access"] != "blocked":
                raise FirewallError("Migrated policy/restoration snapshot could not be verified.")
            data["phase"] = "complete"
            self.journal.save(data)
            return dict(changed_rules=len(proposal["changes"]), access="blocked", approval=approval)


def detected_proposal(rules, camera, target):
    """Read-only candidate discovery, not implicit ownership or apply authorization."""
    target = private_ipv4(target)
    sources = {r.dst for r in rules[0] if r.proto == 6 and r.dport in SERVICES and r.dst != target}
    if not sources:
        return None
    if len(sources) != 1:
        raise FirewallError("Ambiguous service destinations; review manually.")
    source = next(iter(sources))
    _, migrated, _ = service_suffix(rules, camera, source, target, require_block=False)
    return dict(source=source, target=target, rule_count=len(migrated), authorization_required=True)
