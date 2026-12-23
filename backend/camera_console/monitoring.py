"""Camera checks, clock correction and initialization recovery, independent of browsers."""

import logging
import threading

log = logging.getLogger(__name__)


class RecoveryMonitor:
    def __init__(self, camera, events, interval=30):
        self.camera = camera
        self.events = events
        self.interval = interval
        self.wake = threading.Event()
        self.thread = None

    def poll(self):
        # The camera probe is cached, read-only and respects ONVIF's movement lock.
        # Never clear movement uncertainty, replay commands or apply saved drafts.
        probe = getattr(self.camera, "probe", None)
        if probe is not None:
            try:
                probe()
            except Exception:
                log.warning("Automatic camera diagnostics could not be refreshed; retrying.")
        fix_clock = getattr(self.camera, "fix_clock", None)
        if fix_clock is not None:
            try:
                fix_clock()
            except Exception:
                log.warning("Camera clock could not be checked; retrying.")
        try:
            self.events.retry_start()
        except Exception:
            log.warning("Event initialization recovery is unavailable; retrying.")

    def start(self):
        if self.thread is not None:
            return
        self.wake.clear()
        self.thread = threading.Thread(target=self.run, name="camera-recovery", daemon=True)
        self.thread.start()

    def run(self):
        while not self.wake.wait(self.interval):
            self.poll()

    def stop(self):
        self.wake.set()
        if self.thread is not None:
            # Join before stopping the event consumer so it cannot be revived by
            # an in-flight recovery check. Probes have bounded network timeouts.
            self.thread.join()
            self.thread = None
