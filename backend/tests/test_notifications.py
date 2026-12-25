"""Slack alerts with a fake Slack and fake snapshots: nothing leaves the machine."""
from dataclasses import replace
import io
import json
import logging
import os
import sqlite3
import subprocess
import threading
import time
from types import SimpleNamespace
import urllib.error

from fastapi.testclient import TestClient
import pytest

from camera_console import notifications
from camera_console.app import create_app
from camera_console.events import Events
from camera_console.notifications import SlackClient, SlackError, SlackNotifier, silent_copy
from test_features import ORIGIN, fake_events, headers, save, settings, wait_for  # noqa: F401

TOKEN = "xoxb-000-FAKE-test-token"
CHANNEL = "C0123456789"
JPEG = b"\xff\xd8image\xff\xd9"


def choose(notifications=True, pictures=False, videos=False):
    return SimpleNamespace(slack_notifications_enabled=notifications, slack_pictures_enabled=pictures, slack_videos_enabled=videos)


class FakeSlack:
    """Records (kind, message ID, content) in order."""
    def __init__(self, image_error=None, text_error=None, video_error=None):
        self.sent = []
        self.image_error, self.text_error, self.video_error = image_error, text_error, video_error

    def kinds(self):
        return [item[0] for item in self.sent]

    def send_text(self, text, thread=None):
        if self.text_error:
            raise self.text_error
        self.sent.append(("reply", thread, text) if thread else ("text", f"ts{len(self.sent)}", text))
        return self.sent[-1][1]

    def add_image(self, message, text, image):
        if self.image_error:
            raise self.image_error
        self.sent.append(("image", message, image))

    def add_video(self, message, video):
        if self.video_error:
            raise self.video_error
        self.sent.append(("video", message, video.read()))


@pytest.fixture
def configured(settings):  # noqa: F811
    return replace(settings, slack_bot_token=TOKEN, slack_channel_id=CHANNEL)


@pytest.fixture
def make(configured, monkeypatch):
    monkeypatch.setattr(notifications, "RETRY_SECONDS", (0, 0))
    made = []
    def open_clip(id):
        read, write = os.pipe()
        os.write(write, id.encode())
        os.close(write)
        return read
    def build(client, snapshot=lambda: JPEG, now=lambda: 0.0, choice=choose(pictures=True, videos=True), open_clip=open_clip):
        result = SlackNotifier(configured, client=client, snapshot=snapshot, clock=now, open_clip=open_clip,
                               prepare=lambda clip: io.BytesIO(b"silent " + os.read(clip, 100)))
        result.configure(choice)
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
    wait_for(lambda: len(slack.sent) == 2)
    now[0] += 11
    notifier.motion()
    wait_for(lambda: len(slack.sent) == 4)
    assert slack.kinds() == ["text", "image", "text", "image"]
    assert slack.sent[0][2].startswith("Motion detected")
    assert slack.sent[1] == ("image", slack.sent[0][1], JPEG)
    assert notifier.status() == {"last_error": None}


@pytest.mark.parametrize("choice, kinds", [
    (choose(False), []), (choose(), ["text"]), (choose(pictures=True), ["text", "image"]),
    (choose(videos=True), ["text", "video"]), (choose(pictures=True, videos=True), ["text", "image", "video"]),
])
def test_only_the_chosen_kinds_leave_the_server(make, choice, kinds):
    slack, snapshots, clips = FakeSlack(), [], []
    def open_clip(id):
        clips.append(id)
        return os.open(os.devnull, os.O_RDONLY)
    notifier = make(slack, snapshot=lambda: snapshots.append(1) or JPEG, choice=choice, open_clip=open_clip)
    notifier.motion()
    wait_for(lambda: len(slack.sent) >= len([k for k in kinds if k != "video"]))
    notifier.clip("a", time.monotonic())
    wait_for(lambda: len(slack.sent) == len(kinds))
    time.sleep(0.05)
    assert slack.kinds() == kinds
    assert (bool(snapshots), bool(clips)) == ("image" in kinds, "video" in kinds)


def test_nothing_is_sent_until_it_is_chosen(configured):
    notifier = SlackNotifier(configured, client=FakeSlack())
    notifier.motion()
    notifier.clip("a", time.monotonic())
    assert (notifier.thread, notifier.video_thread) == (None, None)


def test_opting_out_applies_to_a_picture_already_being_prepared(make):
    slack, entered, release = FakeSlack(), threading.Event(), threading.Event()
    def snapshot():
        entered.set()
        release.wait(5)
        return JPEG
    notifier = make(slack, snapshot=snapshot)
    notifier.motion()
    assert entered.wait(2)
    notifier.configure(choose())
    release.set()
    notifier.stop()
    assert slack.kinds() == ["text"]


def test_opting_out_applies_to_a_video_already_being_prepared(make):
    slack, entered, release = FakeSlack(), threading.Event(), threading.Event()
    def open_clip(id):
        entered.set()
        release.wait(5)
        return os.open(os.devnull, os.O_RDONLY)
    notifier = make(slack, choice=choose(videos=True), open_clip=open_clip)
    notifier.motion()
    notifier.clip("a", time.monotonic())
    assert entered.wait(2)
    notifier.configure(choose())
    release.set()
    notifier.stop()
    assert slack.kinds() == ["text"]


def test_video_goes_to_the_message_of_its_own_motion(make):
    now = [100.0]
    slack = FakeSlack()
    notifier = make(slack, now=lambda: now[0], choice=choose(videos=True))
    notifier.clip("early", 99.0)  # Started before any message.
    notifier.motion()
    first = now[0]
    wait_for(lambda: len(slack.sent) == 1)
    now[0] += 11
    notifier.motion()  # The first clip is still being finished.
    wait_for(lambda: len(slack.sent) == 2)
    notifier.clip("one", first + 0.1)
    notifier.clip("two", first + 11.2)
    notifier.clip("three", first + 300)  # The same long motion continues in another clip.
    wait_for(lambda: len(slack.sent) == 5)
    one, two = slack.sent[0][1], slack.sent[1][1]
    assert slack.sent[2:] == [("video", one, b"silent one"), ("video", two, b"silent two"), ("video", two, b"silent three")]


def test_turning_slack_off_forgets_earlier_messages(make):
    slack = FakeSlack()
    notifier = make(slack)
    notifier.motion()
    wait_for(lambda: len(slack.sent) == 2)
    notifier.configure(choose(False))
    notifier.configure(choose(videos=True))
    notifier.clip("a", time.monotonic())
    assert notifier.video_thread is None


def test_no_video_without_its_message(make):
    slack = FakeSlack(text_error=SlackError("not_in_channel"))
    notifier = make(slack)
    notifier.motion()
    notifier.clip("a", time.monotonic())
    wait_for(lambda: notifier.status() == {"last_error": "not_in_channel"})
    wait_for(notifier.clips.empty)
    notifier.stop()
    assert slack.sent == []


def test_large_video_is_replaced_by_a_note(make, monkeypatch, tmp_path):
    monkeypatch.setattr(notifications, "MAX_VIDEO_BYTES", 3)
    (tmp_path / "clip").write_bytes(b"1234")
    slack = FakeSlack()
    notifier = make(slack, choice=choose(videos=True), open_clip=lambda id: os.open(tmp_path / "clip", os.O_RDONLY))
    notifier.motion()
    notifier.clip("a", time.monotonic())
    wait_for(lambda: len(slack.sent) == 2)
    assert slack.sent[1][:2] == ("reply", slack.sent[0][1]) and "too large" in slack.sent[1][2]


@pytest.mark.parametrize("missing", [True, False])
def test_video_problem_is_reported(make, missing):
    def open_clip(id):
        if missing:
            raise OSError("deleted")
        return os.open(os.devnull, os.O_RDONLY)
    notifier = make(FakeSlack(video_error=SlackError("missing_scope")), choice=choose(videos=True), open_clip=open_clip)
    notifier.motion()
    notifier.clip("a", time.monotonic())
    wait_for(lambda: notifier.status() == {"last_error": "no_video" if missing else "missing_scope"})
    notifier.configure(choose())
    assert notifier.status() == {"last_error": None}


def test_text_is_sent_without_a_snapshot(make):
    slack = FakeSlack()
    def broken():
        raise OSError("gateway")
    notifier = make(slack, snapshot=broken)
    notifier.motion()
    wait_for(lambda: notifier.status() == {"last_error": "no_snapshot"})
    assert slack.kinds() == ["text"]


def test_text_is_sent_when_slack_refuses_the_upload(make):
    slack = FakeSlack(image_error=SlackError("missing_scope"))
    notifier = make(slack)
    notifier.motion()
    wait_for(lambda: notifier.status() == {"last_error": "missing_scope"})
    assert slack.kinds() == ["text"]


def test_temporary_failure_is_retried_then_reported(make, caplog):
    attempts = []
    class Down(FakeSlack):
        def send_text(self, text, thread=None):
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


def scripted(monkeypatch, *replies):
    """A client whose requests are answered in order; None is a finished upload."""
    client, requests, waiting = SlackClient(TOKEN, CHANNEL), [], iter(replies)
    def fake_open(request, timeout):
        requests.append(request)
        reply = next(waiting)
        return Reply(b"OK" if reply is None else json.dumps(reply).encode())
    monkeypatch.setattr(client.opener, "open", fake_open)
    return client, requests


def methods(requests):
    return [r.full_url.rsplit("/", 1)[-1] for r in requests]


OK = {"ok": True}
TICKET = {"ok": True, "upload_url": "https://files.slack.com/upload/v1/abc", "file_id": "F1"}


def test_client_returns_the_message_id_and_can_reply(monkeypatch):
    client, requests = scripted(monkeypatch, {"ok": True, "ts": "1.2"}, {"ok": True, "ts": "1.3"}, OK)
    assert client.send_text("hello") == "1.2"
    client.send_text("more", "1.2")
    assert json.loads(requests[0].data) == {"channel": CHANNEL, "text": "hello"}
    assert json.loads(requests[1].data)["thread_ts"] == "1.2"
    with pytest.raises(SlackError):
        client.send_text("no ID in the reply")


def test_client_adds_the_picture_to_the_message_without_leaking_the_token(monkeypatch):
    client, requests = scripted(monkeypatch, TICKET, None, OK, OK)
    client.add_image("1.2", "hello", JPEG)
    assert methods(requests) == ["files.getUploadURLExternal", "abc", "files.completeUploadExternal", "chat.update"]
    assert requests[0].get_header("Authorization") == f"Bearer {TOKEN}"
    assert requests[1].get_header("Authorization") is None and requests[1].data == JPEG
    assert "channel_id" not in json.loads(requests[2].data)
    assert json.loads(requests[3].data) == {"channel": CHANNEL, "ts": "1.2", "text": "hello", "file_ids": ["F1"]}


def test_client_puts_the_picture_in_the_thread_when_the_message_cannot_hold_it(monkeypatch):
    client, requests = scripted(monkeypatch, TICKET, None, OK, {"ok": False, "error": "unable_to_share_files"}, OK,
                                {**TICKET, "file_id": "F2"}, None, OK)
    client.add_image("1.2", "hello", JPEG)
    assert methods(requests)[4] == "files.delete" and json.loads(requests[4].data) == {"file": "F1"}
    body = json.loads(requests[-1].data)
    assert (body["channel_id"], body["thread_ts"], body["files"][0]["id"]) == (CHANNEL, "1.2", "F2")


def test_client_uploads_the_whole_video_to_the_thread(monkeypatch, tmp_path):
    client, requests = scripted(monkeypatch, TICKET, None, OK)
    (tmp_path / "video").write_bytes(b"video")
    with open(tmp_path / "video", "rb") as video:
        video.read()  # As after an attempt that failed.
        client.add_video("1.2", video)
        assert requests[1].data.read() == b"video"
    assert requests[1].get_header("Content-length") == "5" and requests[1].get_header("Authorization") is None
    body = json.loads(requests[2].data)
    assert (body["channel_id"], body["thread_ts"]) == (CHANNEL, "1.2")


@pytest.mark.parametrize("url", ["http://files.slack.com/x", "https://slack.com.evil.invalid/x", "https://evil.invalid/x", None])
def test_client_refuses_to_upload_elsewhere(monkeypatch, url):
    client, requests = scripted(monkeypatch, {**TICKET, "upload_url": url})
    with pytest.raises(SlackError):
        client.add_image("1.2", "hello", JPEG)
    assert len(requests) == 1


@pytest.mark.skipif(not os.getenv("FFMPEG_BIN"), reason="Optional FFmpeg test")
def test_real_ffmpeg_makes_a_silent_copy_and_keeps_the_clip(configured, tmp_path):
    binary, clip = os.environ["FFMPEG_BIN"], tmp_path / "clip.mp4"
    subprocess.run([binary, "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=15", "-f", "lavfi",
                    "-i", "sine=frequency=440", "-t", "2", "-c:v", "libx264", "-c:a", "aac", "-movflags",
                    "+empty_moov+frag_keyframe+default_base_moof", str(clip)], check=True, timeout=20)
    original = clip.read_bytes()
    assert b"soun" in original
    fd = os.open(clip, os.O_RDONLY)
    try:
        with silent_copy(replace(configured, ffmpeg_binary=binary), fd) as video:
            copy = video.read()
    finally:
        os.close(fd)
    assert b"soun" not in copy and b"vide" in copy
    assert copy.index(b"moov") < copy.index(b"mdat")  # Plays before it is fully downloaded.
    assert clip.read_bytes() == original
    (tmp_path / "copy.mp4").write_bytes(copy)
    subprocess.run([binary, "-v", "error", "-xerror", "-i", str(tmp_path / "copy.mp4"), "-f", "null", "-"], check=True, timeout=20)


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


def test_pictures_and_videos_are_separate_choices_that_start_off(configured):
    app = create_app(configured)
    fake_events(app)
    notifier = app.state.notifier
    with TestClient(app, base_url=ORIGIN) as client:
        h = headers(client)
        values = client.get("/api/settings").json()["values"]
        assert (values["slack_pictures_enabled"], values["slack_videos_enabled"]) == (False, False)
        assert save(client, {**values, "slack_pictures_enabled": True}, h).status_code == 422  # Needs messages.
        values.update(onvif_events_enabled=True, slack_notifications_enabled=True)
        assert save(client, values, h).status_code == 200
        assert (notifier.enabled, notifier.pictures, notifier.videos) == (True, False, False)
        assert save(client, {**values, "slack_videos_enabled": True}, h).status_code == 422  # Needs motion clips.
        values.update(motion_recording_enabled=True, slack_videos_enabled=True)
        assert save(client, values, h).status_code == 200
        assert (notifier.enabled, notifier.pictures, notifier.videos) == (True, False, True)


def test_preferences_saved_before_the_choice_existed_send_text_only(configured):
    app = create_app(configured)
    fake_events(app)
    with TestClient(app, base_url=ORIGIN) as client:
        headers(client)
        values = client.get("/api/settings").json()["values"]
        old = {k: v for k, v in values.items() if k not in ("slack_pictures_enabled", "slack_videos_enabled")}
    with sqlite3.connect(configured.database) as db:
        db.execute("UPDATE feature_settings SET value=?", (json.dumps({**old, "onvif_events_enabled": True, "slack_notifications_enabled": True}),))
    app = create_app(configured)
    fake_events(app)
    with TestClient(app, base_url=ORIGIN):
        notifier = app.state.notifier
        assert (notifier.enabled, notifier.pictures, notifier.videos) == (True, False, False)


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
        assert slack.kinds() == ["text"] and slack.sent[0][2].startswith("Test message")  # Pictures are off.
        app.state.notifier.pictures = True
        client.post("/api/slack-test", headers=h)
        assert slack.kinds() == ["text", "text", "image"]
        slack.image_error = slack.text_error = SlackError("not_in_channel")
        assert client.post("/api/slack-test", headers=h).json() == {"error": "not_in_channel"}
        with app.state.notifier.test_lock:
            assert client.post("/api/slack-test", headers=h).status_code == 409


def test_test_button_needs_slack_setup(settings):  # noqa: F811
    app = create_app(settings)
    fake_events(app)
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.post("/api/slack-test", headers=headers(client)).status_code == 409
