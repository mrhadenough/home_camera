"""Authenticated service boundary for the optional ESP32 camera Internet toggle."""

from contextlib import contextmanager
import hashlib
import logging
import math
import threading
import time

from .config import Settings
from .router_firewall import FirewallError, Router, State, Toggle, decode
from .firewall_migration import DestinationMigration, detected_proposal
from .router_network import RouterNetwork

log = logging.getLogger(__name__)

# After a failed automatic rule move, wait before trying again so access is not toggled repeatedly.
REPAIR_RETRY_SECONDS = 300


class CameraFirewall:
    def __init__(self, settings: Settings, *, password: str | None = None):
        self.configured = bool(settings.router_url and settings.camera_ipv4)
        self.guard = threading.Lock()
        self.stop_event = threading.Event()
        self.worker = None
        self.restore_failed = False
        self.last_health = None
        self.health_checked_at = None
        self.repair_failed = False
        self.repair_retry_at = 0.0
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
        self.migration = DestinationMigration(self)
        # Persistent access closed only so the rules could move; reopened afterwards.
        self.reopen = State(directory / f"{key}.reopen.json")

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
                        f" The router address changed to {proposal['target']}, but camera service rules could not be "
                        "updated automatically yet; retrying. Inspect the router if this persists."
                        if self.repair_failed else
                        f" The router address changed to {proposal['target']}; camera service rules are being "
                        "updated automatically."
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
            return self.unknown("Connect the camera in Settings first.", False)
        try:
            with self.locked():
                return self.status_locked()
        except (FirewallError, OSError, ValueError, TypeError, KeyError):
            return self.unknown("Router or saved policy could not be verified. Do not assume the camera is blocked.")

    def change(self, action, duration_seconds=None):
        if not self.configured:
            raise FirewallError("Firewall controls are not configured")
        with self.locked():
            # The person's choice replaces any access the automatic repair meant to reopen.
            self.reopen.path.unlink(missing_ok=True)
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
                mode = "temporary" if action == "allow_temporary" else "persistent"
                deadline = math.ceil(time.time()) + duration_seconds if mode == "temporary" else None
                self.open_locked(mode, deadline)
            result = self.status_locked()
            expected = "blocked" if action == "block" else "allowed"
            if result["access"] != expected:
                raise FirewallError("Firewall change could not be verified")
            return result

    def open_locked(self, mode, deadline):
        if self.status_locked()["access"] != "blocked":
            raise FirewallError("Only a verified blocked policy can be opened")
        # Persist recovery intent BEFORE removing any rule. Toggle.off separately
        # fsyncs its exact snapshot before deleting just the terminal deny.
        self.save_plan(mode, deadline, phase="prepared")
        self.toggle.off()
        self.save_plan(mode, deadline)

    def close_for_repair(self):
        """Rules move only under a verified block: remember persistent access, then block."""
        with self.locked():
            if self.status_locked()["access"] != "allowed":
                return
            # A temporary window is closed early; restarts close those windows too.
            if self.read_plan()["mode"] == "persistent" and self.reopen.load() is None:
                self.reopen.save({"mode": "persistent"})
            self.toggle.on()
            self.save_plan("blocked")
            self.restore_failed = False

    def reopen_after_repair(self, *, give_back=False):
        with self.locked():
            if self.reopen.load() is None:
                return
            status = self.status_locked()
            if status["access"] != "blocked" or ("destination_migration" in status and not give_back):
                return  # Keep the intent until the rules are current and verified.
            self.open_locked("persistent", None)
            if self.status_locked()["access"] != "allowed":
                raise FirewallError("Reopened access could not be verified")
            self.reopen.path.unlink()

    def repair_destinations(self, proposal):
        """Follow a router address change by moving the camera service rules to it.

        Uses the journaled, step-verified migration with its own approval digest. An
        interrupted move resumes from its journal; unexpected rules stop it without guessing.
        """
        journal = self.migration.journal.load()
        unfinished = isinstance(journal, dict) and journal.get("phase") != "complete"
        if not unfinished and (not proposal or time.monotonic() < self.repair_retry_at):
            self.reopen_after_repair()
            return False
        try:
            if unfinished:
                plan = journal["proposal"]
                self.migration.apply(plan["source"], plan["target"], plan["approval"], resume=True)
                target = plan["target"]
            else:
                self.close_for_repair()
                preview = self.migration.preview(proposal["source"], proposal["target"])
                self.migration.apply(proposal["source"], proposal["target"], preview["approval"])
                target = proposal["target"]
            self.reopen_after_repair()
        except (FirewallError, OSError, ValueError, TypeError, KeyError):
            if not self.repair_failed:
                log.warning("Camera service rules could not be moved to the new router address; "
                            "retrying without guessing. Inspect the router if this persists.")
            self.repair_failed = True
            self.repair_retry_at = time.monotonic() + REPAIR_RETRY_SECONDS
            try:  # If no move started, give back persistent access on the old rules.
                journal = self.migration.journal.load()
                if not (isinstance(journal, dict) and journal.get("phase") != "complete"):
                    self.reopen_after_repair(give_back=True)
            except (FirewallError, OSError, ValueError, TypeError, KeyError):
                pass
            return True
        log.info("Camera service rules moved to %s after a router address change.", target)
        self.repair_failed = False
        self.repair_retry_at = 0.0
        return True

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
        """Observe policy even with no browser open; follow router address changes, never other drift."""
        status = self.status()
        try:
            if self.repair_destinations(status.get("destination_migration")):
                status = self.status()
        except (FirewallError, OSError, ValueError, TypeError, KeyError):
            pass  # Unreadable repair state: the status below already reports it.
        health = (status["access"], status["mode"])
        if health != self.last_health:
            if status["access"] == "unknown":
                log.warning("Camera firewall health is unknown; inspect router connectivity and policy. Monitoring will retry without rewriting ACLs.")
            elif self.last_health is not None:
                log.info("Camera firewall policy is observable again (access=%s, mode=%s).", *health)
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
