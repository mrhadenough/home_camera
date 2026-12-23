"""Authenticated service boundary for the optional ESP32 camera Internet toggle."""

from contextlib import contextmanager
import hashlib
import logging
import math
import threading
import time

from .config import Settings
from .router_firewall import FirewallError, Router, State, Toggle, decode
from .firewall_migration import detected_proposal
from .router_network import RouterNetwork

log = logging.getLogger(__name__)


class CameraFirewall:
    def __init__(self, settings: Settings, *, password: str | None = None):
        self.configured = bool(settings.router_url and settings.camera_ipv4)
        self.guard = threading.Lock()
        self.stop_event = threading.Event()
        self.worker = None
        self.restore_failed = False
        self.last_health = None
        self.health_checked_at = None
        if not self.configured:
            return
        if password is None and settings.router_password_file:
            password = settings.router_password_file.read_text().rstrip("\r\n")
        password = password or None
        route = {"connect_host": settings.router_hostname} if settings.router_hostname else {}
        router = Router(settings.router_url, password=password, timeout=2, **route)
        if settings.router_hostname:
            router.network_ready = RouterNetwork(settings).ready
        key = hashlib.sha256((router.base + "|" + settings.camera_ipv4).encode()).hexdigest()[:16]
        directory = settings.database.parent / "firewall"
        router_key = hashlib.sha256(router.base.encode()).hexdigest()[:16]
        self.router_lock = State(directory / f"{router_key}.router")
        self.snapshot = State(directory / f"{key}.rules.json")
        self.plan = State(directory / f"{key}.access.json")
        self.toggle = Toggle(router, settings.camera_ipv4, self.snapshot)
        self.network = RouterNetwork(settings)

    @contextmanager
    def locked(self):
        # One API worker; the file lock also serializes independent service instances.
        with self.guard, self.router_lock.locked():
            yield

    def read_plan(self):
        plan = self.plan.load()
        if plan is None:
            return None
        if (not isinstance(plan, dict) or plan.get("version") != 1
                or plan.get("router") != self.toggle.router.base
                or plan.get("camera") != self.toggle.camera
                or plan.get("mode") not in {"blocked", "temporary", "persistent"}
                or plan.get("phase") not in {"prepared", "active"}):
            raise FirewallError("Invalid Internet access state; inspect the saved files")
        deadline = plan.get("restore_at")
        if plan["mode"] == "temporary":
            if (type(deadline) not in {int, float} or not math.isfinite(deadline) or deadline <= 0):
                raise FirewallError("Invalid temporary access deadline")
        elif deadline is not None:
            raise FirewallError("Unexpected restoration deadline")
        return plan

    def save_plan(self, mode, restore_at=None, phase="active"):
        self.plan.save(dict(version=1, router=self.toggle.router.base, camera=self.toggle.camera,
                            mode=mode, restore_at=restore_at, phase=phase))

    @staticmethod
    def unknown(message, configured=True):
        return dict(configured=configured, access="unknown",
                    mode="unknown" if configured else "not_configured", restore_at=None, message=message)

    def destination_status(self, result, rules):
        """Enrich access state with read-only, explicitly unapproved ACL candidates."""
        network = self.network.status()
        if network["enabled"] and network["state"] == "ready":
            try:
                proposal = detected_proposal(rules, self.toggle.camera, network["active_ipv4"])
                if proposal:
                    result["destination_migration"] = proposal
                    result["message"] += (
                        f" Service destinations still target {proposal['source']}; "
                        f"proposed migration to {proposal['target']} ({proposal['rule_count']} rules). "
                        "Review with scripts/migrate_firewall.py; explicit approval and a blocked policy are required."
                    )
            except (FirewallError, ValueError):
                result["message"] += " Service destinations need manual review; no automatic ACL changes were made."
        return result

    def status_locked(self):
        plan = self.read_plan()
        rules, matches = self.toggle.status()
        saved = self.toggle.saved()
        if matches:
            if len(matches) != 1 or matches[0] != len(rules[2]) - 1:
                return self.unknown("Camera deny is not a unique terminal rule; inspect the router.")
            if saved is not None and rules != decode(saved["before"]):
                return self.unknown("Rules differ from the saved policy; inspect the router before changing access.")
            return self.destination_status(
                dict(configured=True, access="blocked", mode="blocked", restore_at=None,
                     message="Camera IPv4 catch-all deny is present. Rule state only, not a connectivity audit."), rules)
        if saved is None or rules != decode(saved["off"]):
            return self.unknown("Camera block is absent or rules changed outside this console. Inspect the router.")
        if plan is None or plan["mode"] == "blocked":
            return self.unknown("Camera block is absent without a recorded access mode. Restore the block.")
        if plan["phase"] != "active":
            return self.unknown("An interrupted firewall change needs recovery; do not assume the camera is blocked.")
        message = "Camera IPv4 catch-all deny is absent; telemetry and queued uploads may be sent."
        if self.restore_failed or (plan["mode"] == "temporary" and time.time() >= plan["restore_at"]):
            message += " Automatic restoration is pending or failed; verify the router immediately."
        return self.destination_status(dict(configured=True, access="allowed", mode=plan["mode"],
                                            restore_at=plan["restore_at"], message=message), rules)

    def status(self):
        if not self.configured:
            return self.unknown("Configure the NAT router and camera IPv4 in Settings to enable this feature.", False)
        try:
            with self.locked():
                return self.status_locked()
        except (FirewallError, OSError, ValueError, TypeError, KeyError):
            return self.unknown("Router or saved policy could not be verified. Do not assume the camera is blocked.")

    def change(self, action, duration_seconds=None):
        if not self.configured:
            raise FirewallError("Firewall controls are not configured")
        with self.locked():
            if action == "block":
                # Restore first; never discard an open-window intent before verification.
                self.toggle.on()
                self.save_plan("blocked")
                self.restore_failed = False
            else:
                if action not in {"allow_temporary", "allow_persistent"}:
                    raise FirewallError("Unsupported action")
                if action == "allow_temporary" and (type(duration_seconds) is not int or not 30 <= duration_seconds <= 3600):
                    raise FirewallError("Temporary access requires a duration of 30–3600 seconds")
                if self.status_locked()["access"] != "blocked":
                    raise FirewallError("Only a verified blocked policy can be opened")
                # Persist recovery intent BEFORE removing any rule. Toggle.off separately
                # fsyncs its exact snapshot before deleting just the terminal deny.
                mode = "temporary" if action == "allow_temporary" else "persistent"
                deadline = math.ceil(time.time()) + duration_seconds if mode == "temporary" else None
                self.save_plan(mode, deadline, phase="prepared")
                self.toggle.off()
                self.save_plan(mode, deadline)
            result = self.status_locked()
            expected = "blocked" if action == "block" else "allowed"
            if result["access"] != expected:
                raise FirewallError("Firewall change could not be verified")
            return result

    def reconcile(self, recover=False):
        if not self.configured:
            return
        try:
            with self.locked():
                plan = self.read_plan()
                # An orphaned managed snapshot is recovered fail-closed, never guessed open.
                orphan = plan is None and (saved := self.toggle.saved()) is not None and saved["phase"] in {"prepared", "off"}
                interrupted = plan and plan["phase"] == "prepared"
                due = plan and plan["mode"] == "temporary" and (
                    recover or self.restore_failed or time.time() >= plan["restore_at"]
                )
                if orphan or interrupted or due:
                    self.toggle.on()
                    self.save_plan("blocked")
                    self.restore_failed = False
        except (FirewallError, OSError, ValueError, TypeError, KeyError):
            self.restore_failed = True
            log.warning("Camera firewall restoration/state could not be verified; inspect router rules. Retrying while API runs.")

    def start(self):
        if not self.configured:
            return
        # Any temporary window is closed early on restart. Persistent choices survive.
        self.reconcile(recover=True)
        self.stop_event.clear()
        self.worker = threading.Thread(target=self.run, name="camera-firewall-restore", daemon=True)
        self.worker.start()

    def monitor(self):
        """Observe policy even with no browser open; never repair unknown ACL drift."""
        status = self.status()
        migration = status.get("destination_migration")
        health = (status["access"], status["mode"], repr(migration))
        if health != self.last_health:
            if status["access"] == "unknown":
                log.warning("Camera firewall health is unknown; inspect router connectivity and policy. Monitoring will retry without rewriting ACLs.")
            elif self.last_health is not None:
                log.info("Camera firewall policy is observable again (access=%s, mode=%s).", *health[:2])
            if migration:
                log.warning("Camera service ACL destination migration proposed (%s -> %s, %s rules); explicit operator approval required.",
                            migration["source"], migration["target"], migration["rule_count"])
        self.last_health = health
        self.health_checked_at = time.time()
        return status

    def run(self):
        next_check = 0
        while not self.stop_event.wait(2):
            self.reconcile()
            if time.monotonic() >= next_check:
                self.monitor()
                next_check = time.monotonic() + 10

    def stop(self):
        if self.worker is not None:
            self.stop_event.set()
            self.worker.join()
            self.reconcile(recover=True)
