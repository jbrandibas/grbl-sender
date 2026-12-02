from grbl_sender.core.machine import MachineState
from grbl_sender.core.protocol import parse_line
from grbl_sender.core.session import (
    Connected,
    ConnectFailed,
    Disconnected,
    LineQueued,
    LineSent,
    MachineChanged,
    Notice,
    RealtimeSent,
    Received,
    Refused,
    UnmatchedReply,
)
from grbl_sender.ui.log_format import LogFormatter, LogKind, StatusFilter, format_timestamp


def rx(raw: str, reply_to: str | None = None) -> Received:
    return Received(raw, parse_line(raw), reply_to)


def text(event, formatter=None):
    line = (formatter or LogFormatter()).format(event)
    return None if line is None else line.text


def test_sent_lines_and_realtime():
    assert text(LineSent("G0X10")) == ">> G0X10"
    assert text(RealtimeSent(b"!?")) == ">> ! ? (feed hold, status query)"


def test_ok_shows_the_line_it_answers():
    assert text(rx("ok", "G0X10")) == "<< ok  [G0X10]"
    assert text(rx("ok")) == "<< ok"


def test_error_shows_meaning_and_line():
    line = LogFormatter().format(rx("error:20", "G99"))
    assert line.kind is LogKind.ERROR
    assert line.text.startswith("<< error:20  Unsupported command")
    assert line.text.endswith("[G99]")


def test_alarm_shows_meaning():
    line = LogFormatter().format(rx("ALARM:3"))
    assert line.kind is LogKind.ALARM
    assert "Reset while in motion" in line.text


def test_other_received_lines_are_shown_raw():
    assert text(rx("[MSG:'$H'|'$X' to unlock]")) == "<< [MSG:'$H'|'$X' to unlock]"
    assert text(rx("$110=5000.000")) == "<< $110=5000.000"


def test_status_filter_changes_only_by_default():
    f = LogFormatter()
    assert text(rx("<Idle|MPos:0.000,0.000,0.000|FS:0,0>"), f) is not None
    assert text(rx("<Idle|MPos:1.000,0.000,0.000|FS:0,0>"), f) is None  # same state
    assert text(rx("<Hold:1|MPos:1.000,0.000,0.000|FS:0,0>"), f) is not None
    assert text(rx("<Hold:0|MPos:1.000,0.000,0.000|FS:0,0>"), f) is not None  # substate


def test_status_filter_all_and_off():
    report = rx("<Idle|MPos:0.000,0.000,0.000|FS:0,0>")
    f = LogFormatter(StatusFilter.ALL)
    assert text(report, f) and text(report, f)
    f.status_filter = StatusFilter.OFF
    assert text(report, f) is None


def test_reset_shows_the_next_status_again():
    f = LogFormatter()
    report = rx("<Idle|MPos:0.000,0.000,0.000|FS:0,0>")
    text(report, f)
    text(rx("Grbl 1.1h ['$' for help]"), f)
    assert text(report, f) is not None


def test_refused_notice_and_connection_lines():
    assert text(Refused("G0X1", "machine is in Alarm")) == "!! not sent: G0X1: machine is in Alarm"
    assert text(Notice("hello")) == "-- hello"
    assert text(LineQueued("G1X1", 3)) == "-- G1X1 queued; 3 waiting for room"
    assert text(UnmatchedReply("ok")).startswith("-- ")
    assert text(Connected("1.1h", "Grbl 1.1h")) == "== connected: Grbl 1.1h"
    assert text(ConnectFailed("no welcome")) == "== connect failed: no welcome"
    assert LogFormatter().format(Disconnected("x", expected=False)).kind is LogKind.ERROR
    assert text(Disconnected("disconnected", expected=True)) == "== disconnected: disconnected"


def test_machine_changes_are_not_logged():
    assert text(MachineChanged(MachineState())) is None


def test_timestamp_has_milliseconds():
    stamp = format_timestamp(0.215)
    assert len(stamp) == 12 and stamp.endswith(".215")


def test_connecting_and_stale_status():
    from grbl_sender.core.session import Connecting, StatusStale

    assert text(Connecting()).startswith("== connecting")
    f = LogFormatter()
    report = rx("<Idle|MPos:0.000,0.000,0.000|FS:0,0>")
    text(report, f)
    assert text(StatusStale(True, 2.0), f) is None
    assert text(report, f) is not None  # first report after a gap is always shown
