"""Deterministic streamer tests against the single-threaded FakeGrbl.

The rig plays the part of the worker loop: it reads every line the fake has produced,
parses it, applies it to the machine model, and hands it to the streamer.
"""

import random

import pytest

from grbl_sender.core.gcode import CleanLine, GCodeError
from grbl_sender.core.grbl_codes import error_message
from grbl_sender.core.machine import MachineModel, MachineState
from grbl_sender.core.protocol import (
    CYCLE_START,
    FEED_HOLD,
    SOFT_RESET,
    STATUS_QUERY,
    Ok,
    parse_line,
)
from grbl_sender.core.streamer import (
    AlarmAbort,
    Fault,
    Finished,
    LineError,
    MachineHold,
    MachineResume,
    Progress,
    Stopped,
    Streamer,
    StreamRefused,
    StreamState,
    _is_program_pause,
)
from grbl_sender.sim.fake_grbl import WELCOME, FakeGrbl


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def program(*texts, first_line_no=1):
    return [CleanLine(first_line_no + i, t) for i, t in enumerate(texts)]


class Rig:
    def __init__(self, lines, *, fake=None, **streamer_kw):
        self.fake = fake or FakeGrbl()
        self.fake.open()
        self.model = MachineModel()
        self.clock = FakeClock()
        self.events = []
        self.streamer = Streamer(self.fake, lines, clock=self.clock, **streamer_kw)
        self.drain()
        self.poll()

    def drain(self):
        while (line := self.fake.read_line(0)) is not None:
            response = parse_line(line)
            self.model.apply(response)
            self.events += self.streamer.handle(response)

    def poll(self):
        self.fake.write(STATUS_QUERY)
        self.drain()

    def start(self):
        self.events += self.streamer.start(self.model.state)
        self.drain()

    def step(self):
        stepped = self.fake.step()
        self.drain()
        return stepped

    def process(self):
        while self.step():
            pass

    def do(self, command):
        method = getattr(self.streamer, command)
        self.events += method()
        self.drain()

    def polls(self, n):
        for _ in range(n):
            self.poll()

    def finish_motion(self):
        """Let the machine come to rest and report it, as the poller would."""
        self.fake.complete_motion()
        self.polls(3)

    def settle_and_resume(self):
        """Let the hold complete, poll until the streamer has a fresh Hold:0, resume."""
        self.fake.complete_motion()
        self.polls(2)  # the first report after the hold is skipped
        assert self.streamer.can_resume
        self.do("resume")

    def of_type(self, kind):
        return [e for e in self.events if isinstance(e, kind)]

    @property
    def state(self):
        return self.streamer.state

    @property
    def resets_sent(self):
        return self.fake.realtime_received.count(SOFT_RESET)


def motion_program(n, length=10):
    return program(*(f"G1X{i}".ljust(length, "0") for i in range(n)))


class TestConstruction:
    def test_empty_program_rejected(self):
        with pytest.raises(ValueError, match="no lines"):
            Streamer(FakeGrbl(), [])

    def test_line_that_cannot_fit_rejected(self):
        with pytest.raises(ValueError, match="does not fit"):
            Streamer(FakeGrbl(), program("G1X12345"), rx_buffer_size=8)

    def test_line_that_exactly_fits_accepted(self):
        Streamer(FakeGrbl(), program("G1X1234"), rx_buffer_size=8)

    @pytest.mark.parametrize(
        ("text", "reason"),
        [
            ("$H", "system command"),
            ("$RST=*", "system command"),
            ("G1X1!", "real-time"),
            ("g1x1", "not cleaned"),
            ("G1 X1", "not cleaned"),
            ("G1X1(c)", "not cleaned"),
        ],
    )
    def test_lines_the_cleaner_would_refuse_are_rejected(self, text, reason):
        with pytest.raises(GCodeError) as info:
            Streamer(FakeGrbl(), [CleanLine(1, "G21"), CleanLine(7, text)])
        assert info.value.line_no == 7
        assert reason in str(info.value).lower()


class TestStart:
    @pytest.mark.parametrize("state", [None, "Alarm", "Run", "Hold", "Jog", "Door"])
    def test_refused_unless_idle(self, state):
        fake = FakeGrbl()
        fake.open()
        streamer = Streamer(fake, program("G21"))
        with pytest.raises(StreamRefused, match="Idle"):
            streamer.start(MachineState(state=state))
        assert streamer.state is StreamState.READY
        assert fake.rx_bytes_used == 0

    def test_refused_twice(self):
        rig = Rig(program("G21"))
        rig.start()
        with pytest.raises(StreamRefused):
            rig.streamer.start(rig.model.state)

    def test_start_fills_buffer(self):
        rig = Rig(program("G21", "G90", "G1X1F500"))
        rig.start()
        assert rig.state is StreamState.RUNNING
        assert rig.streamer.lines_sent == 3
        assert rig.fake.rx_bytes_used == rig.streamer.bytes_in_flight == 4 + 4 + 9


class TestBufferAccounting:
    def test_fills_to_exactly_capacity_and_no_further(self):
        # 62 + 1 and 63 + 1 bytes = 127; the third line must wait.
        rig = Rig(program("G4P" + "0" * 59, "G4P" + "0" * 60, "G21"))
        rig.start()
        assert rig.streamer.lines_sent == 2
        assert rig.fake.rx_bytes_used == 127
        rig.step()
        assert rig.streamer.lines_sent == 3

    def test_waits_for_room_not_just_any_ok(self):
        rig = Rig(program("G4P" + "0" * 59, "G4P" + "0" * 60, "G4P" + "0" * 70))
        rig.start()
        rig.step()  # frees 63 bytes; the 74-byte line still does not fit
        assert rig.streamer.lines_sent == 2
        rig.step()
        assert rig.streamer.lines_sent == 3

    @pytest.mark.parametrize("seed", range(5))
    def test_never_exceeds_buffer_with_random_line_lengths(self, seed):
        rng = random.Random(seed)
        lines = [f"G1X{i}".ljust(rng.randint(5, 79), "0") for i in range(400)]
        rig = Rig(program(*lines))
        rig.start()
        while rig.step():
            assert rig.fake.rx_bytes_used == rig.streamer.bytes_in_flight
            assert rig.streamer.bytes_in_flight <= 127
        assert rig.fake.received_lines == lines
        assert rig.fake.max_rx_bytes_used <= 127
        assert rig.streamer.lines_acked == 400

    def test_smaller_configured_buffer_is_respected(self):
        fake = FakeGrbl(rx_buffer_size=40)
        rig = Rig(motion_program(50), fake=fake, rx_buffer_size=40)
        rig.start()
        rig.process()
        assert rig.streamer.lines_acked == 50
        assert fake.max_rx_bytes_used <= 40

    def test_realtime_bytes_not_counted(self):
        rig = Rig(program("G4P" + "0" * 59, "G4P" + "0" * 60, "G21"))
        rig.start()
        before = rig.streamer.bytes_in_flight
        rig.do("pause")
        rig.polls(2)
        rig.do("resume")
        assert rig.streamer.bytes_in_flight == before == 127
        assert rig.fake.rx_bytes_used == 127  # the fake would raise if realtime counted

    def test_progress(self):
        rig = Rig(program("G21", "G90", "G1X1F500", "G1Y1"))
        rig.start()
        rig.step()
        assert rig.of_type(Progress)[-1] == Progress(4, 1, 4)
        assert rig.streamer.percent == 25.0
        rig.clock.advance(3.5)
        assert rig.streamer.elapsed == 3.5


class TestCompletion:
    def test_runs_to_done(self):
        rig = Rig(motion_program(30))
        rig.start()
        rig.process()
        assert rig.state is StreamState.FINISHING
        rig.finish_motion()
        assert rig.state is StreamState.DONE
        assert rig.of_type(Finished) == [Finished()]

    def test_one_idle_report_is_not_enough(self):
        rig = Rig(motion_program(3))
        rig.start()
        rig.process()
        rig.fake.complete_motion()
        rig.poll()
        assert rig.state is StreamState.FINISHING
        rig.poll()
        assert rig.state is StreamState.DONE

    def test_run_report_resets_the_idle_count(self):
        rig = Rig(motion_program(3))
        rig.start()
        rig.process()
        rig.fake.inject("<Idle|MPos:0.000,0.000,0.000>")
        rig.drain()
        rig.poll()  # fake is still Run
        rig.fake.inject("<Idle|MPos:0.000,0.000,0.000>")
        rig.drain()
        assert rig.state is StreamState.FINISHING

    def test_elapsed_freezes_when_done(self):
        rig = Rig(motion_program(2))
        rig.start()
        rig.clock.advance(2)
        rig.process()
        rig.finish_motion()
        rig.clock.advance(100)
        assert rig.streamer.elapsed == 2

    def test_is_active_only_between_start_and_end(self):
        rig = Rig(motion_program(2))
        assert not rig.streamer.is_active
        rig.start()
        assert rig.streamer.is_active
        rig.process()
        assert rig.streamer.is_active  # FINISHING: GRBL may still be busy
        rig.finish_motion()
        assert not rig.streamer.is_active


class TestPauseResume:
    def test_pause_holds_and_stops_feeding(self):
        rig = Rig(motion_program(40, length=20))
        rig.start()
        rig.step()  # first move starts: Run
        sent = rig.streamer.lines_sent
        rig.do("pause")
        assert rig.state is StreamState.PAUSED
        assert rig.fake.realtime_received[-1] == FEED_HOLD
        assert (rig.fake.state, rig.fake.substate) == ("Hold", 1)
        rig.process()  # GRBL keeps acknowledging what it already has
        assert rig.streamer.lines_acked == sent == rig.streamer.lines_sent
        assert rig.streamer.bytes_in_flight == 0

    def test_resume_continues(self):
        rig = Rig(motion_program(40, length=20))
        rig.start()
        rig.step()
        rig.do("pause")
        rig.process()
        rig.settle_and_resume()
        assert rig.fake.realtime_received[-1] == CYCLE_START
        assert rig.state is StreamState.RUNNING
        rig.process()
        assert rig.streamer.lines_acked == 40
        rig.finish_motion()
        assert rig.state is StreamState.DONE

    def test_resume_refused_while_decelerating(self):
        rig = Rig(motion_program(40, length=20))
        rig.start()
        rig.step()
        rig.do("pause")
        rig.polls(2)  # first report skipped; second is a fresh Hold:1
        received = len(rig.fake.realtime_received)
        with pytest.raises(StreamRefused, match="Hold:1"):
            rig.streamer.resume()
        assert rig.state is StreamState.PAUSED
        assert CYCLE_START not in rig.fake.realtime_received[received:]

    def test_resume_allowed_at_hold_complete(self):
        rig = Rig(motion_program(40, length=20))
        rig.start()
        rig.do("pause")  # nothing moving yet: Hold:0 at once
        rig.polls(2)
        rig.do("resume")
        assert rig.state is StreamState.RUNNING

    def test_pause_while_finishing_resumes_to_finishing(self):
        rig = Rig(motion_program(2))
        rig.start()
        rig.process()
        rig.do("pause")
        rig.settle_and_resume()
        assert rig.state is StreamState.FINISHING

    def test_pause_refused_when_not_running(self):
        rig = Rig(program("G21"))
        with pytest.raises(StreamRefused):
            rig.streamer.pause()

    def test_resume_refused_when_running(self):
        rig = Rig(program("G21"))
        rig.start()
        with pytest.raises(StreamRefused):
            rig.streamer.resume()


class TestMachineHold:
    def test_program_pause_moves_stream_to_paused(self):
        rig = Rig(program("G1X1F500", "M0", "G1X2", "G1X3"))
        rig.start()
        rig.step()
        rig.step()  # M0: Hold:0
        rig.polls(3)
        assert rig.state is StreamState.PAUSED
        assert len(rig.of_type(MachineHold)) == 1
        rig.do("resume")
        rig.process()
        rig.finish_motion()
        assert rig.state is StreamState.DONE

    def test_single_hold_report_does_not_pause(self):
        rig = Rig(motion_program(40, length=20))
        rig.fake.planner_full = True
        rig.start()
        rig.poll()
        rig.fake.inject("<Hold:0|MPos:0.000,0.000,0.000>")
        rig.drain()
        rig.poll()  # Idle (planner stalled, nothing moving)
        rig.fake.inject("<Hold:0|MPos:0.000,0.000,0.000>")
        rig.drain()
        assert rig.state is StreamState.RUNNING

    def test_machine_hold_while_finishing(self):
        rig = Rig(motion_program(2))
        rig.start()
        rig.process()
        assert rig.state is StreamState.FINISHING
        rig.fake.press_pause()  # control box Pause while the last moves run
        rig.polls(2)
        assert rig.state is StreamState.PAUSED
        rig.settle_and_resume()
        assert rig.state is StreamState.FINISHING
        rig.fake.complete_motion()
        rig.polls(2)  # '~' sent: skip one report, then two Idle reports
        assert rig.state is StreamState.FINISHING
        rig.poll()
        assert rig.state is StreamState.DONE

    def test_m0_ok_arrives_only_after_resume(self):
        rig = Rig(program("G1X1F500", "M0"))
        rig.start()
        rig.process()
        assert rig.state is StreamState.RUNNING  # M0 still in flight: no ok yet
        rig.polls(2)
        assert rig.state is StreamState.PAUSED
        rig.do("resume")
        assert rig.streamer.lines_acked == 2
        assert rig.state is StreamState.FINISHING
        rig.polls(3)
        assert rig.state is StreamState.DONE


class TestStop:
    def test_waits_for_hold_complete_before_reset(self):
        rig = Rig(motion_program(40, length=20))
        rig.start()
        rig.step()
        rig.do("stop")
        assert rig.state is StreamState.STOPPING_HOLD
        assert rig.fake.realtime_received[-2:] == [FEED_HOLD, STATUS_QUERY]
        rig.polls(5)  # still decelerating: Hold:1
        assert rig.resets_sent == 0
        rig.fake.complete_motion()  # Hold:0
        rig.poll()
        assert rig.resets_sent == 0  # one stopped report is not enough
        rig.poll()
        assert rig.resets_sent == 1
        assert rig.state is StreamState.STOPPED
        (stopped,) = rig.of_type(Stopped)
        assert (stopped.forced, stopped.alarm_code) == (False, None)
        assert "position is kept" in stopped.message
        assert rig.fake.state == "Idle"  # no ALARM:3: the reset came after motion stopped
        assert rig.streamer.bytes_in_flight == 0

    def test_stops_sending_lines(self):
        rig = Rig(motion_program(40, length=20))
        rig.start()
        sent = rig.streamer.lines_sent
        rig.do("stop")
        rig.process()
        assert rig.streamer.lines_sent == sent

    def test_reports_from_before_the_hold_do_not_count(self):
        # Paused at Hold:0 with plenty of Hold:0 reports already seen. None of them
        # count: the first report after stop's feed hold is skipped, then two are needed.
        rig = Rig(motion_program(40, length=20))
        rig.start()
        rig.step()
        rig.do("pause")
        rig.fake.complete_motion()
        rig.polls(4)
        rig.do("stop")  # the reply to stop's own status query is the skipped report
        assert rig.resets_sent == 0
        rig.poll()
        assert rig.resets_sent == 0
        rig.poll()
        assert rig.resets_sent == 1
        assert rig.state is StreamState.STOPPED

    def test_stale_hold_report_after_resume_does_not_reset_during_motion(self):
        # Pause, resume, stop. An old Hold:0 report still in transit must not trigger
        # the reset while the machine is decelerating from the new hold.
        rig = Rig(motion_program(40, length=20))
        rig.start()
        rig.step()
        rig.do("pause")
        rig.settle_and_resume()
        rig.step()
        rig.do("stop")  # fake: Hold:1
        rig.fake.inject("<Hold:0|MPos:0.000,0.000,0.000>")  # stale, from the pause
        rig.drain()
        rig.poll()  # Hold:1
        assert rig.resets_sent == 0
        rig.fake.complete_motion()
        rig.polls(2)
        assert rig.resets_sent == 1
        assert rig.fake.state == "Idle"

    def test_stop_while_paused_on_error(self):
        rig = Rig(motion_program(40, length=20))
        rig.fake.scripted_errors["G1X10000000000000000"] = 20
        rig.start()
        rig.process()
        assert rig.state is StreamState.PAUSED_ON_ERROR
        rig.fake.complete_motion()
        rig.do("stop")
        rig.polls(2)
        assert rig.state is StreamState.STOPPED

    def test_idle_with_nothing_in_flight_resets(self):
        rig = Rig(program("G21"))
        rig.start()
        rig.do("stop")  # in flight: G21, not yet processed
        rig.process()
        rig.fake.inject("<Idle|MPos:0.000,0.000,0.000>")
        rig.fake.inject("<Idle|MPos:0.000,0.000,0.000>")
        rig.drain()
        assert rig.resets_sent == 1
        assert rig.state is StreamState.STOPPED

    def test_idle_with_lines_in_flight_does_not_reset(self):
        rig = Rig(motion_program(10))
        rig.fake.planner_full = True  # lines stay unprocessed in GRBL's buffer
        rig.start()
        rig.do("stop")
        for _ in range(3):
            rig.fake.inject("<Idle|MPos:0.000,0.000,0.000>")
        rig.drain()
        assert rig.resets_sent == 0
        assert rig.state is StreamState.STOPPING_HOLD

    def test_moving_report_breaks_the_run_of_stopped_reports(self):
        rig = Rig(motion_program(10))
        rig.start()
        rig.do("stop")
        rig.fake.inject("<Hold:0|MPos:0.000,0.000,0.000>")
        rig.fake.inject("<Hold:1|MPos:0.000,0.000,0.000>")
        rig.fake.inject("<Hold:0|MPos:0.000,0.000,0.000>")
        rig.drain()
        assert rig.resets_sent == 0

    def test_hold_timeout_forces_reset(self):
        rig = Rig(motion_program(40, length=20), hold_timeout=5.0)
        rig.start()
        rig.step()  # moving: the hold will sit at Hold:1 because motion never completes
        rig.do("stop")
        rig.clock.advance(4.9)
        rig.events += rig.streamer.tick()
        assert rig.resets_sent == 0
        rig.clock.advance(0.1)
        rig.events += rig.streamer.tick()
        assert rig.resets_sent == 1
        rig.drain()  # fake was still Hold:1, so it answers ALARM:3 then the welcome
        assert rig.state is StreamState.STOPPED
        (stopped,) = rig.of_type(Stopped)
        assert stopped.forced
        assert stopped.alarm_code == 3

    def test_forced_reset_without_alarm_reports_position_may_be_lost(self):
        rig = Rig(motion_program(10))
        rig.fake.planner_full = True
        rig.start()
        rig.do("stop")  # fake: Hold:0 at once (nothing was moving)
        rig.clock.advance(10)
        rig.events += rig.streamer.tick()
        rig.drain()
        (stopped,) = rig.of_type(Stopped)
        assert stopped.forced
        assert stopped.alarm_code is None
        assert "re-home" in stopped.message

    def test_reset_timeout_faults(self):
        rig = Rig(motion_program(5), reset_timeout=5.0)
        rig.start()
        rig.do("stop")
        rig.fake.complete_motion()
        # Read two status reports but hold back the welcome line that follows the reset.
        for _ in range(2):
            rig.fake.write(STATUS_QUERY)
            rig.events += rig.streamer.handle(parse_line(rig.fake.read_line(0)))
        assert rig.state is StreamState.STOPPING_RESET
        rig.fake.read_all()
        rig.clock.advance(5)
        rig.events += rig.streamer.tick()
        assert rig.state is StreamState.FAULTED
        assert "welcome" in rig.of_type(Fault)[0].reason

    def test_alarm_during_stop_ends_the_stop(self):
        rig = Rig(motion_program(10))
        rig.start()
        rig.do("stop")
        rig.fake.trigger_alarm(1)
        rig.drain()
        assert rig.state is StreamState.STOPPED
        assert rig.of_type(Stopped)[0].alarm_code == 1

    def test_stray_reply_during_stop_is_ignored(self):
        rig = Rig(program("G21"))
        rig.start()
        rig.do("stop")
        rig.process()
        rig.fake.inject("ok")
        rig.drain()
        assert rig.state is StreamState.STOPPING_HOLD
        rig.polls(2)
        assert rig.resets_sent == 1

    def test_stop_twice_is_refused(self):
        rig = Rig(motion_program(5))
        rig.start()
        rig.do("stop")
        with pytest.raises(StreamRefused):
            rig.streamer.stop()

    def test_stop_before_start(self):
        rig = Rig(program("G21"))
        rig.do("stop")
        assert rig.state is StreamState.STOPPED
        assert rig.fake.realtime_received == [STATUS_QUERY]  # only the rig's poll

    def test_stop_refused_when_done(self):
        rig = Rig(program("G21"))
        rig.start()
        rig.process()
        rig.finish_motion()
        with pytest.raises(StreamRefused):
            rig.streamer.stop()

    def test_stop_while_finishing(self):
        rig = Rig(motion_program(3))
        rig.start()
        rig.process()
        rig.do("stop")
        rig.fake.complete_motion()
        rig.polls(2)
        assert rig.state is StreamState.STOPPED


class TestErrors:
    def test_error_reports_source_line_and_holds(self):
        lines = program("G21", "G90", "G99", "G1X1F500", "G1Y1", first_line_no=10)
        rig = Rig(lines)
        rig.fake.scripted_errors["G99"] = 20
        rig.start()
        rig.process()
        (error,) = rig.of_type(LineError)
        assert (error.line_no, error.text, error.code) == (12, "G99", 20)
        assert error.message == error_message(20)
        assert rig.state is StreamState.PAUSED_ON_ERROR
        assert FEED_HOLD in rig.fake.realtime_received

    def test_no_new_lines_after_error(self):
        rig = Rig(motion_program(60, length=20))
        bad = rig.streamer._program[2].text
        rig.fake.scripted_errors[bad] = 33
        rig.start()
        while not rig.of_type(LineError):
            rig.step()
        sent = rig.streamer.lines_sent
        rig.process()
        assert rig.streamer.lines_sent == sent
        assert rig.streamer.lines_acked == sent

    def test_multiple_errors_collected(self):
        rig = Rig(program("G21", "G98", "G99", "G90"))
        rig.fake.scripted_errors |= {"G98": 20, "G99": 20}
        rig.start()
        rig.process()
        assert [e.line_no for e in rig.streamer.errors] == [2, 3]

    def test_resume_after_error_finishes_job(self):
        rig = Rig(program("G21", "G99", "G1X1F500", "G1Y1"))
        rig.fake.scripted_errors["G99"] = 20
        rig.start()
        rig.process()
        assert rig.state is StreamState.PAUSED_ON_ERROR
        rig.settle_and_resume()
        rig.process()
        rig.finish_motion()
        assert rig.state is StreamState.DONE
        assert rig.streamer.lines_acked == 4

    def test_error_while_paused(self):
        rig = Rig(program("G21", "G99"))
        rig.fake.scripted_errors["G99"] = 20
        rig.start()
        rig.do("pause")
        rig.process()
        assert rig.state is StreamState.PAUSED_ON_ERROR


class TestAlarms:
    def test_alarm_mid_stream_aborts_without_waiting(self):
        rig = Rig(motion_program(40, length=20))
        rig.start()
        rig.step()
        rig.step()
        rig.fake.trigger_alarm(9)  # flushes the RX buffer: in-flight lines get no reply
        rig.drain()
        assert rig.state is StreamState.ALARMED
        (abort,) = rig.of_type(AlarmAbort)
        assert abort.code == 9
        assert abort.last_acked_line_no == 2
        assert "Homing" in abort.message
        assert rig.streamer.bytes_in_flight == 0
        assert rig.model.state.state == "Alarm"

    def test_no_writes_after_alarm(self):
        rig = Rig(motion_program(40, length=20))
        rig.start()
        rig.fake.trigger_alarm(9)
        received = len(rig.fake.realtime_received)
        sent = rig.streamer.lines_sent
        rig.drain()
        rig.poll()
        assert rig.streamer.lines_sent == sent
        assert rig.fake.realtime_received[received:] == [STATUS_QUERY]  # only the rig's

    def test_critical_alarm_does_not_auto_reset(self):
        rig = Rig(motion_program(40, length=20))
        rig.start()
        rig.fake.trigger_alarm(1)
        rig.drain()
        assert rig.state is StreamState.ALARMED
        assert rig.resets_sent == 0
        assert rig.model.state.needs_reset

    def test_alarm_before_any_ok(self):
        rig = Rig(motion_program(5))
        rig.start()
        rig.fake.trigger_alarm(3)
        rig.drain()
        assert rig.of_type(AlarmAbort)[0].last_acked_line_no is None


class TestFaults:
    def test_connection_lost_faults_without_writing(self):
        rig = Rig(motion_program(40, length=20))
        rig.start()
        written = len(rig.fake.realtime_received)
        events = rig.streamer.connection_lost("device disconnected")
        assert rig.state is StreamState.FAULTED
        assert events == [Fault("connection lost: device disconnected")]
        assert len(rig.fake.realtime_received) == written
        assert not rig.streamer.is_active

    def test_connection_lost_after_finish_is_ignored(self):
        rig = Rig(program("G21"))
        rig.start()
        rig.process()
        rig.finish_motion()
        assert rig.streamer.connection_lost("gone") == []
        assert rig.state is StreamState.DONE

    def test_unexpected_welcome(self):
        rig = Rig(motion_program(10))
        rig.start()
        rig.fake.inject(WELCOME)
        rig.drain()
        assert rig.state is StreamState.FAULTED
        assert rig.of_type(Fault)[0].reason == "controller was reset; re-home before continuing"

    def test_unmatched_ok_faults_and_holds(self):
        rig = Rig(program("G21"))
        rig.start()
        rig.process()
        rig.do("pause")
        rig.settle_and_resume()
        rig.fake.inject("ok")
        rig.drain()
        assert rig.state is StreamState.FAULTED
        assert rig.fake.realtime_received[-1] == FEED_HOLD

    def test_unplug_during_send(self):
        rig = Rig(motion_program(40, length=20))
        rig.start()
        rig.fake.unplug()
        events = rig.streamer.handle(Ok())  # frees room, so the streamer tries to write
        assert rig.streamer.state is StreamState.FAULTED
        assert "connection lost" in [e for e in events if isinstance(e, Fault)][0].reason

    def test_unplug_on_stop(self):
        rig = Rig(motion_program(5))
        rig.start()
        rig.fake.unplug()
        events = rig.streamer.stop()
        assert isinstance(events[-1], Fault)
        assert rig.streamer.state is StreamState.FAULTED

    def test_responses_ignored_after_terminal_state(self):
        rig = Rig(motion_program(5))
        rig.start()
        rig.fake.trigger_alarm(9)
        rig.drain()
        assert rig.streamer.handle(Ok()) == []
        assert rig.streamer.handle(parse_line(WELCOME)) == []


STALE_HOLD0 = "<Hold:0|MPos:0.000,0.000,0.000>"


class TestFreshReportsForResume:
    def test_resume_refused_until_a_fresh_report_after_pause(self):
        # Pause, resume, then pause again quickly. The last report says Hold:0 from the
        # first pause, but it predates the second '!', so it must not allow a resume.
        rig = Rig(motion_program(40, length=20))
        rig.start()
        rig.do("pause")
        rig.polls(2)
        rig.do("resume")
        rig.step()  # moving again
        rig.do("pause")  # Hold:1
        assert rig.model.state.state == "Hold" and rig.model.state.substate == 0  # stale
        with pytest.raises(StreamRefused, match="no status report since the hold"):
            rig.streamer.resume()
        rig.poll()  # first report after '!': skipped
        assert not rig.streamer.can_resume
        rig.poll()  # fresh Hold:1
        with pytest.raises(StreamRefused, match="Hold:1"):
            rig.streamer.resume()
        rig.fake.complete_motion()
        rig.poll()
        assert rig.streamer.can_resume

    def test_stale_hold_after_operator_resume_does_not_raise_machine_hold(self):
        rig = Rig(motion_program(40, length=20))
        rig.start()
        rig.step()
        rig.do("pause")
        rig.fake.inject(STALE_HOLD0)  # in transit when '~' goes out (wire order)
        rig.settle_and_resume()
        rig.step()
        rig.polls(2)  # Run
        assert rig.of_type(MachineHold) == []
        assert rig.state is StreamState.RUNNING

    def test_stale_hold_ahead_of_stop_reply_does_not_reset_during_motion(self):
        # Wire order: the stale report arrives first, then the reply to stop's own '?'
        # (which GRBL prints before applying the hold, so it still says Run).
        rig = Rig(motion_program(40, length=20))
        rig.start()
        rig.step()
        rig.fake.inject(STALE_HOLD0)
        rig.do("stop")
        rig.poll()  # Hold:1
        assert rig.resets_sent == 0
        rig.fake.complete_motion()
        rig.polls(2)
        assert rig.resets_sent == 1
        assert rig.fake.state == "Idle"  # no ALARM:3


class TestControlBoxButtons:
    def test_pause_button_pauses_the_stream(self):
        rig = Rig(motion_program(40, length=20))
        rig.start()
        rig.step()
        rig.fake.press_pause()
        rig.polls(2)
        assert rig.state is StreamState.PAUSED
        assert len(rig.of_type(MachineHold)) == 1
        assert FEED_HOLD not in rig.fake.realtime_received  # the stream sent no hold
        sent = rig.streamer.lines_sent
        rig.process()
        assert rig.streamer.lines_sent == sent

    def test_resume_button_after_m0_continues_the_stream(self):
        rig = Rig(program("G1X1F500", "M0", "G1X2", "G1X3"))
        rig.start()
        rig.process()
        rig.polls(2)
        assert rig.state is StreamState.PAUSED
        rig.fake.press_resume()
        rig.step()  # G1X2 now processed: Run
        rig.polls(2)
        assert rig.state is StreamState.RUNNING
        assert len(rig.of_type(MachineResume)) == 1
        assert CYCLE_START not in rig.fake.realtime_received
        rig.process()
        rig.finish_motion()
        assert rig.state is StreamState.DONE

    def test_resume_button_feeds_more_lines(self):
        rig = Rig(motion_program(60, length=20))
        rig.start()
        rig.step()
        rig.do("pause")
        rig.process()  # buffer drains while held
        sent = rig.streamer.lines_sent
        rig.fake.complete_motion()
        rig.fake.press_resume()
        rig.polls(3)  # skip one after our '!', then two Run reports
        assert rig.state is StreamState.RUNNING
        assert rig.streamer.lines_sent > sent

    def test_resume_button_while_paused_on_error(self):
        rig = Rig(program("G1X1F500", "G99", "G1X2", "G1X3"))
        rig.fake.scripted_errors["G99"] = 20
        rig.start()
        rig.process()
        assert rig.state is StreamState.PAUSED_ON_ERROR
        rig.fake.complete_motion()
        rig.fake.press_resume()
        rig.polls(3)
        assert rig.state in (StreamState.RUNNING, StreamState.FINISHING)
        assert len(rig.of_type(MachineResume)) == 1

    def test_single_run_report_does_not_resume(self):
        rig = Rig(motion_program(40, length=20))
        rig.start()
        rig.do("pause")
        rig.polls(2)
        rig.fake.inject("<Run|MPos:0.000,0.000,0.000>")
        rig.drain()
        rig.poll()  # Hold:0 again
        assert rig.state is StreamState.PAUSED

    def test_resume_refusal_explains_machine_already_moving(self):
        rig = Rig(motion_program(40, length=20))
        rig.start()
        rig.step()
        rig.fake.press_pause()
        rig.fake.complete_motion()
        rig.polls(2)
        assert rig.state is StreamState.PAUSED
        rig.fake.press_resume()
        rig.poll()  # one Run report: not yet confirmed
        assert rig.state is StreamState.PAUSED
        with pytest.raises(StreamRefused, match="control box"):
            rig.streamer.resume()

    def test_stop_from_machine_hold(self):
        rig = Rig(program("G1X1F500", "M0", "G1X2"))
        rig.start()
        rig.process()
        rig.polls(2)
        assert rig.state is StreamState.PAUSED
        rig.do("stop")
        rig.polls(2)
        assert rig.state is StreamState.STOPPED
        (stopped,) = rig.of_type(Stopped)
        assert not stopped.forced
        assert rig.fake.state == "Idle"

    def test_reset_button_while_moving_aborts_with_alarm(self):
        rig = Rig(motion_program(40, length=20))
        rig.start()
        rig.step()
        rig.fake.press_reset()
        rig.drain()
        assert rig.state is StreamState.ALARMED
        assert rig.of_type(AlarmAbort)[0].code == 3

    def test_reset_button_while_held_faults_with_rehome(self):
        rig = Rig(motion_program(40, length=20))
        rig.start()
        rig.do("pause")  # Hold:0 at once: a reset now raises no alarm
        rig.fake.press_reset()
        rig.drain()
        assert rig.state is StreamState.FAULTED
        assert "re-home" in rig.of_type(Fault)[0].reason


class TestUnexpectedWelcome:
    @pytest.mark.parametrize("setup", ["running", "paused", "finishing", "stopping_hold"])
    def test_any_welcome_we_did_not_cause_faults(self, setup):
        rig = Rig(motion_program(5))
        rig.start()
        if setup == "paused":
            rig.do("pause")
        elif setup == "finishing":
            rig.process()
        elif setup == "stopping_hold":
            rig.step()
            rig.do("stop")
        rig.fake.inject(WELCOME)
        rig.drain()
        assert rig.state is StreamState.FAULTED
        assert rig.of_type(Fault)[-1].reason == "controller was reset; re-home before continuing"
        assert rig.of_type(Stopped) == []

    def test_welcome_after_our_reset_is_a_clean_stop(self):
        rig = Rig(motion_program(5))
        rig.start()
        rig.do("stop")
        rig.polls(2)
        assert rig.of_type(Stopped)[0].message.startswith("Stopped. Motion had stopped")


class TestProgramPauseDetection:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("M0", True),
            ("M00", True),
            ("G0Z5M0", True),
            ("M1", False),
            ("M03", False),
            ("M30", False),
            ("M5", False),
            ("G1X10", False),
        ],
    )
    def test_is_program_pause(self, text, expected):
        assert _is_program_pause(text) is expected

    def test_m0_ok_while_paused_means_resumed_even_without_run_reports(self):
        # Control box Resume, and the last moves finish before any Run report is seen.
        rig = Rig(program("G1X1F500", "M0", "G1X2"))
        rig.start()
        rig.process()
        rig.polls(2)
        assert rig.state is StreamState.PAUSED
        rig.fake.press_resume()  # M0's ok arrives now
        rig.drain()
        assert len(rig.of_type(MachineResume)) == 1
        assert rig.state is StreamState.RUNNING
        rig.process()
        rig.fake.complete_motion()
        rig.polls(2)
        assert rig.state is StreamState.DONE
