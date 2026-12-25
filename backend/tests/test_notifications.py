"""Slack alerts with a fake Slack and fake snapshots: nothing leaves the machine."""
from dataclasses import replace
import io
import json
import logging
import threading
import urllib.error

from fastapi.testclient import TestClient
import pytest

from camera_console import notifications
from camera_console.app import create_app
from camera_console.events import Events
from camera_console.notifications import SlackClient, SlackError, SlackNotifier
from test_features import ORIGIN, fake_events, headers, save, settings, wait_for  # noqa: F401

TOKEN = "xoxb-000-FAKE-test-token"
CHANNEL = "C0123456789"
JPEG = b"\xff\xd8image\xff\xd9"


class FakeSlack:
    def __init__(self, image_error=None, text_error=None):
        self.sent = []
        self.image_error, self.text_error = image_error, text_error

    def send_image(self, text, image):
        if self.image_error:
            raise self.image_error
        self.sent.append((text, image))

    def send_text(self, text):
        if self.text_error:
            raise self.text_error
        self.sent.append((text, None))


@pytest.fixture
def configured(settings):  # noqa: F811
    return replace(settings, slack_bot_token=TOKEN, slack_channel_id=CHANNEL)


@pytest.fixture
def make(configured, monkeypatch):
    monkeypatch.setattr(notifications, "RETRY_SECONDS", (0, 0))
    made = []
    def build(client, snapshot=lambda: JPEG, now=lambda: 0.0):
        result = SlackNotifier(configured, client=client, snapshot=snapshot, clock=now)
        made.append(result)
        return result
    yield build
    for item in made:
        item.stop()


def test_repeated_reports_are_one_message_with_a_snapshot(make):
    now = [100.0]
    slack = FakeSlack()
    notifier = make(slack, now=lambda: now[0])
    for step in (0, 5, 9, 9):  # Never quiet for more than ten seconds.
        now[0] += step
        notifier.motion()
    wait_for(lambda: len(slack.sent) == 1)
    now[0] += 11
    notifier.motion()
    wait_for(lambda: len(slack.sent) == 2)
    assert slack.sent[0][0].startswith("Motion detected") and slack.sent[0][1] == JPEG
    assert notifier.status() == {"last_error": None}


def test_text_is_sent_without_a_snapshot(make):
    slack = FakeSlack()
    def broken():
        raise OSError("gateway")
    notifier = make(slack, snapshot=broken)
    notifier.motion()
    wait_for(lambda: slack.sent)
    assert slack.sent[0][1] is None
    wait_for(lambda: notifier.status() == {"last_error": "no_snapshot"})


def test_text_is_sent_when_slack_refuses_the_upload(make):
    slack = FakeSlack(image_error=SlackError("missing_scope"))
    notifier = make(slack)
    notifier.motion()
    wait_for(lambda: slack.sent)
    assert slack.sent[0][1] is None
    wait_for(lambda: notifier.status() == {"last_error": "missing_scope"})


def test_temporary_failure_is_retried_then_reported(make, caplog):
    attempts = []
    class Down(FakeSlack):
        def send_image(self, text, image):
            attempts.append(text)
            raise SlackError("unreachable", retry=True)
    notifier = make(Down())
    with caplog.at_level(logging.WARNING):
        notifier.motion()
        wait_for(lambda: notifier.status()["last_error"] == "unreachable")
        wait_for(lambda: "Slack" in caplog.text)
    assert len(attempts) == 3
    assert TOKEN not in caplog.text


def test_motion_never_waits_for_slack(make):
    release = threading.Event()
    slack = FakeSlack()
    now = [0.0]
    notifier = make(slack, snapshot=lambda: release.wait(5) and JPEG, now=lambda: now[0])
    for _ in range(50):
        now[0] += 60
        notifier.motion()  # Returns although the worker is stuck; excess is dropped.
    release.set()
    wait_for(lambda: slack.sent)


class Reply(io.BytesIO):
    status = 200


def test_client_uploads_and_shares_without_leaking_the_token(monkeypatch):
    client = SlackClient(TOKEN, CHANNEL)
    requests = []
    replies = iter([{"ok": True, "upload_url": "https://files.slack.com/upload/v1/abc", "file_id": "F1"}, None, {"ok": True}])
    def fake_open(request, timeout):
        requests.append(request)
        reply = next(replies)
        return Reply(b"OK" if reply is None else json.dumps(reply).encode())
    monkeypatch.setattr(client.opener, "open", fake_open)
    client.send_image("hello", JPEG)
    assert [r.full_url for r in requests] == [
        "https://slack.com/api/files.getUploadURLExternal", "https://files.slack.com/upload/v1/abc",
        "https://slack.com/api/files.completeUploadExternal"]
    assert requests[0].get_header("Authorization") == f"Bearer {TOKEN}"
    assert requests[1].get_header("Authorization") is None and requests[1].data == JPEG
    body = json.loads(requests[2].data)
    assert body["channel_id"] == CHANNEL and body["initial_comment"] == "hello" and body["files"][0]["id"] == "F1"


@pytest.mark.parametrize("url", ["http://files.slack.com/x", "https://slack.com.evil.invalid/x", "https://evil.invalid/x", None])
def test_client_refuses_to_upload_elsewhere(monkeypatch, url):
    client = SlackClient(TOKEN, CHANNEL)
    calls = []
    def fake_open(request, timeout):
        calls.append(request)
        return Reply(json.dumps({"ok": True, "upload_url": url, "file_id": "F1"}).encode())
    monkeypatch.setattr(client.opener, "open", fake_open)
    with pytest.raises(SlackError):
        client.send_image("hello", JPEG)
    assert len(calls) == 1


@pytest.mark.parametrize("failure, code, retry", [
    ({"ok": False, "error": "not_in_channel"}, "not_in_channel", False),
    ({"ok": False, "error": "no_permission"}, "not_in_channel", False),
    ({"ok": False, "error": "surprise <secret>"}, "rejected", False),
    (urllib.error.HTTPError("https://slack.com", 429, "slow", {}, None), "unreachable", True),
    (urllib.error.HTTPError("https://slack.com", 503, "down", {}, None), "unreachable", True),
    (urllib.error.URLError("no route"), "unreachable", True),
    (TimeoutError(), "unreachable", True),
])
def test_client_classifies_failures(monkeypatch, failure, code, retry):
    client = SlackClient(TOKEN, CHANNEL)
    def fake_open(request, timeout):
        if isinstance(failure, Exception):
            raise failure
        return Reply(json.dumps(failure).encode())
    monkeypatch.setattr(client.opener, "open", fake_open)
    with pytest.raises(SlackError) as caught:
        client.send_text("hello")
    assert (caught.value.code, caught.value.retry) == (code, retry)


@pytest.mark.parametrize("token, channel", [("", CHANNEL), (TOKEN, ""), ("xapp-1-app-level", CHANNEL),
                                           (TOKEN + "\r\nX: y", CHANNEL), (TOKEN, "#general")])
def test_missing_or_wrong_values_leave_slack_off_without_stopping_the_console(settings, token, channel):  # noqa: F811
    notifier = SlackNotifier(replace(settings, slack_bot_token=token, slack_channel_id=channel))
    assert not notifier.configured
    notifier.motion()
    assert notifier.thread is None


def test_token_is_not_in_settings_repr(configured):
    assert TOKEN not in repr(configured)


def test_events_alert_without_motion_recording(configured):
    events = Events(replace(configured, onvif_events_enabled=False))
    alerts, clips = [], []
    events.on_alert, events.on_motion = lambda: alerts.append(1), lambda: clips.append(1)
    events.enabled = events.synchronized = events.alert_enabled = True
    with events.db() as db:
        db.execute("CREATE TABLE events(id TEXT PRIMARY KEY,kind TEXT,state TEXT,topic TEXT,received_at REAL,device_at TEXT,subscription_id TEXT)")
    event = {"kind": "motion", "topic": "t", "received_at": 1.0, "device_at": None, "trigger": False}
    events._save([{**event, "id": "a", "state": "active"}, {**event, "id": "b", "state": "inactive"}])
    assert (alerts, clips) == ([1], [])
    events.synchronized = False
    events.idle_topics.clear()
    events._save([{**event, "id": "c", "state": "active"}])  # Possibly old state.
    assert alerts == [1]


def test_switch_starts_off_persists_and_hides_the_token(configured):
    app = create_app(configured)
    fake_events(app)
    with TestClient(app, base_url=ORIGIN) as client:
        h = headers(client)
        initial = client.get("/api/settings").json()
        assert initial["values"]["slack_notifications_enabled"] is False
        assert initial["availability"]["slack"] is True
        values = {**initial["values"], "slack_notifications_enabled": True}
        assert save(client, values, h).status_code == 422  # Needs motion events.
        reply = save(client, {**values, "onvif_events_enabled": True}, h)
        assert reply.status_code == 200
        assert app.state.events.alert_enabled and not app.state.events.motion_enabled
        for path in ("/api/settings", "/api/events", "/api/system"):
            assert TOKEN not in client.get(path).text and CHANNEL not in client.get(path).text
    app = create_app(configured)
    fake_events(app)
    with TestClient(app, base_url=ORIGIN) as client:
        headers(client)
        assert client.get("/api/settings").json()["values"]["slack_notifications_enabled"] is True


def test_switch_cannot_be_turned_on_without_slack_setup(settings):  # noqa: F811
    app = create_app(settings)
    fake_events(app)
    with TestClient(app, base_url=ORIGIN) as client:
        h = headers(client)
        initial = client.get("/api/settings").json()
        assert initial["availability"]["slack"] is False
        assert save(client, {**initial["values"], "onvif_events_enabled": True, "slack_notifications_enabled": True}, h).status_code == 409


# TEMPORARY: remove with the Slack test button.
def test_test_button_sends_a_labelled_message_and_reports_the_result(configured):
    app = create_app(configured)
    fake_events(app)
    slack = FakeSlack()
    app.state.notifier.client, app.state.notifier.snapshot = slack, lambda: JPEG
    with TestClient(app, base_url=ORIGIN) as client:
        h = headers(client)
        assert client.post("/api/slack-test", headers={"Origin": ORIGIN}).status_code == 403
        assert slack.sent == []
        reply = client.post("/api/slack-test", headers=h)
        assert (reply.status_code, reply.json()) == (200, {"error": None})
        assert slack.sent[0][0].startswith("Test message") and slack.sent[0][1] == JPEG
        slack.image_error = slack.text_error = SlackError("not_in_channel")
        assert client.post("/api/slack-test", headers=h).json() == {"error": "not_in_channel"}
        with app.state.notifier.test_lock:
            assert client.post("/api/slack-test", headers=h).status_code == 409


def test_test_button_needs_slack_setup(settings):  # noqa: F811
    app = create_app(settings)
    fake_events(app)
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.post("/api/slack-test", headers=headers(client)).status_code == 409
