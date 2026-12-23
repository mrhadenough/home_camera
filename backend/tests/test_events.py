"""Native events against fake SOAP only. No configured camera or router requests."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import threading
import uuid
import xml.etree.ElementTree as ET

import pytest

from camera_console.events import ACTIONS, EventClient, Events, TEV, WSNT, WSA, event_path, lease_seconds, normalize
from camera_console.onvif import SOAP, TDS, TT, OnvifUnavailable


def xml(text):
    return ET.fromstring(f'<root xmlns:tev="{TEV}" xmlns:wsnt="{WSNT}" xmlns:wsa="{WSA}" xmlns:tt="{TT}" xmlns:tds="{TDS}">{text}</root>')


def lease():
    return f'<wsnt:CurrentTime>2026-01-01T00:00:00Z</wsnt:CurrentTime><wsnt:TerminationTime>2026-01-01T00:01:00Z</wsnt:TerminationTime>'


def notice(topic="tns1:RuleEngine/CellMotionDetector/Motion", value="true", operation="Changed"):
    return f'<wsnt:NotificationMessage><wsnt:Topic>{topic}</wsnt:Topic><wsnt:Message><tt:Message UtcTime="2026-01-01T00:00:00Z" PropertyOperation="{operation}"><tt:Data><tt:SimpleItem Name="IsMotion" Value="{value}"/></tt:Data></tt:Message></wsnt:Message></wsnt:NotificationMessage>'


@pytest.fixture
def account():
    return SimpleNamespace(onvif_url="http://router.invalid:2020/onvif/device_service", username="fixture-user", password="fixture-password")


@pytest.fixture
def settings(tmp_path):
    return SimpleNamespace(database=tmp_path / "console.sqlite3", onvif_events_enabled=True, camera_mode="live")


class FakeClient:
    _device_path = "/onvif/device_service"
    def __init__(self):
        self.calls = []
        self.payload = notice()
        self.service = None
        self.fail_pull = False
        self.subscription_address = "http://camera-lan.invalid:2020/onvif/subscription?Idx=abc-123"

    def clock(self):
        self.calls.append(("clock", None, None))

    def request(self, path, namespace, action, populate=None, parameters=(), timeout=None):
        body = ET.Element(f"{{{namespace}}}{action}")
        if populate:
            populate(body)
        self.calls.append((action, path, body))
        if action == "GetCapabilities":
            return xml('<tds:Capabilities><tt:Events><tt:XAddr>http://camera-lan.invalid:2020/onvif/events_service</tt:XAddr></tt:Events></tds:Capabilities>')
        if action == "CreatePullPointSubscription":
            return xml(f'<tev:SubscriptionReference><wsa:Address>{self.subscription_address}</wsa:Address><wsa:ReferenceParameters><tt:SubscriptionID>fixture-id</tt:SubscriptionID></wsa:ReferenceParameters></tev:SubscriptionReference>' + lease())
        if action == "Renew":
            return xml(lease())
        if action == "PullMessages":
            self.service.wake.set()
            if self.fail_pull:
                raise OnvifUnavailable("secret camera XML")
            return xml(self.payload)
        return xml("")


def service(settings, account, monkeypatch):
    client = FakeClient()
    result = Events(settings, account, client)
    client.service = result
    monkeypatch.setattr(result, "_run", lambda: None)
    result.start()
    result.thread.join(1)
    return result, client


def test_default_off_never_constructs_transport_or_opens_history(settings, account, monkeypatch):
    settings.onvif_events_enabled = False
    monkeypatch.setattr("camera_console.events.EventClient", lambda *_: pytest.fail("must not construct a device client"))
    result = Events(settings, account)
    result.start()
    assert result.thread is None and not result.path.exists()
    assert result.status() == {"items": [], "subscription": "not_configured",
                               "motion_recording": {"enabled": False, "listening": False, "last_result": None}}
    result.stop()


def test_subscription_pull_renew_unsubscribe_and_persistent_history(settings, account, monkeypatch):
    result, client = service(settings, account, monkeypatch)
    clock = iter([0, 31, 31])
    monkeypatch.setattr("camera_console.events.time.monotonic", lambda: next(clock))
    result._cycle()
    calls = [call[0] for call in client.calls]
    assert calls == ["clock", "GetCapabilities", "GetEventProperties", "CreatePullPointSubscription", "Renew", "PullMessages", "Unsubscribe"]
    pull = next(call for call in client.calls if call[0] == "PullMessages")
    assert pull[1] == "/onvif/subscription?Idx=abc-123"
    assert pull[2].findtext(f"{{{TEV}}}Timeout") == "PT1S"
    assert pull[2].findtext(f"{{{TEV}}}MessageLimit") == "32"
    status = result.status()
    assert status["subscription"] == "subscribed"
    assert status["items"][0]["kind"] == "motion" and status["items"][0]["state"] == "active"
    assert "fixture-password" not in str(status) and "camera-lan.invalid" not in str(status)
    second = Events(settings, account, FakeClient())
    monkeypatch.setattr(second, "_run", lambda: None)
    second.start()
    second.thread.join(1)
    assert second.status()["items"] == status["items"]
    result.stop()
    second.stop()


def test_tapo_root_subscription_pulls_motion_triggers_recording_and_unsubscribes(settings, account, monkeypatch):
    settings.motion_recording_enabled = True
    result, client = service(settings, account, monkeypatch)
    client.subscription_address = "http://camera-lan.invalid:2020/event-1024_1024"
    calls = []
    result.on_motion = lambda: calls.append("motion") or "started"
    result._cycle()
    assert calls == ["motion"]
    assert result.status()["motion_recording"]["last_result"] == "started"
    assert result.status()["items"][0]["state"] == "active"
    assert [(action, path) for action, path, _ in client.calls if action in {"PullMessages", "Unsubscribe"}] == [
        ("PullMessages", "/event-1024_1024"), ("Unsubscribe", "/event-1024_1024")]
    result.stop()



def test_explicit_mapped_origin_routes_subscription_operations_separately(settings, account, monkeypatch):
    settings.onvif_events_origin = "http://router.invalid:1024"
    primary, subscription = FakeClient(), FakeClient()
    primary.subscription_address = "http://camera-lan.invalid:1024/event-1024_1024"
    origins = []
    def transport(account, *, origin=""):
        origins.append(origin)
        return subscription
    monkeypatch.setattr("camera_console.events.EventClient", transport)
    result = Events(settings, account, client=primary)
    subscription.service = result
    monkeypatch.setattr(result, "_run", lambda: None)
    result.start()
    result.thread.join(1)
    assert origins == [settings.onvif_events_origin]
    assert subscription.cancel is result.wake
    clock = iter([0, 31, 31])
    monkeypatch.setattr("camera_console.events.time.monotonic", lambda: next(clock))
    result._cycle()
    assert [action for action, _, _ in primary.calls] == [
        "clock", "GetCapabilities", "GetEventProperties", "CreatePullPointSubscription"]
    assert [action for action, _, _ in subscription.calls] == ["Renew", "PullMessages", "Unsubscribe"]
    assert all(path == "/event-1024_1024" for _, path, _ in subscription.calls)
    assert result.status()["items"][0]["state"] == "active"
    result.stop()



def test_pull_failure_still_unsubscribes_and_does_not_fake_a_motion_event(settings, account, monkeypatch):
    result, client = service(settings, account, monkeypatch)
    client.fail_pull = True
    with pytest.raises(OnvifUnavailable):
        result._cycle()
    assert client.calls[-1][0] == "Unsubscribe"
    assert result.status()["items"] == []
    result.stop()


def test_rejected_lease_still_releases_an_already_created_subscription(settings, account, monkeypatch):
    result, client = service(settings, account, monkeypatch)
    request = client.request
    def invalid_lease(path, namespace, action, *args, **kwargs):
        response = request(path, namespace, action, *args, **kwargs)
        if action == "CreatePullPointSubscription":
            response.find(f"{{{WSNT}}}TerminationTime").text = "2026-01-02T00:00:00Z"
        return response
    monkeypatch.setattr(client, "request", invalid_lease)
    with pytest.raises(ValueError, match="Invalid event lease"):
        result._cycle()
    assert client.calls[-1][0] == "Unsubscribe"
    result.stop()



@pytest.mark.parametrize("address", ["/event-1024_1024", "http://camera-lan.invalid:2020/event-0_65535"])
def test_tapo_root_path_is_accepted_only_as_subscription(address):
    with pytest.raises(ValueError):
        event_path(address)
    assert event_path(address, subscription=True) == address[address.index("/event-"):]


@pytest.mark.parametrize("subscription", [False, True])
@pytest.mark.parametrize("address", [
    "http://user:pass@camera.invalid/onvif/subscription", "/admin", "/onvif/../admin", "/onvif/%2e%2e/admin",
    "/onvif/sub?url=http%3A%2F%2Fevil.invalid", "/onvif/sub?Idx=a&Idx=b", "/onvif/sub?Idx=",
    "/onvif/sub#fragment", "/onvif/sub\n?Idx=a", "file:///onvif/sub", "//evil.invalid/onvif/sub", None,
    "/event-1_2/../admin", "/event-1_2/admin", "/event-1_2%2fadmin", "/event-1_2/", "/event-1_x",
    "/event-12345678901_1", "/admin", "http://user:pass@camera.invalid/event-1_2", "//evil.invalid/event-1_2",
    "/event-1_2?url=http%3A%2F%2Fevil.invalid", "/event-1_2?Idx=a&Idx=b", "/event-1_2#fragment",
])
def test_unsafe_subscription_references_are_rejected(address, subscription):
    with pytest.raises((ValueError, TypeError)):
        event_path(address, subscription=subscription)


@pytest.mark.parametrize("value,state", [("true", "active"), ("1", "active"), ("false", "inactive"), ("0", "inactive"), ("surprise", "unknown")])
def test_only_known_motion_values_become_motion_states(value, state):
    item = normalize(xml(notice(value=value)))[0]
    assert item["kind"] == "motion" and item["state"] == state
    assert len(item["id"]) == 32 and item["device_at"].endswith("Z")
    assert normalize(xml(notice(operation="Deleted")))[0]["state"] == "unknown"


def test_unknown_topics_are_not_person_or_tracking_inferences_and_secrets_are_dropped():
    assert normalize(xml(notice(topic="tns1:OtherMotionWord")))[0]["kind"] == "other"
    assert normalize(xml(notice(topic="tns1:OtherMotionWord")))[0]["state"] == "unknown"
    assert normalize(xml(notice(topic="fixture-password")), ("fixture-password",)) == []
    assert normalize(xml(notice(topic="x" * 513))) == []
    assert len(normalize(xml(notice() * 100))) == 32


def test_background_lifecycle_is_single_consumer_and_stops_cleanly(settings, account):
    client = FakeClient()
    result = Events(settings, account, client)
    client.service = result
    result.start()
    thread = result.thread
    result.start()
    assert result.thread is thread
    thread.join(2)
    assert not thread.is_alive()
    assert [call[0] for call in client.calls].count("CreatePullPointSubscription") == 1
    assert client.calls[-1][0] == "Unsubscribe"
    result.stop()


def test_failed_subscription_uses_bounded_backoff_without_inventing_events(settings, account, monkeypatch, caplog):
    result = Events(settings, account, FakeClient())
    result.phase = "subscription_address"
    waits = []
    class Wake:
        def is_set(self):
            return False
        def wait(self, seconds):
            waits.append(seconds)
            return len(waits) == 3
    result.wake = Wake()
    def fail():
        raise OSError("secret upstream XML")
    monkeypatch.setattr(result, "_cycle", fail)
    result._run()
    assert waits == [1, 2, 4]
    assert result.status()["subscription"] == "unavailable" and result.status()["items"] == []
    assert "cycle failed during subscription_address" in caplog.text
    assert "secret upstream XML" not in caplog.text


def test_duplicate_camera_notifications_are_coalesced_when_timestamp_is_known(settings, account, monkeypatch):
    result, _ = service(settings, account, monkeypatch)
    result._save(normalize(xml(notice() * 3)))
    assert len(result.status()["items"]) == 1
    result._save(normalize(xml(notice(value="false"))))
    assert len(result.status()["items"]) == 2
    result.stop()


def test_optional_current_time_in_renew_response_uses_aligned_device_clock():
    end = datetime.now(timezone.utc) + timedelta(seconds=60)
    value = xml(f'<wsnt:TerminationTime>{end.isoformat()}</wsnt:TerminationTime>')
    assert 58 < lease_seconds(value) <= 60



def test_lease_is_bounded_and_uses_device_relative_times_not_host_clock():
    assert lease_seconds(xml(lease())) == 60
    with pytest.raises(ValueError):
        lease_seconds(xml(lease().replace("00:01:00", "23:59:59")))
    with pytest.raises(ValueError):
        lease_seconds(xml(lease().replace("00:01:00", "00:00:00")))


@pytest.mark.parametrize("origin", [
    "http://other.invalid:1024", "https://router.invalid:1024", "http://user:pass@router.invalid:1024",
    "http://router.invalid:1024/admin", "http://router.invalid:1024?url=other", "http://router.invalid:1024#fragment",
    "http://router.invalid:0", "http://router.invalid:65536",
])
def test_subscription_origin_cannot_change_camera_host_scheme_or_add_credentials(account, origin):
    with pytest.raises(ValueError):
        EventClient(account, origin=origin)


def test_explicit_subscription_origin_is_fixed_not_the_discovered_authority(account, monkeypatch):
    client = EventClient(account, origin="http://router.invalid:1024")
    envelopes = []
    def exchange(path, body, headers, deadline, guard=None):
        envelopes.append((path, ET.fromstring(body)))
        return 200, "", f'<s:Envelope xmlns:s="{SOAP}"><s:Body><tev:PullMessagesResponse xmlns:tev="{TEV}"/></s:Body></s:Envelope>'.encode()
    monkeypatch.setattr(client, "_exchange", exchange)
    path = event_path("http://untrusted.invalid:9999/event-1024_1024", subscription=True)
    client.request(path, TEV, "PullMessages")
    assert client._host == "router.invalid" and client._port == 1024
    assert envelopes[0][1].findtext(f"{{{SOAP}}}Header/{{{WSA}}}To") == "http://router.invalid:1024/event-1024_1024"
    assert client._timeout == 4.0



@pytest.mark.parametrize("path", ["/onvif/sub?Idx=abc-123", "/event-1024_1024"])
def test_wire_headers_rewrite_fixed_origin_and_preserve_safe_reference_parameters(account, monkeypatch, path):
    client = EventClient(account)
    envelopes = []
    def exchange(path, body, headers, deadline, guard=None):
        envelopes.append((path, ET.fromstring(body)))
        return 200, "", f'<s:Envelope xmlns:s="{SOAP}"><s:Body><tev:PullMessagesResponse xmlns:tev="{TEV}"/></s:Body></s:Envelope>'.encode()
    monkeypatch.setattr(client, "_exchange", exchange)
    parameter = ET.Element(f"{{{TT}}}SubscriptionID")
    parameter.text = "abc-123"
    path = event_path("http://unreachable-original.invalid" + path, subscription=True)
    client.request(path, TEV, "PullMessages", parameters=[parameter])
    header = envelopes[0][1].find(f"{{{SOAP}}}Header")
    assert header.findtext(f"{{{WSA}}}To") == "http://router.invalid:2020" + path
    assert client._host == "router.invalid" and client._port == 2020
    assert envelopes[0][0] == path
    assert header.findtext(f"{{{WSA}}}Action") == ACTIONS["PullMessages"]
    assert header.find(f"{{{TT}}}SubscriptionID").get(f"{{{WSA}}}IsReferenceParameter") == "true"
    assert client._timeout == 4.0
    client.cancel = threading.Event()
    client.cancel.set()
    with pytest.raises(OnvifUnavailable):
        client.request(path, TEV, "PullMessages")
    assert len(envelopes) == 1


def test_xml_entity_response_is_rejected_by_existing_transport_parser(account, monkeypatch):
    client = EventClient(account)
    monkeypatch.setattr(client, "_exchange", lambda *a, **k: (200, "", b'<!DOCTYPE x [<!ENTITY x "secret">]><x/>'))
    with pytest.raises(OnvifUnavailable):
        client.request("/onvif/events_service", TEV, "GetEventProperties")


def test_history_is_bounded_and_disabled_on_unsafe_database(settings, account, monkeypatch, tmp_path):
    result, _ = service(settings, account, monkeypatch)
    result._save([{**normalize(xml(notice()))[0], "id": uuid.uuid4().hex, "device_at": None} for _ in range(1100)])
    assert len(result.status()["items"]) == 100
    with result.db() as db:
        assert db.execute("SELECT count(*) FROM events").fetchone()[0] == 1000
    result.stop()
    other = tmp_path / "another.sqlite3"
    result.path.unlink()
    result.path.symlink_to(other)
    retry = Events(settings, account, FakeClient())
    retry.start()
    assert retry.state == "unavailable" and not other.exists()
    retry.stop()



@pytest.mark.parametrize("reset_clock", [False, True])
def test_reconnect_accepts_new_motion_after_missing_inactive_and_reset_camera_clock(settings, account, monkeypatch, reset_clock):
    settings.motion_recording_enabled = True
    result, client = service(settings, account, monkeypatch)
    calls = []
    result.on_motion = lambda: calls.append("motion") or "started"
    result._cycle()
    assert calls == ["motion"]
    first_id = result.status()["items"][0]["id"]
    # The camera disconnected while active: its inactive notification was lost.
    # It may also repeat the camera timestamp after reboot. Neither situation
    # may suppress a fresh Changed event in this new subscription.
    if not reset_clock:
        client.payload = notice().replace("00:00:00Z", "00:00:01Z")
    result.wake.clear()
    result._cycle()
    assert calls == ["motion", "motion"]
    assert len(result.status()["items"]) == 2
    assert first_id in {row["id"] for row in result.status()["items"]}
    assert all("subscription_id" not in row for row in result.status()["items"])
    # Repeated packets in this lease are still coalesced.
    result._save(normalize(xml(client.payload)))
    assert len(result.status()["items"]) == 2
    assert calls == ["motion", "motion"]
    result.stop()


def test_reconnect_initialization_never_triggers_a_clip(settings, account, monkeypatch):
    settings.motion_recording_enabled = True
    result, client = service(settings, account, monkeypatch)
    calls = []
    result.on_motion = lambda: calls.append("motion") or "started"
    result._cycle()
    result.wake.clear()
    client.payload = notice(operation="Initialized")
    result._cycle()
    assert calls == ["motion"]
    result.stop()


def test_first_changed_notification_is_armed_before_worker_start(settings, account, monkeypatch):
    settings.onvif_events_enabled = False
    result = Events(settings, account, FakeClient())
    calls = []
    result.on_motion = lambda: calls.append("motion") or "started"
    def start_immediately():
        # Deterministically simulate a worker running before start() returns.
        assert result.motion_enabled
    monkeypatch.setattr(result, "start", start_immediately)
    result.configure(SimpleNamespace(onvif_events_enabled=True, motion_recording_enabled=True))


def test_disabling_events_does_not_hide_initialized_history(settings, account, monkeypatch):
    result, client = service(settings, account, monkeypatch)
    result._cycle()
    previous = result.status()["items"]
    result.configure(SimpleNamespace(onvif_events_enabled=False, motion_recording_enabled=False))
    assert result.status()["items"] == previous
    assert result.status()["subscription"] == "not_configured"
    assert not result.status()["motion_recording"]["listening"]


def test_legacy_history_migrates_without_losing_events(settings, account, monkeypatch):
    import sqlite3
    path = settings.database.with_name("console.events.sqlite3")
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE events(id TEXT PRIMARY KEY,kind TEXT,state TEXT,topic TEXT,received_at REAL,device_at TEXT)")
        db.execute("CREATE UNIQUE INDEX events_dedup ON events(topic,device_at,state) WHERE device_at IS NOT NULL")
        db.execute("INSERT INTO events VALUES ('legacy','motion','active','topic',123,'2026-01-01T00:00:00Z')")
    result, _ = service(settings, account, monkeypatch)
    assert result.status()["items"][0]["id"] == "legacy"
    with result.db() as db:
        assert "subscription_id" in {row[1] for row in db.execute("PRAGMA table_info(events)")}
        assert "events_dedup" not in {row[1] for row in db.execute("PRAGMA index_list(events)")}
    result.stop()


def test_motion_edges_not_history_duplicates_or_initialization(settings, account, monkeypatch):
    settings.motion_recording_enabled = True
    events, client = service(settings, account, monkeypatch)
    calls = []
    events.on_motion = lambda: calls.append('trigger') or 'busy'
    def save(value='true', operation='Changed'):
        batch = normalize(xml(notice(value=value, operation=operation)))
        # Distinct received device timestamps except explicit duplicate below.
        for event in batch:
            event['device_at'] = None
        events._save(batch)
        return batch
    save(operation='Initialized')
    assert calls == []
    save('false')
    assert calls == []
    batch = save()
    assert calls == ['trigger']
    events._save(batch)
    assert calls == ['trigger']
    # A repeated report is passed on, so the recorder knows motion continues.
    save()
    assert calls == ['trigger', 'trigger']
    assert events.status()['motion_recording']['last_result'] == 'busy'
    events.stop()


class RefusesRenew(FakeClient):
    """Camera with 60 s leases that never renews; time advances one second per pull."""
    def __init__(self, stop_after, extend=False):
        super().__init__()
        self.now, self.stop_after, self.extend = 0.0, stop_after, extend
        self.states, self.payloads = [], {}

    def request(self, path, namespace, action, *args, **kwargs):
        if action == "Renew":
            self.calls.append((action, path, None))
            raise OnvifUnavailable("secret fault")
        if action != "PullMessages":
            return super().request(path, namespace, action, *args, **kwargs)
        self.calls.append((action, path, None))
        self.now += 1
        self.states.append(self.service.state)
        if self.now >= self.stop_after:
            self.service.wake.set()
        lease_text = ('<tev:CurrentTime>2026-01-01T00:00:00Z</tev:CurrentTime><tev:TerminationTime>2026-01-01T00:01:00Z</tev:TerminationTime>'
                      if self.extend else '')
        return xml(lease_text + self.payloads.get(self.now, ''))


def run_refusing(settings, account, monkeypatch, client):
    result = Events(settings, account, client)
    client.service = result
    calls = []
    result.on_motion = lambda: calls.append(client.now) or "started"
    run = result._run
    monkeypatch.setattr(result, "_run", lambda: None)
    result.start()
    result.thread.join(1)
    waits = []
    monkeypatch.setattr(result.wake, "wait", lambda seconds=None: waits.append(seconds) or result.wake.is_set())
    monkeypatch.setattr("camera_console.events.time", SimpleNamespace(monotonic=lambda: client.now, time=lambda: client.now))
    run()
    return result, calls, waits


def test_refused_renewal_keeps_listening_and_replaces_the_subscription_without_an_outage(settings, account, monkeypatch):
    settings.motion_recording_enabled = True
    client = RefusesRenew(stop_after=150)
    # Idle in the first lease; motion begins during the replacement and is only
    # reported as the new subscription's initial state.
    client.payloads = {10: notice(value="false"), 56: notice(operation="Initialized")}
    result, calls, waits = run_refusing(settings, account, monkeypatch, client)
    actions = [action for action, _, _ in client.calls]
    assert actions.count("Renew") == 1
    assert actions.count("CreatePullPointSubscription") == 3
    assert actions.count("Unsubscribe") == 3
    assert set(client.states) == {"subscribed"}
    assert set(waits) == {0.1} or set(waits) == {0.1, 1}  # The final stop may back off once.
    assert waits.count(1) <= 1
    assert calls == [56]


def test_pulls_that_extend_the_lease_need_no_replacement(settings, account, monkeypatch):
    client = RefusesRenew(stop_after=200, extend=True)
    run_refusing(settings, account, monkeypatch, client)
    assert [action for action, _, _ in client.calls].count("CreatePullPointSubscription") == 1


@pytest.mark.parametrize("operation", [None, "", "Initialized"])
def test_motion_records_when_the_camera_does_not_label_changes(settings, account, monkeypatch, operation):
    settings.motion_recording_enabled = True
    events, _ = service(settings, account, monkeypatch)
    calls = []
    events.on_motion = lambda: calls.append('trigger') or 'started'
    def save(value):
        text = notice(value=value, operation=operation or '')
        batch = normalize(xml(text if operation is not None else text.replace(' PropertyOperation=""', '')))
        for event in batch:
            event['device_at'] = None
        events._save(batch)
    save('false')
    assert calls == []
    save('true'); save('true')
    assert calls == ['trigger'] * 2
    save('false'); save('true')
    assert calls == ['trigger'] * 3
    events.stop()


def test_first_motion_after_connecting_records_without_an_earlier_inactive_report(settings, account, monkeypatch):
    """Seen on the C200C: an idle camera reports nothing, then labels motion Initialized."""
    settings.motion_recording_enabled = True
    client = RefusesRenew(stop_after=70)
    client.payloads = {20: notice(operation="Initialized")}
    _, calls, _ = run_refusing(settings, account, monkeypatch, client)
    assert calls == [20]


def test_motion_already_active_when_connecting_waits_for_the_next_report(settings, account, monkeypatch):
    settings.motion_recording_enabled = True
    client = RefusesRenew(stop_after=5)
    again = notice(operation="Initialized").replace("00:00:00Z", "00:00:01Z")
    client.payloads = {1: notice(operation="Initialized"), 2: again}
    _, calls, _ = run_refusing(settings, account, monkeypatch, client)
    assert calls == [2]


def test_motion_default_off(settings, account, monkeypatch):
    events, client = service(settings, account, monkeypatch)
    calls = []
    events.on_motion = lambda: calls.append(True)
    events._save(normalize(xml(notice())))
    assert calls == []
    assert not events.status()['motion_recording']['enabled']
    events.stop()


def test_automatic_initialization_retry_recovers_storage_without_new_settings(settings, account, monkeypatch, tmp_path):
    result = Events(settings, account, FakeClient())
    target = tmp_path / "unrelated"
    target.write_text("keep")
    result.path.symlink_to(target)
    monkeypatch.setattr(result, "_run", lambda: result.wake.wait(2))
    result.start()
    assert result.thread is None and result.state == "unavailable"
    assert target.read_text() == "keep"
    result.path.unlink()
    try:
        result.retry_start()
        worker = result.thread
        assert worker is not None and worker.is_alive()
        assert result.initialized
        result.retry_start()
        assert result.thread is worker
        assert result.status()["items"] == []
    finally:
        result.stop()
    result.retry_start()
    assert result.thread is None  # Explicit stop is not undone by monitoring.


def test_initialization_retry_respects_disabled_events(settings, account, monkeypatch):
    result = Events(settings, account, FakeClient())
    result.configure(SimpleNamespace(onvif_events_enabled=False, motion_recording_enabled=False))
    calls = []
    monkeypatch.setattr(result, "start", lambda: calls.append("start"))
    result.retry_start()
    assert calls == []


def test_initialization_retry_never_revives_timed_out_consumer(settings, account, monkeypatch):
    result = Events(settings, account, FakeClient())
    class Stuck:
        def join(self, **kwargs):
            pass
        def is_alive(self):
            return True
    result.thread = Stuck()
    with pytest.raises(RuntimeError):
        result.stop()
    monkeypatch.setattr(result, "start", lambda: pytest.fail("must not restart a cancelled consumer"))
    result.retry_start()
    assert result.wake.is_set()
    assert isinstance(result.thread, Stuck)


def test_successful_subscription_pull_resets_reconnection_backoff(settings, account, monkeypatch):
    result = Events(settings, account, FakeClient())
    waits = []
    class Wake:
        def is_set(self):
            return False
        def wait(self, seconds):
            waits.append(seconds)
            return len(waits) == 4
    result.wake = Wake()
    def cycle():
        if len(waits) == 2:
            result.pull_succeeded = True
        raise OSError("private upstream failure")
    monkeypatch.setattr(result, "_cycle", cycle)
    result._run()
    assert waits == [1, 2, 1, 2]
