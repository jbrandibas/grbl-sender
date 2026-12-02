"""Session tests against the deterministic FakeGrbl and a fake clock.

FakeGrbl raises BufferOverflowError if the session ever overfills GRBL's RX buffer, so
every test here also checks the console's byte counting.
"""

import pytest

from grbl_sender.core.protocol import FEED_HOLD, SOFT_RESET, STATUS_QUERY, Error, Ok, Status
from grbl_sender.core.session import (
    BUILD_INFO_QUERY,
    Connected,
    ConnectFailed,
    Connecting,
    ConsoleInputError,
    Disconnected,
    LineQueued,
    LineSent,
    MachineChanged,
    Notice,
    RealtimeSent,
    Received,
    Refused,
    Session,
    SessionState,
    StatusStale,
    UnmatchedReply,
    describe_realtime,
    is_unlock_command,
    parse_realtime_burst,
    prepare_console_line,
    settings_reset_scope,
)
from grbl_sender.sim.fake_grbl import FakeGrbl


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def of(events, kind):
    return [e for e in events if isinstance(e, kind)]


def make(fake: FakeGrbl | None = None, **kwargs):
    fake = fake or FakeGrbl()
    clock = Clock()
    return Session(fake, clock=clock, **kwargs), fake, clock


def run(session: Session, fake: FakeGrbl) -> list:
    """Let the fake process everything, then let the session read the replies."""
    events = []
    for _ in range(10):
        fake.process_all()
        new = session.step()
        events += new
        if not new and not fake.pending_output:
            break
    return events


def connected(fake: FakeGrbl | None = None, **kwargs):
    """A session that has seen the welcome line, $I, and one status report."""
    session, fake, clock = make(fake, **kwargs)
    session.connect()
    run(session, fake)
    assert session.machine.state is not None
    return session, fake, clock


# --- Connecting -----------------------------------------------------------------------


def test_welcome_connects_and_asks_for_build_info():
    session, fake, _ = make()
    assert session.connect() == [Connecting()]
    assert session.state is SessionState.CONNECTING
    events = session.step()
    assert of(events, Connected) == [Connected("1.1h", fake.welcome)]
    assert session.state is SessionState.CONNECTED
    assert LineSent(BUILD_INFO_QUERY) in events
    events = run(session, fake)
    reply = [e for e in of(events, Received) if e.reply_to == BUILD_INFO_QUERY]
    assert reply and isinstance(reply[0].response, Ok)


def test_no_polling_before_the_welcome_line():
    session, fake, clock = make(FakeGrbl(welcome="garbage from a bootloader"))
    session.connect()
    for _ in range(5):
        clock.advance(0.3)
        session.step()
    assert fake.realtime_received == []


def test_no_welcome_within_timeout_fails_and_closes():
    session, fake, clock = make(FakeGrbl(welcome="garbage"))
    session.connect()
    session.step()
    clock.advance(4.9)
    assert of(session.step(), ConnectFailed) == []
    clock.advance(0.1)
    failed = of(session.step(), ConnectFailed)
    assert failed and "welcome" in failed[0].reason
    assert session.state is SessionState.DISCONNECTED
    assert not fake.is_open


def test_open_failure_is_reported():
    fake = FakeGrbl()
    fake.unplug()
    session, _, _ = make(fake)
    events = session.connect()
    assert of(events, ConnectFailed)
    assert session.state is SessionState.DISCONNECTED


def test_disconnect_closes_the_port():
    session, fake, _ = connected()
    assert session.disconnect() == [Disconnected("disconnected", expected=True)]
    assert not fake.is_open
    assert session.disconnect() == []
    assert session.step() == []


def test_lines_refused_while_connecting():
    session, _, _ = make(FakeGrbl(welcome="garbage"))
    session.connect()
    refused = of(session.send_line("G0X1"), Refused)
    assert refused and "connecting" in refused[0].reason


# --- Polling and status ---------------------------------------------------------------


def test_polls_at_the_interval():
    session, fake, clock = connected()
    polls = fake.realtime_received.count(STATUS_QUERY)
    session.step()
    assert fake.realtime_received.count(STATUS_QUERY) == polls  # not due yet
    clock.advance(0.2)
    session.step()
    assert fake.realtime_received.count(STATUS_QUERY) == polls + 1


def test_fast_poll_interval():
    session, fake, clock = connected()
    session.set_poll_interval(0.1)
    polls = fake.realtime_received.count(STATUS_QUERY)
    clock.advance(0.1)
    session.step()
    assert fake.realtime_received.count(STATUS_QUERY) == polls + 1
    with pytest.raises(ValueError):
        session.set_poll_interval(0.05)


def test_status_report_updates_the_machine():
    session, fake, clock = connected()
    fake.state = "Hold"
    fake.substate = 0
    clock.advance(0.2)
    events = run(session, fake)
    changed = of(events, MachineChanged)
    assert changed[-1].machine.state == "Hold"
    assert changed[-1].machine.substate == 0
    assert any(isinstance(e.response, Status) for e in of(events, Received))


def test_status_polls_are_not_logged_as_sent():
    session, _, clock = connected()
    clock.advance(0.2)
    assert of(session.step(), RealtimeSent) == []


# --- Console lines --------------------------------------------------------------------


def test_lines_refused_until_state_is_known():
    session, fake, _ = make()
    session.connect()
    session.step()  # welcome only; no status report yet
    refused = of(session.send_line("$$"), Refused)
    assert refused and "unknown" in refused[0].reason


def test_gcode_line_is_sent_and_reply_matched():
    session, fake, _ = connected()
    assert session.send_line("g0 x10 (move)") == [LineSent("G0X10")]
    events = run(session, fake)
    assert [e.reply_to for e in of(events, Received) if isinstance(e.response, Ok)] == ["G0X10"]
    assert session.bytes_in_flight == 0


def test_error_reply_is_matched_with_its_meaning():
    fake = FakeGrbl()
    fake.scripted_errors["G99"] = 20
    session, fake, _ = connected(fake)
    session.send_line("G99")
    reply = [e for e in of(run(session, fake), Received) if e.reply_to == "G99"][0]
    assert isinstance(reply.response, Error)
    assert reply.response.code == 20
    assert "Unsupported" in reply.response.message


def test_blank_and_comment_only_lines_send_nothing():
    session, _, _ = connected()
    assert session.send_line("   ") == []
    assert session.send_line("(just a comment)") == []


def test_lone_realtime_characters_are_sent_as_realtime():
    session, fake, _ = connected()
    for char in "?!~":
        events = session.send_line(f" {char} ")
        assert events == [RealtimeSent(char.encode())]
    assert session.bytes_in_flight == 0
    assert fake.rx_bytes_used == 0


def test_realtime_character_inside_a_line_is_refused():
    session, fake, _ = connected()
    refused = of(session.send_line("G0X1!"), Refused)
    assert refused and "real-time" in refused[0].reason
    assert fake.realtime_received.count(FEED_HOLD) == 0


def test_lone_percent_is_sent_as_is():
    session, fake, _ = connected()
    assert session.send_line("%") == [LineSent("%")]
    fake.process_all()
    assert fake.received_lines[-1] == "%"


def test_80_character_line_is_allowed_for_the_overflow_check():
    session, fake, _ = connected()
    line = "G4P" + "0" * 77
    assert session.send_line(line) == [LineSent(line)]
    reply = [e for e in of(run(session, fake), Received) if e.reply_to == line][0]
    assert reply.raw == "error:11"


def test_line_longer_than_the_rx_buffer_is_refused():
    session, _, _ = connected()
    assert of(session.send_line("G4P" + "0" * 123), LineSent)  # 126 + newline = 127
    refused = of(session.send_line("G4P" + "0" * 124), Refused)
    assert refused and "buffer" in refused[0].reason


def test_lines_wait_for_buffer_room_and_go_in_order():
    session, fake, _ = connected()
    fake.planner_full = True  # GRBL stops taking lines out of its RX buffer
    lines = [f"G1X{i}F100" for i in range(30)]
    fits, used = 0, 0
    while used + len(lines[fits]) + 1 <= 127:  # what character counting should allow
        used += len(lines[fits]) + 1
        fits += 1
    events = []
    for line in lines:
        events += session.send_line(line)
    assert len(of(events, LineSent)) == fits == 13
    assert of(events, LineQueued)[-1].waiting == 30 - fits
    assert session.queued_lines == 30 - fits
    assert session.bytes_in_flight == used
    assert fake.max_rx_bytes_used <= 127

    fake.planner_full = False
    events = run(session, fake)
    acked = [e.reply_to for e in of(events, Received) if isinstance(e.response, Ok)]
    assert acked == lines
    assert fake.received_lines[-30:] == lines
    assert session.queued_lines == 0 and session.bytes_in_flight == 0
    assert fake.max_rx_bytes_used <= 127


def test_unexpected_reply_is_reported_not_fatal():
    session, fake, _ = connected()
    fake.inject("ok")
    events = session.step()
    assert of(events, UnmatchedReply) == [UnmatchedReply("ok")]
    assert session.state is SessionState.CONNECTED


def test_many_lines_are_read_across_steps():
    session, fake, _ = connected()
    for _ in range(60):
        fake.inject("[MSG:noise]")
    assert len(of(session.step(), Received)) == 50
    assert len(of(session.step(), Received)) == 10


# --- Safety gating --------------------------------------------------------------------


def alarm_session():
    return connected(FakeGrbl(start_in_alarm=True))


def test_alarm_refuses_gcode_and_jog():
    session, _, _ = alarm_session()
    assert session.machine.state == "Alarm"
    assert "Alarm" in of(session.send_line("G0X10"), Refused)[0].reason
    assert of(session.send_line("$J=G91X1F100"), Refused)


@pytest.mark.parametrize("line", ["$X", "$H", "$$", "$N1=", "$I"])
def test_alarm_allows_unlock_home_and_settings(line):
    session, _, _ = alarm_session()
    assert of(session.send_line(line), LineSent)


def test_unlock_then_gcode_is_allowed():
    session, fake, clock = alarm_session()
    session.send_line("$X")
    run(session, fake)
    clock.advance(0.2)
    run(session, fake)
    assert session.machine.state == "Idle"
    assert of(session.send_line("G0X10"), LineSent)


def test_limit_alarm_refuses_everything_but_reset():
    session, fake, _ = connected()
    fake.trigger_alarm(1)
    run(session, fake)
    assert session.machine.needs_reset
    for line in ("$X", "$H", "$$", "G0X1"):
        assert "soft reset" in of(session.send_line(line), Refused)[0].reason
    assert of(session.send_realtime(SOFT_RESET), RealtimeSent)


def test_jog_state_allows_jog_but_not_gcode():
    session, fake, clock = connected()
    session.send_line("$J=G91X100F100")
    run(session, fake)
    clock.advance(0.2)
    run(session, fake)
    assert session.machine.state == "Jog"
    assert of(session.send_line("G0X1"), Refused)
    assert of(session.send_line("$J=G91X1F100"), LineSent)


@pytest.mark.parametrize("state", ["Door", "Home", "Sleep"])
def test_gcode_refused_in_other_states(state):
    session, fake, clock = connected()
    fake.state = state
    clock.advance(0.2)
    run(session, fake)
    assert of(session.send_line("G0X1"), Refused)


def test_gcode_allowed_while_held():
    """HARDWARE-CHECKS #24c sends lines one at a time while held after an M0."""
    session, fake, clock = connected()
    session.send_line("M0")
    run(session, fake)
    clock.advance(0.2)
    run(session, fake)
    assert session.machine.state == "Hold"
    assert of(session.send_line("G4P0"), LineSent)


# --- Resets and alarms ----------------------------------------------------------------


def test_alarm_flushes_lines_in_flight():
    session, fake, _ = connected()
    fake.planner_full = True
    for i in range(15):
        session.send_line(f"G1X{i}F100")
    fake.trigger_alarm(6)  # non-critical: GRBL resets at once and flushes its buffer
    fake.planner_full = False
    events = run(session, fake)
    assert any("dropped by the alarm" in n.message for n in of(events, Notice))
    assert of(events, UnmatchedReply) == []
    assert session.queued_lines == 0
    assert LineSent(BUILD_INFO_QUERY) in events  # asked again after the reset


def test_our_soft_reset_flushes_and_blocks_lines_until_welcome():
    session, fake, clock = connected()
    fake.planner_full = True
    session.send_line("G1X1F100")
    events = session.send_realtime(SOFT_RESET)
    assert RealtimeSent(SOFT_RESET) in events
    assert of(events, Notice)  # the in-flight line was dropped
    assert session.bytes_in_flight == 0
    assert "resetting" in of(session.send_line("$$"), Refused)[0].reason
    fake.planner_full = False
    events = run(session, fake)
    assert not any("unexpectedly" in n.message for n in of(events, Notice))
    clock.advance(0.2)
    run(session, fake)
    assert of(session.send_line("$$"), LineSent)


def test_soft_reset_without_welcome_unblocks_after_timeout():
    session, fake, clock = connected()
    session.send_realtime(SOFT_RESET)
    fake.read_all()  # the welcome line is lost
    clock.advance(5.0)
    notices = of(session.step(), Notice)
    assert notices and "unblocked" in notices[0].message
    assert of(session.send_line("$$"), LineSent)


def test_reset_button_is_reported():
    session, fake, _ = connected()
    fake.press_reset()
    events = run(session, fake)
    assert any("unexpectedly" in n.message for n in of(events, Notice))
    assert session.state is SessionState.CONNECTED


# --- Real-time ------------------------------------------------------------------------


def test_burst_goes_out_in_one_write():
    """`!?` in one write: GRBL reports the state from before the hold (HW-CHECKS #22)."""
    session, fake, clock = connected()
    session.send_line("G1X100F100")
    fake.process_all()
    session.step()
    assert session.send_realtime(b"!?") == [RealtimeSent(b"!?")]
    reports = [line for line in fake.pending_output if line.startswith("<")]
    assert reports[-1].startswith("<Run")
    assert fake.state == "Hold"


def test_realtime_is_never_counted():
    session, fake, _ = connected()
    session.send_realtime(b"!~?\x85")
    assert session.bytes_in_flight == 0
    assert fake.rx_bytes_used == 0


def test_realtime_refused_when_disconnected_or_not_realtime():
    session, _, _ = make()
    assert of(session.send_realtime(FEED_HOLD), Refused)
    session, _, _ = connected()
    assert of(session.send_realtime(b"G"), Refused)
    assert of(session.send_realtime(b""), Refused)


# --- Lost link ------------------------------------------------------------------------


def test_unplug_during_read_disconnects_cleanly():
    session, fake, clock = connected()
    fake.unplug()
    clock.advance(0.2)
    events = session.step()
    lost = of(events, Disconnected)
    assert lost and not lost[0].expected
    assert session.state is SessionState.DISCONNECTED
    assert session.step() == []
    assert "not connected" in of(session.send_line("$$"), Refused)[0].reason


def test_unplug_during_line_write_disconnects_cleanly():
    session, fake, _ = connected()
    fake.unplug()
    events = session.send_line("G0X1")
    assert of(events, Disconnected)
    assert session.state is SessionState.DISCONNECTED


def test_unplug_during_realtime_write_disconnects_cleanly():
    session, fake, _ = connected()
    fake.unplug()
    assert of(session.send_realtime(SOFT_RESET), Disconnected)
    assert session.state is SessionState.DISCONNECTED


def test_unplug_while_connecting_is_a_failed_connect():
    session, fake, _ = make(FakeGrbl(welcome="garbage"))
    session.connect()
    fake.unplug()
    assert of(session.step(), ConnectFailed)


# --- Pure helpers ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("!?", b"!?"),
        ("! ?", b"!?"),
        ("0x85 ?", b"\x85?"),
        ("0x18", b"\x18"),
        ("~", b"~"),
    ],
)
def test_parse_realtime_burst(text, expected):
    assert parse_realtime_burst(text) == expected


@pytest.mark.parametrize(
    "text", ["", "   ", "G", "!G", "0x41", "0xZZ", "0x1FF", "0x84", "0xA0", "0x91", "é", "!é"]
)
def test_parse_realtime_burst_rejects(text):
    with pytest.raises(ConsoleInputError):
        parse_realtime_burst(text)


def test_describe_realtime():
    assert describe_realtime(b"!?") == "! ? (feed hold, status query)"
    assert describe_realtime(b"\x18") == "0x18 (soft reset)"
    assert describe_realtime(b"\x91") == "0x91 (unknown)"


def test_is_unlock_command():
    assert is_unlock_command(" $x ")
    assert not is_unlock_command("$H")
    assert not is_unlock_command("$X!")


def test_prepare_console_line():
    assert prepare_console_line(" g0 x1 ; comment") == "G0X1"
    assert prepare_console_line("%") == "%"
    with pytest.raises(ConsoleInputError):
        prepare_console_line("G0X1\x18")


# --- Review fixes ---------------------------------------------------------------------


@pytest.mark.parametrize("text", ["~é", "!→", "? x"])
def test_realtime_character_with_junk_is_not_sent_as_realtime(text):
    session, fake, _ = connected()
    before = list(fake.realtime_received)
    assert of(session.send_line(text), Refused)
    assert fake.realtime_received == before


@pytest.mark.parametrize("data", [b"\x84", b"\xa0", b"\x91", b"!\x9a"])
def test_only_the_five_realtime_commands_are_sent(data):
    session, fake, _ = connected()
    before = list(fake.realtime_received)
    assert of(session.send_realtime(data), Refused)
    assert fake.realtime_received == before


def test_queued_line_is_checked_again_before_it_is_sent():
    session, fake, clock = connected()
    fake.planner_full = True
    lines = [f"G1X{i}Y{i}F100" for i in range(20)]
    for line in lines:
        session.send_line(line)
    queued = session.queued_lines
    assert queued > 1
    fake.state = "Door"  # safety door opened while lines waited
    clock.advance(0.2)
    run(session, fake)  # the Door report arrives; nothing has room yet
    fake.planner_full = False
    events = run(session, fake)
    refused = of(events, Refused)
    assert refused and "(it was queued)" in refused[0].reason
    assert any(f"{queued - 1} more" in n.message for n in of(events, Notice))
    assert session.queued_lines == 0
    sent_after_door = [line for line in fake.received_lines if line in lines[-queued:]]
    assert sent_after_door == []


def test_lines_blocked_between_an_alarm_and_the_welcome_line():
    session, fake, clock = connected()
    fake.inject("ALARM:6")  # homing reset; GRBL prints the welcome line next
    session.step()
    assert session.machine.state == "Alarm"
    assert "resetting" in of(session.send_line("$H"), Refused)[0].reason
    fake.inject(fake.welcome)
    events = session.step()
    assert not any("unexpectedly" in n.message for n in of(events, Notice))
    clock.advance(0.2)
    fake.state = "Alarm"
    run(session, fake)
    assert of(session.send_line("$H"), LineSent)


def test_limit_alarm_does_not_wait_for_a_welcome_line():
    session, fake, clock = connected()
    fake.trigger_alarm(2)  # locks GRBL; no welcome until a soft reset
    events = []
    for _ in range(30):
        clock.advance(0.2)
        events += run(session, fake)
    assert not any("no welcome" in n.message for n in of(events, Notice))


def test_unexpected_reset_with_lines_in_flight_warns_about_matching():
    session, fake, _ = connected()
    fake.planner_full = True
    session.send_line("G4P1")
    fake.press_reset()
    events = session.step()
    assert any("wrong line" in n.message for n in of(events, Notice))


class MuteFake(FakeGrbl):
    """A fake that can stop answering status queries, like a hung controller."""

    mute = False

    def _run_realtime_pass(self, flags):
        if self.mute:
            flags = flags - {STATUS_QUERY}
        super()._run_realtime_pass(flags)


def test_missing_status_reports_make_the_state_untrusted():
    session, fake, clock = connected(MuteFake())
    fake.mute = True
    events = []
    for _ in range(9):
        clock.advance(0.2)
        events += run(session, fake)
    assert of(events, StatusStale) == []  # 1.8 s: not yet
    clock.advance(0.2)
    events = run(session, fake)
    assert of(events, StatusStale)[0].stale
    assert session.status_stale
    assert "no recent status" in of(session.send_line("$$"), Refused)[0].reason
    assert of(session.send_realtime(SOFT_RESET), RealtimeSent)  # real-time still allowed

    fake.mute = False
    clock.advance(0.2)
    events = run(session, fake)
    assert StatusStale(False, 0.0) in events
    assert not session.status_stale


def test_status_timeout_restarts_after_a_welcome_line():
    session, fake, clock = connected(MuteFake())
    fake.mute = True
    clock.advance(1.5)
    fake.press_reset()
    session.step()
    clock.advance(1.0)  # 2.5 s since the last report, 1.0 s since the reset
    assert of(session.step(), StatusStale) == []


# --- Settings resets ($RST) -----------------------------------------------------------


@pytest.mark.parametrize("text", ["$RST=$", " $rst=$ ", "$RST = $"])
def test_settings_reset_scope_dollar(text):
    erased = settings_reset_scope(text)
    assert erased is not None and len(erased) == 1
    assert "$$ setting" in erased[0]


def test_settings_reset_scope_hash_and_star():
    hash_scope = settings_reset_scope("$RST=#")
    star_scope = settings_reset_scope("$rst=*")
    assert any("G54" in item for item in hash_scope)
    assert not any("$$" in item for item in hash_scope)
    assert set(settings_reset_scope("$RST=$")) | set(hash_scope) <= set(star_scope)
    assert any("$N startup" in item for item in star_scope)


@pytest.mark.parametrize("text", ["$RST", "$RST=", "$RST=X", "$$", "$X", "G0X1", "$RST=*!"])
def test_settings_reset_scope_ignores_everything_else(text):
    assert settings_reset_scope(text) is None


def test_fake_answers_settings_reset_in_idle_and_alarm_only():
    session, fake, _ = connected()
    session.send_line("$RST=#")
    replies = [e.raw for e in of(run(session, fake), Received)]
    assert "[MSG:Restoring defaults]" in replies
    assert fake.received_lines[-1] == "$RST=#"
