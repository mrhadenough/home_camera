"""Explicit, fail-closed migration of an adopted camera-service ingress suffix.

No list clearing, positional insert, credential migration, or camera-side writes.
A complete-policy approval digest and durable journal permit resumption. The
background monitor applies a detected move after a router address change, and the
script can do it by hand. Other ACL layouts need manual review.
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
    if any(rule.dst == target for rule in rules[0]):
        raise FirewallError("Target already has ingress rules; review overlaps manually.")
    start, suffix, ports = adopted_suffix(rules, camera, source, target, require_block=require_block)
    migrated = [replace(rule, dst=target) for rule in suffix]
    guards = [Rule(6, "any", 0, target, port, 0) for port in ports]
    return start, migrated, guards


def adopted_suffix(rules, camera, source, target=None, *, require_block=True):
    """Validate the adopted service suffix routed to `source`; return (start, suffix, ports)."""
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
                                           for address in (source, target) if address)
        if (rule.src != camera and rule.proto in (0, 6) and rule.dport in (0, *SERVICES) and overlaps):
            raise FirewallError("Earlier ingress rules overlap the services; review manually.")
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
    return start, suffix, ports


def service_destination(rules):
    """The one router address the adopted service rules are routed to."""
    destinations = {r.dst for r in rules[0] if r.proto == 6 and r.dport in SERVICES}
    if len(destinations) != 1:
        raise FirewallError("Service rules must target exactly one router address; review manually.")
    return next(iter(destinations))


def client_plan(rules, camera, source, target):
    """Replace an allowed client address in the service suffix and its camera return rules.

    Order keeps every intermediate fail-closed and the camera Internet block in place,
    and needs only one free slot in the camera list (the ESP32 holds 16 rules a list):
    1. delete the old client's camera return allows (removing allows only narrows);
    2. append the new client's return allows after the terminal camera deny, append a
       copy of that deny, then delete the original, so the camera stays denied;
    3. rebuild the ingress service suffix behind deny guards with the new client.
    """
    source, target = private_ipv4(source), private_ipv4(target)
    if source == target or camera in (source, target):
        raise FirewallError("Client migration requires two distinct client addresses, not the camera.")
    if not (rules[2] and rules[2][-1].blocks_camera(camera)):
        raise FirewallError("Migration requires the camera Internet block to remain present.")
    router = service_destination(rules)
    start, suffix, ports = adopted_suffix(rules, camera, router)
    if not any(r.src == source and r.action in (1, 3) for r in suffix):
        raise NothingToMigrate("No camera service rule allows the old client address.")
    if any(target in (r.src, r.dst) for table in rules for r in table):
        raise FirewallError("The new client address already appears in router rules; review manually.")
    returns = [i for i, r in enumerate(rules[2][:-1])
               if r.proto == 6 and r.src == camera and r.dst == source and r.sport in SERVICES.values()]
    if not returns or any(r.dst == source for i, r in enumerate(rules[2]) if i not in returns):
        raise FirewallError("Old client camera rules are not exact service return allows; review manually.")
    current, result = deepcopy(rules), []

    def add(rule, acl):
        current[acl].append(rule)
        result.append(("add", asdict(rule), encode(current), acl))

    def delete(index, acl):
        current[acl].pop(index)
        result.append(("delete", index, encode(current), acl))

    deny = rules[2][-1]
    for index in reversed(returns):
        delete(index, 2)
    for index in returns:
        add(replace(rules[2][index], dst=target), 2)
    add(deny, 2)
    delete(len(rules[2]) - len(returns) - 1, 2)  # The original terminal deny; its copy now ends the list.
    migrated = [replace(r, src=target) if r.src == source else r for r in suffix]
    guards = [Rule(6, "any", 0, router, port, 0) for port in ports]
    for step in operations(current, start, migrated, guards):
        result.append((*step, 0))
        current = decode(step[2])
    changes = [dict(acl=0, index=start + i, before=asdict(old), after=asdict(new))
               for i, (old, new) in enumerate(zip(suffix, migrated)) if old != new]
    changes += [dict(acl=2, index=i, before=asdict(rules[2][i]), after=asdict(replace(rules[2][i], dst=target)))
                for i in returns]
    return result, changes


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
    """Move the service rules to a new router address. Subclasses change what moves."""
    kind = "destination"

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
        steps, changes = self.plan(before, source, target)
        after = decode(steps[-1][2])
        updated = deepcopy(snapshot)
        updated["before"] = encode(after)
        off = deepcopy(after)
        off[2].pop()
        updated["off"] = encode(off)
        proposal = dict(version=1, router=service.toggle.router.base, camera=service.toggle.camera,
                        source=source, target=target, snapshot=snapshot, updated_snapshot=updated,
                        plan=plan, before=encode(before), after=encode(after), steps=steps,
                        changes=changes, kind=self.kind)
        return {**proposal, "approval": digest(proposal)}

    def plan(self, before, source, target):
        start, migrated, guards = service_suffix(before, self.service.toggle.camera, source, target)
        changes = [dict(acl=0, index=start + i, before=asdict(old), after=asdict(new))
                   for i, (old, new) in enumerate(zip(before[0][start:], migrated))]
        return operations(before, start, migrated, guards), changes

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
                kind, argument, after = steps[index][:3]
                acl = steps[index][3] if len(steps[index]) > 3 else 0  # Older journals: ingress only.
                current = service.toggle.router.rules()
                # Explicit resume may acknowledge an applied-but-uncommitted request.
                if not (resume and current == decode(after)):
                    if current != expected:
                        raise FirewallError("Rules changed unexpectedly; stopped without further writes. Inspect migration journal.")
                    if kind == "add":
                        service.toggle.router.add(Rule(**argument), acl=acl)
                    else:
                        service.toggle.router.delete(argument, acl=acl)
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


class ClientMigration(DestinationMigration):
    """Replace one allowed client (the console server) address in the service rules.

    Shares the destination journal so an interrupted move of either kind is resumed
    before anything else changes.
    """
    kind = "client"

    def plan(self, before, source, target):
        return client_plan(before, self.service.toggle.camera, source, target)


def detected_proposal(rules, camera, target):
    """Read-only candidate discovery; the monitor applies it through DestinationMigration."""
    target = private_ipv4(target)
    sources = {r.dst for r in rules[0] if r.proto == 6 and r.dport in SERVICES and r.dst != target}
    if not sources:
        return None
    if len(sources) != 1:
        raise FirewallError("Ambiguous service destinations; review manually.")
    source = next(iter(sources))
    _, migrated, _ = service_suffix(rules, camera, source, target, require_block=False)
    return dict(source=source, target=target, rule_count=len(migrated))
