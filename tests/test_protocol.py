import pytest

from grbl_sender.core.grbl_codes import ALARM_MESSAGES, ERROR_MESSAGES
from grbl_sender.core.protocol import (
    Alarm,
    Error,
    Feedback,
    Ok,
    Setting,
    StartupResult,
    Status,
    Unknown,
    Welcome,
    is_realtime_byte,
    parse_line,
)


class TestSimpleResponses:
    def test_ok(self):
        assert parse_line("ok") == Ok()

    def test_ok_with_line_ending(self):
        assert parse_line("ok\r\n") == Ok()

    def test_error_with_code(self):
        assert parse_line("error:22") == Error(22, ERROR_MESSAGES[22])

    def test_error_with_unknown_code(self):
        result = parse_line("error:99")
        assert result == Error(99, "Unknown error code 99.")

    def test_error_text_only_pre_1_1(self):
        assert parse_line("error: Bad number format") == Error(None, "Bad number format")

    def test_alarm_with_code(self):
        assert parse_line("ALARM:1") == Alarm(1, ALARM_MESSAGES[1])

    def test_alarm_dual_axis_homing(self):
        assert parse_line("ALARM:10").message.startswith("Homing fail")

    def test_alarm_with_unknown_code(self):
        assert parse_line("ALARM:42") == Alarm(42, "Unknown alarm code 42.")

    def test_alarm_text_only(self):
        assert parse_line("ALARM:Hard limit") == Alarm(None, "Hard limit")


class TestWelcome:
    @pytest.mark.parametrize(
        ("line", "version"),
        [
            ("Grbl 1.1h ['$' for help]", "1.1h"),
            ("Grbl 1.1f ['$' for help]", "1.1f"),
            ("Grbl 0.9j ['$' for help]", "0.9j"),
            ("GrblHAL 1.1f ['$' or '$$' for help]", "1.1f"),
        ],
    )
    def test_version(self, line, version):
        result = parse_line(line)
        assert result == Welcome(version, line)


class TestFeedbackSettingsStartup:
    @pytest.mark.parametrize(
        ("line", "kind", "text"),
        [
            ("[MSG:'$H'|'$X' to unlock]", "MSG", "'$H'|'$X' to unlock"),
            ("[MSG:Caution: Unlocked]", "MSG", "Caution: Unlocked"),
            (
                "[GC:G0 G54 G17 G21 G90 G94 M5 M9 T0 F0 S0]",
                "GC",
                "G0 G54 G17 G21 G90 G94 M5 M9 T0 F0 S0",
            ),
            ("[VER:1.1h.20190825:]", "VER", "1.1h.20190825:"),
            ("[OPT:V,15,128]", "OPT", "V,15,128"),
            ("[G54:0.000,0.000,0.000]", "G54", "0.000,0.000,0.000"),
            ("[PRB:0.000,0.000,-1.000:1]", "PRB", "0.000,0.000,-1.000:1"),
            (
                "[HLP:$$ $# $G $I $N $x=val $Nx=line $J=line $SLP $C $X $H ~ ! ? ctrl-x]",
                "HLP",
                "$$ $# $G $I $N $x=val $Nx=line $J=line $SLP $C $X $H ~ ! ? ctrl-x",
            ),
            ("[echo:G1X1]", "echo", "G1X1"),
        ],
    )
    def test_feedback(self, line, kind, text):
        assert parse_line(line) == Feedback(kind, text)

    def test_numeric_setting(self):
        assert parse_line("$110=500.000") == Setting("110", "500.000")

    def test_startup_line_setting(self):
        assert parse_line("$N0=G54") == Setting("N0", "G54")

    def test_empty_startup_line_setting(self):
        assert parse_line("$N1=") == Setting("N1", "")

    def test_startup_result_ok(self):
        assert parse_line(">G54G20:ok") == StartupResult("G54G20", None)

    def test_startup_result_error(self):
        assert parse_line(">G54G20:error:7") == StartupResult("G54G20", 7)


class TestStatus:
    def test_typical_report(self):
        result = parse_line("<Idle|MPos:1.000,2.000,-3.500|FS:0,0|WCO:0.500,0.000,-10.000>")
        assert result == Status(
            state="Idle",
            mpos=(1.0, 2.0, -3.5),
            feed=0.0,
            spindle=0.0,
            wco=(0.5, 0.0, -10.0),
        )

    def test_all_fields(self):
        result = parse_line(
            "<Run|WPos:1.0,2.0,3.0|Bf:15,128|Ln:42|FS:500,12000|Ov:100,100,100|Pn:XZP|A:SF>"
        )
        assert result == Status(
            state="Run",
            wpos=(1.0, 2.0, 3.0),
            planner_blocks_free=15,
            rx_bytes_free=128,
            line_number=42,
            feed=500.0,
            spindle=12000.0,
            overrides=(100, 100, 100),
            pins="XZP",
            accessories="SF",
        )

    @pytest.mark.parametrize("state", ["Idle", "Run", "Jog", "Alarm", "Check", "Home", "Sleep"])
    def test_every_state(self, state):
        assert parse_line(f"<{state}|MPos:0,0,0>").state == state

    def test_hold_substate(self):
        result = parse_line("<Hold:0|MPos:0,0,0>")
        assert (result.state, result.substate) == ("Hold", 0)

    def test_door_substate(self):
        result = parse_line("<Door:1|MPos:0,0,0>")
        assert (result.state, result.substate) == ("Door", 1)

    def test_state_only(self):
        assert parse_line("<Idle>") == Status(state="Idle")

    def test_feed_only_variant(self):
        assert parse_line("<Idle|MPos:0,0,0|F:250>").feed == 250.0

    def test_four_axes(self):
        assert parse_line("<Idle|MPos:1,2,3,4>").mpos == (1.0, 2.0, 3.0, 4.0)

    def test_unknown_fields_are_ignored(self):
        result = parse_line("<Idle|MPos:0,0,0|Foo:bar|T:1|FS:0,0>")
        assert result == Status(state="Idle", mpos=(0.0, 0.0, 0.0), feed=0.0, spindle=0.0)

    def test_malformed_field_is_ignored_others_kept(self):
        result = parse_line("<Idle|MPos:abc,0,0|FS:10,20>")
        assert result == Status(state="Idle", feed=10.0, spindle=20.0)

    def test_short_fs_is_ignored(self):
        assert parse_line("<Idle|FS:10>").feed is None

    def test_unknown_state_is_kept_as_text(self):
        assert parse_line("<Tool|MPos:0,0,0>").state == "Tool"

    def test_empty_status_is_unknown(self):
        assert parse_line("<>") == Unknown("<>")


class TestUnknown:
    @pytest.mark.parametrize("line", ["", "   ", "garbage", "OK", "<Idle|MPos:0", "\x00\xff"])
    def test_never_raises(self, line):
        assert isinstance(parse_line(line), Unknown)


class TestRealtimeBytes:
    @pytest.mark.parametrize("byte", [b"?", b"!", b"~", b"\x18", b"\x85", b"\x90", b"\xff"])
    def test_realtime(self, byte):
        assert is_realtime_byte(byte[0])

    @pytest.mark.parametrize("byte", [b"G", b"$", b"\n", b"\r", b"0", b"\x7f"])
    def test_not_realtime(self, byte):
        assert not is_realtime_byte(byte[0])
