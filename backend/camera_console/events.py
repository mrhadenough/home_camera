"""Default-off ONVIF PullPoint consumer with separately opt-in motion capture.

One independent, bounded transport owns a subscription; history reads are local.
Discovered authorities are always rewritten onto the configured camera origin.
"""

from copy import deepcopy
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import wraps
import logging
import os
import re
import sqlite3
import stat
import threading
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import uuid
import xml.etree.ElementTree as ET

from .onvif import OnvifClient, OnvifUnavailable, SOAP, TDS, TT, WSSE, WSU, _child, _path

TEV = "http://www.onvif.org/ver10/events/wsdl"
WSNT = "http://docs.oasis-open.org/wsn/b-2"
WSA = "http://www.w3.org/2005/08/addressing"
ACTIONS = {
    "GetEventProperties": TEV + "/EventPortType/GetEventPropertiesRequest",
    "CreatePullPointSubscription": TEV + "/EventPortType/CreatePullPointSubscriptionRequest",
    "PullMessages": TEV + "/PullPointSubscription/PullMessagesRequest",
    "Renew": "http://docs.oasis-open.org/wsn/bw-2/SubscriptionManager/RenewRequest",
    "Unsubscribe": "http://docs.oasis-open.org/wsn/bw-2/SubscriptionManager/UnsubscribeRequest",
}
logger = logging.getLogger(__name__)
MESSAGES = {"not_configured": "Native events are disabled or ONVIF is not configured.",
            "connecting": "Connecting to native ONVIF events.",
            "subscribed": "PullPoint subscription established; real motion delivery is not independently verified.",
            "unavailable": "Native events unavailable. Check ONVIF mapping, account and firmware support."}


def event_path(address, *, subscription=False):
    if not isinstance(address, str) or not address or len(address) > 2048 or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in address):
        raise ValueError("Invalid subscription address")
    parsed = urlsplit(address)
    if parsed.fragment:
        raise ValueError("Invalid subscription address")
    path = parsed.path
    if subscription and re.fullmatch(r"/event-[0-9]{1,10}_[0-9]{1,10}", path):
        # Tapo returns a root-level PullPoint endpoint, not an /onvif/ path.
        # Validate its authority by the same rules; EventClient still rewrites
        # every request onto the configured origin. Never allow arbitrary paths.
        _path(urlunsplit((parsed.scheme, parsed.netloc, "/onvif/events_service", "", "")))
    else:
        path = _path(urlunsplit((parsed.scheme, parsed.netloc, path, "", "")))
    # Subscription IDs are allowed; arbitrary nested URLs and control characters
    # are not. Re-encode validated tokens, never copy a raw query into requests.
    pairs = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True, max_num_fields=8)
    if len({k for k, _ in pairs}) != len(pairs) or any(
            re.fullmatch(r"[A-Za-z0-9._~-]{1,48}", k) is None or
            re.fullmatch(r"[A-Za-z0-9._~:-]{1,128}", v) is None for k, v in pairs):
        raise ValueError("Invalid subscription identifier")
    return path + ("?" + urlencode(pairs) if pairs else "")


def utc(value):
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError("Invalid event time")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None or not 2000 <= result.year <= 2100:
        raise ValueError("Invalid event time")
    return result


def lease_seconds(response, clock_offset=0.0):
    current = response.findtext(f".//{{{WSNT}}}CurrentTime")
    end = response.findtext(f".//{{{WSNT}}}TerminationTime")
    now = utc(current) if current else datetime.now(timezone.utc) + timedelta(seconds=clock_offset)
    seconds = (utc(end) - now).total_seconds()
    if not 2 <= seconds <= 3600:
        raise ValueError("Invalid event lease")
    return seconds


class EventClient(OnvifClient):
    def __init__(self, account, *, origin=""):
        base_url = account.onvif_url
        if origin:
            device, destination = urlsplit(base_url), urlsplit(origin)
            if (destination.scheme != device.scheme or destination.hostname != device.hostname
                    or destination.username is not None or destination.password is not None
                    or destination.path or destination.query or destination.fragment):
                raise ValueError("Event subscription origin must use the configured camera host and scheme")
            base_url = origin + device.path
        super().__init__(base_url, account.username, account.password)
        # Independent event client only: a PT1S long poll has a bounded 4s budget.
        # This never extends the motor client's transport or fallback bounds.
        self._timeout = 4.0
        parsed = urlsplit(base_url)
        self.origin = urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))
        self.to = self.origin + self._device_path
        self.parameters = []

    def _envelope(self, namespace, action, populate=None):
        root = ET.fromstring(super()._envelope(namespace, action, populate))
        header = root.find(f"{{{SOAP}}}Header")
        _child(header, WSA, "To", self.to)
        _child(header, WSA, "Action", ACTIONS.get(action, namespace + "/" + action))
        _child(header, WSA, "MessageID", "urn:uuid:" + str(uuid.uuid4()))
        _child(_child(header, WSA, "ReplyTo"), WSA, "Address", WSA + "/anonymous")
        for parameter in self.parameters:
            item = deepcopy(parameter)
            item.set(f"{{{WSA}}}IsReferenceParameter", "true")
            header.append(item)
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)

    def _exchange(self, path, body, headers, deadline, guard=None):
        operation = ET.fromstring(body).find(f"{{{SOAP}}}Body")[0].tag.rsplit("}", 1)[-1]
        if operation in ACTIONS:
            headers = {**headers, "Content-Type": f'application/soap+xml; charset=utf-8; action="{ACTIONS[operation]}"'}
        return super()._exchange(path, body, headers, deadline, guard)

    def request(self, path, namespace, action, populate=None, parameters=(), timeout=None):
        if action != "Unsubscribe" and getattr(self, "cancel", None) is not None and self.cancel.is_set():
            raise OnvifUnavailable("Events consumer stopped.")
        self.to = self.origin + path
        self.parameters = parameters
        return self._soap(path, namespace, action, populate, timeout=timeout)

    def clock(self):
        try:
            value = self.request(self._device_path, TDS, "GetSystemDateAndTime", timeout=0.75)
            date = value.find(f".//{{{TT}}}Date")
            clock = value.find(f".//{{{TT}}}Time")
            stamp = datetime(*[int(date.findtext(f"{{{TT}}}{key}")) for key in ("Year", "Month", "Day")],
                             *[int(clock.findtext(f"{{{TT}}}{key}")) for key in ("Hour", "Minute", "Second")], tzinfo=timezone.utc)
            if 2000 <= stamp.year <= 2100:
                self._clock_offset = stamp.timestamp() - time.time()
        except (OnvifUnavailable, ValueError, TypeError, AttributeError):
            self._clock_offset = 0


def normalize(response, secrets=()):
    received = time.time()
    events = []
    for notification in response.findall(f"{{{WSNT}}}NotificationMessage")[:32]:
        topic = (notification.findtext(f"{{{WSNT}}}Topic") or "").strip()
        if not topic or len(topic) > 512 or any(ord(c) < 32 or ord(c) == 127 for c in topic):
            continue
        if any(secret and secret in topic for secret in secrets):
            continue
        parts = [part.rsplit(":", 1)[-1] for part in topic.split("/")]
        motion = "/".join(parts) in {"RuleEngine/CellMotionDetector/Motion", "VideoSource/MotionAlarm", "RuleEngine/MotionRegionDetector/Motion"}
        message = notification.find(f"{{{WSNT}}}Message/{{{TT}}}Message")
        state, device_at = "unknown", None
        if message is not None:
            try:
                device_at = utc(message.get("UtcTime")).isoformat().replace("+00:00", "Z")
            except (ValueError, TypeError):
                pass
            if motion and message.get("PropertyOperation") != "Deleted":
                values = [item.get("Value", "").lower() for item in message.findall(f"{{{TT}}}Data/{{{TT}}}SimpleItem")
                          if item.get("Name") in {"IsMotion", "State", "LogicalState"}]
                if values and all(value in {"true", "1", "on"} for value in values):
                    state = "active"
                elif values and all(value in {"false", "0", "off"} for value in values):
                    state = "inactive"
        events.append({"id": uuid.uuid4().hex, "kind": "motion" if motion else "other", "state": state,
                       "topic": topic, "received_at": received, "device_at": device_at,
                       # The attribute is optional in ONVIF; without it a message reports a change.
                       "trigger": message is not None and message.get("PropertyOperation") in {None, "", "Changed"}})
    return events


def serialized_lifecycle(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        # Separate from the history lock: joining a consumer must not hold its
        # database/callback lock. Configure, retry and stop cannot race each other.
        with self.lifecycle_lock:
            return method(self, *args, **kwargs)
    return call


class Events:
    def __init__(self, settings, account=None, client=None, on_motion=None, on_alert=None):
        self.configured = bool(settings.camera_mode == "live" and account and account.onvif_url)
        self.enabled = bool(settings.onvif_events_enabled and self.configured)
        self.on_motion = on_motion
        self.on_alert = on_alert
        self.alert_enabled = False  # Set from the saved preferences.
        self.motion_enabled = bool(getattr(settings, "motion_recording_enabled", False))
        self.last_motion_result = None
        self.idle_topics = set()  # Reported inactive during this subscription.
        self.synchronized = False  # The first reply may only repeat an old state.
        self.renewable = True  # Until this camera refuses a Renew.
        self.rollover = False  # Planned replacement of an expiring subscription.
        # Camera clocks can reset on reboot; deduplicate within a subscription,
        # not forever against timestamps retained from a previous connection.
        self.subscription_id = uuid.uuid4().hex
        self.path = settings.database.with_name(settings.database.stem + ".events.sqlite3")
        self.account = account
        self.client = client or (EventClient(account) if self.enabled else None)
        self.subscription_origin = getattr(settings, "onvif_events_origin", "")
        self.subscription_client = None
        self.phase = "startup"
        self.secrets = (account.username, account.password) if account else ()
        self.lock = threading.RLock()
        self.lifecycle_lock = threading.RLock()
        self.pull_succeeded = False
        self.wake = threading.Event()
        if self.client is not None:
            self.client.cancel = self.wake
        self.thread = None
        self.initialized = False
        self.state = "not_configured"

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=2)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @serialized_lifecycle
    def configure(self, preferences):
        enabled = preferences.onvif_events_enabled and self.configured
        alert = bool(getattr(preferences, "slack_notifications_enabled", False))
        self.alert_enabled = False
        # Never hold the recorder lock while joining its event callback thread.
        self.motion_enabled = False
        if not enabled:
            self.enabled = False
            self.stop()
        else:
            if self.thread is not None and not self.thread.is_alive():
                self.thread.join()
                self.thread = None
            if not self.enabled or self.thread is None:
                # A timed-out stop keeps its cancellation token until the old
                # consumer actually exits. Never revive it by clearing wake.
                if self.thread is not None:
                    self.stop()
                self.wake.clear()
                if not self.enabled:
                    self.idle_topics.clear()
                    self.last_motion_result = None
                self.enabled = True
                # Arm before spawning so the first Changed notification is not lost.
                self.motion_enabled = preferences.motion_recording_enabled
                self.alert_enabled = alert
                self.start()
        self.motion_enabled = preferences.motion_recording_enabled
        self.alert_enabled = alert


    @serialized_lifecycle
    def retry_start(self):
        """Retry initialization, but never undo an explicit or timed-out stop."""
        if not self.enabled or self.wake.is_set():
            return
        if self.thread is not None and not self.thread.is_alive():
            self.thread.join()
            self.thread = None
        self.start()

    @serialized_lifecycle
    def start(self):
        if not self.enabled or self.thread is not None:
            return
        try:
            if self.client is None:
                self.client = EventClient(self.account)
            self.client.cancel = self.wake
            if self.subscription_client is None:
                self.subscription_client = (EventClient(self.account, origin=self.subscription_origin)
                                            if self.subscription_origin else self.client)
            self.subscription_client.cancel = self.wake
            if getattr(self, "network_ready", None) is not None:
                self.client.network_ready = self.network_ready
                self.subscription_client.network_ready = self.network_ready
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise OSError
            finally:
                os.close(fd)
            for suffix in ("-journal", "-wal", "-shm"):
                if (self.path.parent / (self.path.name + suffix)).is_symlink():
                    raise OSError
            with self.db() as db:
                db.execute("CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY,kind TEXT,state TEXT,topic TEXT,received_at REAL,device_at TEXT)")
                db.execute("CREATE INDEX IF NOT EXISTS events_received ON events(received_at)")
                columns = {row[1] for row in db.execute("PRAGMA table_info(events)")}
                if "subscription_id" not in columns:
                    db.execute("ALTER TABLE events ADD COLUMN subscription_id TEXT NOT NULL DEFAULT ''")
                db.execute("DROP INDEX IF EXISTS events_dedup")
                db.execute("CREATE UNIQUE INDEX IF NOT EXISTS events_lease_dedup ON events(topic,device_at,state,subscription_id) WHERE device_at IS NOT NULL")
            self.initialized = True
            self.state = "connecting"
            self.thread = threading.Thread(target=self._run, daemon=True, name="onvif-events")
            self.thread.start()
        except Exception:
            self.state = "unavailable"
            if self.thread is not None and not self.thread.is_alive():
                self.thread = None

    def _save(self, events):
        if not events:
            return
        with self.lock, self.db() as db:
            inserted = []
            for event in events:
                cursor = db.execute("""INSERT OR IGNORE INTO events
                    (id,kind,state,topic,received_at,device_at,subscription_id)
                    VALUES (:id,:kind,:state,:topic,:received_at,:device_at,:subscription_id)""",
                    {**event, "subscription_id": self.subscription_id})
                if cursor.rowcount:
                    inserted.append(event)
            db.execute("DELETE FROM events WHERE id NOT IN (SELECT id FROM events ORDER BY received_at DESC,id DESC LIMIT 1000)")
        # Only newly received motion can trigger capture; history and the state a
        # new subscription starts with never do. Repeated reports are passed on:
        # they tell the recorder that the motion continues.
        for event in inserted:
            if event["kind"] != "motion":
                continue
            topic = event["topic"]
            if event["state"] == "inactive":
                self.idle_topics.add(topic)
            elif event["state"] == "active":
                # The C200C labels every message Initialized and reports nothing while
                # idle. So only an active state in the first reply can be an old one.
                fresh = event.get("trigger") or self.synchronized or topic in self.idle_topics
                record = self.enabled and self.motion_enabled and self.on_motion
                alert = self.enabled and self.alert_enabled and self.on_alert
                if not (record or alert):
                    continue
                if not fresh:
                    logger.warning("Motion was already active when the event subscription started; waiting for the next report.")
                    continue
                if alert:
                    self.on_alert()
                if not record:
                    continue
                result = self.on_motion()
                if result == "unavailable" and self.last_motion_result != result:
                    logger.warning("Motion was detected but a recording could not start.")
                self.last_motion_result = result

    def motion_listening(self):
        with self.lock:
            return self.enabled and self.motion_enabled and self.state == "subscribed" and self.on_motion is not None

    def status(self):
        with self.lock:
            items = []
            if self.initialized:
                with self.db() as db:
                    items = [dict(row) for row in db.execute("SELECT id,kind,state,topic,received_at,device_at FROM events ORDER BY received_at DESC,id DESC LIMIT 100")]
            if not self.enabled and not self.initialized:
                return {"items": [], "subscription": "not_configured",
                        "motion_recording": {"enabled": self.motion_enabled, "listening": False,
                                             "last_result": self.last_motion_result}}
            state = self.state if self.enabled else "not_configured"
            return {"items": items, "subscription": state, "message": MESSAGES[state],
                    "last_event_at": items[0]["received_at"] if items else None,
                    "motion_recording": {"enabled": self.motion_enabled,
                                         "listening": self.enabled and self.motion_enabled and self.state == "subscribed" and self.on_motion is not None,
                                         "last_result": self.last_motion_result}}

    def _cycle(self):
        client = self.client
        self.phase = "clock"
        client.clock()
        subscription_client = self.subscription_client or client
        subscription_client._clock_offset = getattr(client, "_clock_offset", 0.0)
        def category(operation):
            _child(operation, TDS, "Category", "Events")
        self.phase = "capabilities"
        caps = client.request(client._device_path, TDS, "GetCapabilities", category)
        address = caps.findtext(f"{{{TDS}}}Capabilities/{{{TT}}}Events/{{{TT}}}XAddr")
        endpoint = event_path(address)
        self.phase = "event_properties"
        client.request(endpoint, TEV, "GetEventProperties")
        def initial(operation):
            _child(operation, TEV, "InitialTerminationTime", "PT60S")
        self.phase = "subscribe"
        created = client.request(endpoint, TEV, "CreatePullPointSubscription", initial)
        reference = created.find(f"{{{TEV}}}SubscriptionReference")
        self.phase = "subscription_address"
        subscription = event_path(reference.findtext(f"{{{WSA}}}Address"), subscription=True)
        parameters = list(reference.find(f"{{{WSA}}}ReferenceParameters")) if reference.find(f"{{{WSA}}}ReferenceParameters") is not None else []
        if len(parameters) > 16 or any(len(ET.tostring(item)) > 1024 or item.tag.startswith(tuple("{" + ns + "}" for ns in (SOAP, WSSE, WSU, WSA))) for item in parameters):
            raise ValueError("Invalid event reference parameters")
        # Once the destination/parameters are safe, every later failure must
        # release this subscription, including a rejected/malformed lease.
        try:
            self.phase = "lease"
            duration = lease_seconds(created)
            started = time.monotonic()
            renew_at = started + duration / 2
            # Replace the lease before it ends: one pull may take four seconds.
            ends_at = started + max(duration - 5, duration / 2)
            # After an outage the first reply only establishes state. A planned
            # replacement has no gap, so motion in its first reply is current.
            self.subscription_id = uuid.uuid4().hex
            if not self.rollover:
                self.idle_topics.clear()
            self.synchronized = self.rollover
            self.rollover = False
            self.state = "subscribed"
            while not self.wake.is_set():
                now = time.monotonic()
                if now >= ends_at:
                    self.rollover = True
                    return
                if self.renewable and now >= renew_at:
                    def renew(operation):
                        _child(operation, WSNT, "TerminationTime", "PT60S")
                    self.phase = "renew"
                    try:
                        renewed = subscription_client.request(subscription, WSNT, "Renew", renew, parameters)
                        duration = lease_seconds(renewed, getattr(client, "_clock_offset", 0.0))
                        now = time.monotonic()
                        renew_at = now + duration / 2
                        ends_at = now + max(duration - 5, duration / 2)
                    except (OnvifUnavailable, ValueError):
                        if self.wake.is_set():
                            break  # Stopping, not a refusal.
                        # Some Tapo firmware refuses Renew. The lease is still valid:
                        # keep listening, then replace it without reporting an outage.
                        self.renewable = False
                        logger.info("Camera did not renew the event subscription; it will be replaced instead.")
                        continue
                def pull(operation):
                    _child(operation, TEV, "Timeout", "PT1S")
                    _child(operation, TEV, "MessageLimit", "32")
                self.phase = "pull"
                result = subscription_client.request(subscription, TEV, "PullMessages", pull, parameters)
                self.phase = "store"
                self._save(normalize(result, self.secrets))
                self.synchronized = True
                self.pull_succeeded = True
                if result.find(f"{{{TEV}}}TerminationTime") is not None:
                    # Pulling may itself extend the lease; believe a stated end.
                    try:
                        end = utc(result.findtext(f"{{{TEV}}}TerminationTime"))
                        left = (end - utc(result.findtext(f"{{{TEV}}}CurrentTime"))).total_seconds()
                        if 10 <= left <= 3600:
                            ends_at = time.monotonic() + left - 5
                    except ValueError:
                        pass
                self.wake.wait(0.1)  # Prevent a busy loop on immediate empty replies.
        finally:
            try:
                subscription_client.request(subscription, WSNT, "Unsubscribe", parameters=parameters, timeout=1.5)
            except Exception:
                pass

    def _run(self):
        backoff = 1
        while not self.wake.is_set():
            try:
                self.pull_succeeded = False
                if not self.rollover:
                    self.state = "connecting"
                self._cycle()
                backoff = 1
                if self.rollover:
                    continue
            except Exception:
                # No camera XML, addresses, identifiers or raw exceptions in logs/API.
                self.state = "unavailable"
                self.rollover = False
                if self.pull_succeeded:
                    backoff = 1  # A recovered subscription replenishes outage backoff.
                logger.warning("ONVIF events cycle failed during %s.", self.phase)
            if self.wake.wait(backoff):
                break
            backoff = min(backoff * 2, 30)

    @serialized_lifecycle
    def stop(self):
        self.wake.set()
        if self.thread is not None:
            self.thread.join(timeout=12)  # Active request <=4s, cleanup <=1.5s.
            if self.thread.is_alive():
                raise RuntimeError("Events consumer did not stop")
            self.thread = None
        self.state = "not_configured"
