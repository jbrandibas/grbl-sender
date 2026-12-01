import pytest

from grbl_sender.core.protocol import (
    CYCLE_START,
    FEED_HOLD,
    JOG_CANCEL,
    SOFT_RESET,
    STATUS_QUERY,
    Alarm,
    Status,
    Unknown,
    Welcome,
    parse_line,
)
from grbl_sender.core.transport import Transport, TransportError
from grbl_sender.sim.fake_grbl import (
    RESET_TO_CONTINUE_MSG,
    UNLOCK_MSG,
    UNLOCKED_MSG,
    WELCOME,
    BufferOverflowError,
    FakeGrbl,
    OverflowMode,
)


@pytest.fixture
def grbl():
    fake = FakeGrbl()
    fake.open()
    fake.read_all()  # discard the welcome line
    return fake


def send(fake, line):
    fake.write(line.encode("ascii") + b"\n")
    fake.process_all()
    return fake.read_all()


def status(fake):
    fake.write(STATUS_QUERY)
    return parse_line(fake.read_all()[-1])


class TestLink:
    def test_is_a_transport(self):
        assert isinstance(FakeGrbl(), Transport)

    def test_welcome_on_open(self):
        fake = FakeGrbl()
        fake.open()
        assert fake.read_line(0.1) == WELCOME
        assert fake.read_line(0.1) is None

    def test_boot_into_alarm(self):
        fake = FakeGrbl(start_in_alarm=True)
        fake.open()
        assert fake.read_all() == [WELCOME, UNLOCK_MSG]
        assert fake.state == "Alarm"

    def test_closed_link_raises(self):
        fake = FakeGrbl()
        with pytest.raises(TransportError):
            fake.write(b"?")
        with pytest.raises(TransportError):
            fake.read_line(0.1)

    def test_close(self, grbl):
        grbl.close()
        assert not grbl.is_open
        with pytest.raises(TransportError):
            grbl.write(b"G0X1\n")

    def test_unplug_mid_session(self, grbl):
        grbl.unplug()
        assert not grbl.is_open
        with pytest.raises(TransportError, match="disconnected"):
            grbl.write(b"G0X1\n")
        with pytest.raises(TransportError):
            grbl.read_line(0.1)
        with pytest.raises(TransportError):
            grbl.open()


class TestRxBuffer:
    def test_bytes_wait_in_buffer_until_processed(self, grbl):
        grbl.write(b"G0X1\n")
        assert grbl.rx_bytes_used == 5
        assert grbl.read_all() == []
        assert grbl.step() is True
        assert grbl.rx_bytes_used == 0
        assert grbl.read_all() == ["ok"]
        assert grbl.received_lines == ["G0X1"]

    def test_partial_line_is_not_processed(self, grbl):
        grbl.write(b"G0X")
        assert grbl.step() is False
        grbl.write(b"1\n")
        assert grbl.step() is True

    def test_one_ok_per_line_in_order(self, grbl):
        grbl.write(b"G21\nG90\nBAD\n")
        grbl.scripted_errors["BAD"] = 20
        assert grbl.process_all() == 3
        assert grbl.read_all() == ["ok", "ok", "error:20"]

    def test_fill_to_exactly_capacity_is_allowed(self):
        fake = FakeGrbl(rx_buffer_size=10)
        fake.open()
        fake.write(b"G0X12345\n" + b"\n")  # 10 bytes
        assert fake.rx_bytes_used == 10
        assert fake.max_rx_bytes_used == 10

    def test_overflow_raises_by_default(self):
        fake = FakeGrbl(rx_buffer_size=10)
        fake.open()
        with pytest.raises(BufferOverflowError):
            fake.write(b"G0X1234567\n")  # 11 bytes

    def test_overflow_drop_mode_loses_bytes(self):
        fake = FakeGrbl(rx_buffer_size=10, overflow_mode=OverflowMode.DROP)
        fake.open()
        fake.write(b"G0X1234567\n")
        assert fake.dropped_bytes == 1
        assert fake.rx_bytes_used == 10
        assert fake.step() is False  # the newline was the dropped byte

    def test_processing_frees_space(self):
        fake = FakeGrbl(rx_buffer_size=10)
        fake.open()
        fake.write(b"G0X12345\n")
        fake.step()
        fake.write(b"G0X12345\n")  # fits again
        assert fake.rx_bytes_used == 9

    def test_planner_full_stalls_processing(self, grbl):
        grbl.write(b"G0X1\n")
        grbl.planner_full = True
        assert grbl.step() is False
        grbl.planner_full = False
        assert grbl.step() is True

    def test_crlf_gives_two_oks(self, grbl):
        # GRBL ends a line on '\r' or '\n', so a sender must send '\n' only.
        grbl.write(b"G21\r\n")
        assert grbl.process_all() == 2
        assert grbl.read_all() == ["ok", "ok"]

    def test_empty_line_gets_ok(self, grbl):
        assert send(grbl, "") == ["ok"]

    def test_normalizes_like_grbl(self, grbl):
        grbl.scripted_errors["G1X1"] = 22
        assert send(grbl, "g1 x1") == ["error:22"]

    def test_line_at_max_length_accepted(self, grbl):
        assert send(grbl, "G4P" + "1" * 76) == ["ok"]

    def test_over_long_line_gives_error_11(self):
        fake = FakeGrbl(rx_buffer_size=200)
        fake.open()
        fake.read_all()
        assert send(fake, "G4P" + "1" * 77) == ["error:11"]


class TestRealtime:
    def test_realtime_bypasses_buffer(self):
        fake = FakeGrbl(rx_buffer_size=5)
        fake.open()
        fake.read_all()
        fake.write(b"G0X1\n")  # buffer now full
        fake.write(STATUS_QUERY + FEED_HOLD + CYCLE_START + JOG_CANCEL)
        assert fake.rx_bytes_used == 5
        assert fake.realtime_received == [STATUS_QUERY, FEED_HOLD, CYCLE_START, JOG_CANCEL]

    def test_realtime_byte_mid_line_is_extracted(self, grbl):
        grbl.write(b"G0" + STATUS_QUERY + b"X1\n")
        assert grbl.read_all()[0].startswith("<Idle")
        grbl.process_all()
        assert grbl.received_lines == ["G0X1"]

    def test_status_report_parses(self, grbl):
        grbl.mpos = (1.0, 2.0, -3.0)
        grbl.wco = (0.5, 0.0, 0.0)
        assert status(grbl) == Status(
            state="Idle", mpos=(1.0, 2.0, -3.0), feed=0.0, spindle=0.0, wco=(0.5, 0.0, 0.0)
        )

    def test_wco_only_every_nth_report(self):
        fake = FakeGrbl(wco_report_interval=3)
        fake.open()
        reports = [status(fake) for _ in range(4)]
        assert [r.wco is not None for r in reports] == [True, False, False, True]

    def test_override_bytes_are_recorded_and_ignored(self, grbl):
        grbl.write(b"\x91")
        assert grbl.realtime_received == [b"\x91"]
        assert grbl.rx_bytes_used == 0


class TestStates:
    def test_motion_line_goes_to_run(self, grbl):
        send(grbl, "G1X10F500")
        assert grbl.state == "Run"
        grbl.complete_motion()
        assert grbl.state == "Idle"

    def test_non_motion_line_stays_idle(self, grbl):
        send(grbl, "G21")
        assert grbl.state == "Idle"

    def test_feed_hold_and_resume(self, grbl):
        send(grbl, "G1X10F500")
        grbl.write(FEED_HOLD)
        s = status(grbl)
        assert (s.state, s.substate) == ("Hold", 1)  # still decelerating
        grbl.complete_motion()
        s = status(grbl)
        assert (s.state, s.substate) == ("Hold", 0)  # stopped
        grbl.write(CYCLE_START)
        assert status(grbl).state == "Run"

    def test_resume_while_still_decelerating_is_ignored(self, grbl):
        # GRBL 1.1 drops a cycle start until the hold is complete (HARDWARE-CHECKS #21)
        send(grbl, "G1X10F500")
        grbl.write(FEED_HOLD + CYCLE_START)
        assert (grbl.state, grbl.substate) == ("Hold", 1)
        grbl.complete_motion()
        grbl.write(CYCLE_START)
        assert (grbl.state, grbl.substate) == ("Run", None)

    def test_resume_from_idle_hold_returns_to_idle(self, grbl):
        grbl.write(FEED_HOLD)
        grbl.write(CYCLE_START)
        assert (grbl.state, grbl.substate) == ("Idle", None)

    def test_status_in_same_pass_shows_state_before_hold(self, grbl):
        # GRBL 1.1 prints the report before applying the hold (HARDWARE-CHECKS #22)
        send(grbl, "G1X10F500")
        grbl.write(FEED_HOLD + STATUS_QUERY)
        assert parse_line(grbl.read_all()[-1]).state == "Run"
        assert (grbl.state, grbl.substate) == ("Hold", 1)

    def test_cycle_start_dropped_when_hold_in_same_pass(self, grbl):
        grbl.write(FEED_HOLD)
        grbl.write(CYCLE_START + FEED_HOLD)
        assert (grbl.state, grbl.substate) == ("Hold", 0)

    def test_reset_in_a_write_drops_the_other_realtime_bytes(self, grbl):
        grbl.write(FEED_HOLD + SOFT_RESET + STATUS_QUERY)
        assert grbl.read_all() == [
            WELCOME,
            "<Idle|MPos:0.000,0.000,0.000|FS:0,0|WCO:0.000,0.000,0.000>",
        ]

    def test_pause_button(self, grbl):
        send(grbl, "G1X10F500")
        grbl.press_pause()
        assert (grbl.state, grbl.substate) == ("Hold", 1)
        assert grbl.realtime_received == []

    def test_resume_button(self, grbl):
        send(grbl, "M0")
        grbl.press_resume()
        assert grbl.state == "Idle"
        assert grbl.read_all() == ["ok"]
        assert grbl.realtime_received == []

    def test_reset_button_during_motion_alarms(self, grbl):
        send(grbl, "G1X10F500")
        grbl.press_reset()
        assert grbl.read_all()[:2] == ["ALARM:3", WELCOME]

    def test_reset_button_when_idle_just_reboots(self, grbl):
        grbl.press_reset()
        assert grbl.read_all() == [WELCOME]
        assert grbl.state == "Idle"

    def test_program_pause_holds_until_cycle_start(self, grbl):
        assert send(grbl, "M0") == []  # the ok waits for the resume
        assert (grbl.state, grbl.substate) == ("Hold", 0)
        grbl.write(CYCLE_START)
        assert grbl.state == "Idle"
        assert grbl.read_all() == ["ok"]

    def test_optional_stop_m1_is_ignored(self, grbl):
        assert send(grbl, "M1") == ["ok"]
        assert grbl.state == "Idle"

    def test_lines_after_program_pause_wait_for_resume(self, grbl):
        grbl.write(b"M0\nG1X5F500\n")
        grbl.process_all()
        assert grbl.received_lines == ["M0"]
        grbl.write(CYCLE_START)
        grbl.process_all()
        assert grbl.received_lines == ["M0", "G1X5F500"]
        assert grbl.read_all() == ["ok", "ok"]
        assert grbl.state == "Run"

    def test_feed_hold_when_idle_goes_straight_to_hold_complete(self, grbl):
        # GRBL 1.1 protocol.c: Idle + feed hold sets SUSPEND_HOLD_COMPLETE (HARDWARE-CHECKS #19)
        grbl.write(FEED_HOLD)
        assert (grbl.state, grbl.substate) == ("Hold", 0)

    def test_lines_queued_during_idle_hold_do_not_start_motion(self, grbl):
        grbl.write(FEED_HOLD)
        assert send(grbl, "G1X10F500") == ["ok"]
        assert (grbl.state, grbl.substate) == ("Hold", 0)

    def test_jog_and_cancel(self, grbl):
        assert send(grbl, "$J=G91 G21 X10 F1000") == ["ok"]
        assert grbl.state == "Jog"
        grbl.write(JOG_CANCEL)
        assert grbl.state == "Idle"

    def test_jog_cancel_leaves_queued_lines(self, grbl):
        send(grbl, "$J=G91X10F1000")
        grbl.write(b"G21\n")
        grbl.write(JOG_CANCEL)
        assert grbl.rx_bytes_used == 4
        assert grbl.process_all() == 1

    def test_feed_hold_cancels_jog(self, grbl):
        send(grbl, "$J=G91X10F1000")
        grbl.write(FEED_HOLD)
        assert grbl.state == "Idle"

    def test_gcode_locked_during_jog(self, grbl):
        send(grbl, "$J=G91X10F1000")
        assert send(grbl, "G0X1") == ["error:9"]

    def test_jog_refused_while_running(self, grbl):
        send(grbl, "G1X10F500")
        assert send(grbl, "$J=G91X10F1000") == ["error:8"]

    def test_home(self, grbl):
        assert send(grbl, "$H") == ["ok"]
        assert grbl.state == "Idle"


class TestSoftReset:
    def test_reset_when_idle(self, grbl):
        grbl.write(SOFT_RESET)
        assert grbl.read_all() == [WELCOME]
        assert grbl.state == "Idle"

    def test_reset_flushes_rx_buffer(self, grbl):
        grbl.write(b"G0X1\nG0X2\n")
        grbl.write(SOFT_RESET)
        assert grbl.rx_bytes_used == 0
        assert grbl.process_all() == 0

    def test_reset_during_run_alarms(self, grbl):
        send(grbl, "G1X10F500")
        grbl.write(SOFT_RESET)
        assert grbl.read_all() == ["ALARM:3", WELCOME, UNLOCK_MSG]
        assert grbl.state == "Alarm"

    def test_reset_after_hold_keeps_position_no_alarm(self, grbl):
        # The spec's Stop sequence: feed hold, wait for Hold:0, then soft reset.
        send(grbl, "G1X10F500")
        grbl.write(FEED_HOLD)
        grbl.complete_motion()  # Hold:1 -> Hold:0
        grbl.write(SOFT_RESET)
        assert grbl.read_all() == [WELCOME]
        assert grbl.state == "Idle"

    def test_reset_while_hold_still_decelerating_alarms(self, grbl):
        # A Stop that resets on seeing "Hold" without waiting for Hold:0 loses position.
        send(grbl, "G1X10F500")
        grbl.write(FEED_HOLD)
        grbl.write(SOFT_RESET)
        assert grbl.read_all() == ["ALARM:3", WELCOME, UNLOCK_MSG]
        assert grbl.state == "Alarm"

    def test_reset_during_jog_alarms(self, grbl):
        send(grbl, "$J=G91X10F1000")
        grbl.write(SOFT_RESET)
        assert grbl.read_all()[0] == "ALARM:3"

    def test_reset_in_alarm_stays_in_alarm(self, grbl):
        grbl.trigger_alarm(9)
        grbl.read_all()
        grbl.write(SOFT_RESET)
        assert grbl.read_all() == [WELCOME, UNLOCK_MSG]
        assert grbl.state == "Alarm"


class TestAlarms:
    def test_alarm_blocks_gcode(self, grbl):
        grbl.trigger_alarm(9)
        assert grbl.read_all() == ["ALARM:9", WELCOME, UNLOCK_MSG]
        assert send(grbl, "G0X1") == ["error:9"]
        assert send(grbl, "$J=G91X1F100") == ["error:8"]

    def test_unlock(self, grbl):
        grbl.trigger_alarm(9)
        grbl.read_all()
        assert send(grbl, "$X") == [UNLOCKED_MSG, "ok"]
        assert grbl.state == "Idle"

    def test_home_clears_alarm(self, grbl):
        grbl.trigger_alarm(9)
        send(grbl, "$H")
        assert grbl.state == "Idle"

    def test_alarm_mid_stream_flushes_unanswered_lines(self, grbl):
        # Lines already sent but not yet processed never get an ok or error.
        # A streamer waiting for those replies would hang.
        grbl.write(b"G1X1F500\nG1X2\nG1X3\n")
        grbl.step()
        grbl.trigger_alarm(9)
        assert grbl.rx_bytes_used == 0
        assert grbl.process_all() == 0
        assert grbl.read_all() == ["ok", "ALARM:9", WELCOME, UNLOCK_MSG]

    def test_critical_alarm_keeps_unanswered_lines_until_reset(self, grbl):
        grbl.write(b"G1X1F500\nG1X2\n")
        grbl.trigger_alarm(1)
        assert grbl.rx_bytes_used > 0
        grbl.write(SOFT_RESET)
        assert grbl.rx_bytes_used == 0
        assert grbl.process_all() == 0

    def test_status_answered_while_locked_after_critical_alarm(self, grbl):
        grbl.trigger_alarm(2)
        grbl.read_all()
        assert status(grbl).state == "Alarm"

    def test_critical_alarm_locks_until_reset(self, grbl):
        grbl.write(b"G1X1F500\n")
        grbl.trigger_alarm(1)
        assert grbl.read_all() == ["ALARM:1", RESET_TO_CONTINUE_MSG]
        assert grbl.step() is False  # GRBL ignores everything...
        grbl.write(FEED_HOLD + CYCLE_START)
        assert grbl.state == "Alarm"
        grbl.write(SOFT_RESET)  # ...except a soft reset
        assert grbl.read_all() == [WELCOME, UNLOCK_MSG]
        assert send(grbl, "$X") == [UNLOCKED_MSG, "ok"]


class TestSystemCommands:
    def test_build_info(self, grbl):
        assert send(grbl, "$I") == ["[VER:1.1h.20190825:]", "[OPT:V,15,128]", "ok"]

    def test_parser_state(self, grbl):
        assert send(grbl, "$G")[-1] == "ok"

    def test_settings_dump(self, grbl):
        lines = send(grbl, "$$")
        assert lines[-1] == "ok"
        assert "$10=1" in lines

    def test_setting_write(self, grbl):
        assert send(grbl, "$110=4000") == ["ok"]

    def test_setting_write_allowed_in_alarm(self, grbl):
        grbl.trigger_alarm(9)
        grbl.read_all()
        assert send(grbl, "$110=4000") == ["ok"]
        assert send(grbl, "$N0=G54") == ["ok"]

    def test_setting_write_refused_while_running(self, grbl):
        send(grbl, "G1X10F500")
        assert send(grbl, "$110=4000") == ["error:8"]

    def test_unknown_system_command(self, grbl):
        assert send(grbl, "$Q") == ["error:3"]


def test_everything_the_fake_says_is_understood_by_the_parser():
    """Guards against the fake and the parser drifting apart."""
    fake = FakeGrbl(start_in_alarm=True)
    fake.open()
    for line in ["$X", "$I", "$G", "$$", "$#", "$N", "G1X1F500", "$Q"]:
        fake.write(line.encode() + b"\n")
        fake.process_all()
    fake.write(STATUS_QUERY + FEED_HOLD + SOFT_RESET)
    fake.trigger_alarm(1)
    lines = fake.read_all()
    parsed = [parse_line(line) for line in lines]
    assert not [line for line, p in zip(lines, parsed, strict=True) if isinstance(p, Unknown)]
    assert isinstance(parsed[0], Welcome)
    assert any(isinstance(p, Alarm) for p in parsed)
