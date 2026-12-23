"""Camera clock correction with fake HTTP only."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
import xml.etree.ElementTree as ET

import pytest

from camera_console import live_camera
from camera_console.live_camera import LiveCamera
from camera_console.onvif import TDS, TT, OnvifBusy, OnvifUnavailable
from test_onvif import FakeHTTP, rig  # noqa: F401


class ClockHTTP(FakeHTTP):
    """A camera whose clock is behind and that applies, ignores or rejects a new time."""
    def __init__(self, mode="apply"):
        super().__init__()
        self.mode, self.behind = mode, timedelta(days=96)

    def exchange(self, path, body, headers, deadline, guard=None):
        now = datetime.now(timezone.utc) - self.behind
        self.payloads["GetSystemDateAndTime"] = (
            "<tds:SystemDateAndTime><tt:DaylightSavings>true</tt:DaylightSavings><tt:TimeZone><tt:TZ>CET-1CEST,M3.5.0,M10.5.0/3</tt:TZ></tt:TimeZone><tt:UTCDateTime>"
            f"<tt:Time><tt:Hour>{now.hour}</tt:Hour><tt:Minute>{now.minute}</tt:Minute><tt:Second>{now.second}</tt:Second></tt:Time>"
            f"<tt:Date><tt:Year>{now.year}</tt:Year><tt:Month>{now.month}</tt:Month><tt:Day>{now.day}</tt:Day></tt:Date>"
            "</tt:UTCDateTime></tds:SystemDateAndTime>")
        if b"SetSystemDateAndTime" in body:
            if self.mode == "reject":
                self.calls.append(("SetSystemDateAndTime", path, body, dict(headers), deadline))
                return 500, "", b"private camera fault"
            if self.mode in {"apply", "unreadable"}:
                self.behind = timedelta(0)
            self.sent = True
        elif self.mode == "unreadable" and getattr(self, "sent", False):
            return 500, "", b""
        return super().exchange(path, body, headers, deadline, guard)


def use(rig, monkeypatch, mode):  # noqa: F811
    client, _ = rig
    http = ClockHTTP(mode)
    monkeypatch.setattr(client, "_exchange", http.exchange)
    return client, http


def test_sets_utc_keeps_time_zone_and_verifies(rig, monkeypatch):  # noqa: F811
    client, http = use(rig, monkeypatch, "apply")
    client.probe()
    assert client.clock_error < -95 * 86400
    assert client.set_clock() is True
    assert abs(client.clock_error) <= 5
    assert [call[0] for call in http.calls][-3:] == ["GetSystemDateAndTime", "SetSystemDateAndTime", "GetSystemDateAndTime"]
    sent = next(ET.fromstring(call[2]) for call in http.calls if call[0] == "SetSystemDateAndTime").find(f".//{{{TDS}}}SetSystemDateAndTime")
    assert [child.tag for child in sent] == [f"{{{TDS}}}{name}" for name in ("DateTimeType", "DaylightSavings", "TimeZone", "UTCDateTime")]
    assert sent.findtext(f"{{{TDS}}}TimeZone/{{{TT}}}TZ") == "CET-1CEST,M3.5.0,M10.5.0/3"
    assert sent.findtext(f"{{{TDS}}}DaylightSavings") == "true"
    assert int(sent.findtext(f".//{{{TT}}}Year")) == datetime.now(timezone.utc).year
    assert not http.move_sent.is_set()


def test_accepted_but_ignored_time_is_not_success(rig, monkeypatch):  # noqa: F811
    client, _ = use(rig, monkeypatch, "ignore")
    assert client.set_clock() is False


def test_rejection_is_reported_without_camera_text(rig, monkeypatch, caplog):  # noqa: F811
    client, _ = use(rig, monkeypatch, "reject")
    with pytest.raises(OnvifUnavailable):
        client.set_clock()
    assert "private" not in caplog.text


def test_failed_read_back_does_not_leave_the_old_offset(rig, monkeypatch):  # noqa: F811
    client, _ = use(rig, monkeypatch, "unreadable")
    with pytest.raises(OnvifUnavailable):
        client.set_clock()
    assert client._clock_offset == 0.0  # A Stop right after this must authenticate.


def test_never_waits_for_or_interrupts_a_movement(rig, monkeypatch):  # noqa: F811
    client, http = use(rig, monkeypatch, "apply")
    with client._move_lock, pytest.raises(OnvifBusy):
        client.set_clock()
    assert http.calls == []


def camera(error, **set_clock):
    result = LiveCamera.__new__(LiveCamera)
    result.onvif = SimpleNamespace(clock_error=error, set_clock=Mock(**set_clock))
    result.identity, result.clock, result.clock_retry = object(), None, 0.0
    return result


@pytest.mark.parametrize(("error", "expected"), [(None, None), (0.0, "ok"), (-29, "ok"), (30, "ok")])
def test_leaves_a_correct_or_unknown_clock_alone(error, expected):
    item = camera(error)
    item.fix_clock()
    assert item.clock == expected
    item.onvif.set_clock.assert_not_called()


def test_refusal_is_not_repeated_until_later(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(live_camera.time, "monotonic", lambda: now[0])
    item = camera(-8000000, side_effect=OnvifUnavailable("refused"))
    item.fix_clock(); item.fix_clock()
    assert item.clock == "refused" and item.onvif.set_clock.call_count == 1
    now[0] += 601
    item.fix_clock()
    assert item.onvif.set_clock.call_count == 2


def test_busy_camera_is_retried_at_the_next_check():
    item = camera(-8000000, side_effect=[OnvifBusy("moving"), True])
    item.fix_clock()
    assert item.clock == "wrong"
    item.fix_clock()
    assert item.clock == "ok"
