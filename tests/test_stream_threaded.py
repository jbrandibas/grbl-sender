"""End-to-end streams: worker loop on its own thread, fake GRBL on another.

These prove the pieces work together under real concurrency. Exact byte-count and
state-sequence checks live in test_streamer.py, where timing can't affect them.
"""

from contextlib import contextmanager

import pytest

from grbl_sender.core.gcode import CleanLine
from grbl_sender.core.protocol import CYCLE_START, FEED_HOLD, SOFT_RESET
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
)
from grbl_sender.sim.threaded_fake import ThreadedFakeGrbl
from tests.stream_worker import StreamWorker


def motion_program(n):
    return [CleanLine(i + 1, f"G1X{i}Y{i % 7}F1000") for i in range(n)]


@contextmanager
def running(lines, *, tf_kw=None, **streamer_kw):
    tf = ThreadedFakeGrbl(**(tf_kw or {}))
    tf.open()
    worker = StreamWorker(tf, Streamer(tf, lines, **streamer_kw))
    worker.start_thread()
    try:
        worker.wait_until(lambda: worker.machine.state == "Idle")
        yield worker, tf
    finally:
        worker.join()
        tf.close()


def is_(kind):
    return lambda event: isinstance(event, kind)


def test_full_program_streams_to_done():
    lines = motion_program(300)
    with running(lines) as (worker, tf):
        worker.send("start")
        worker.wait_for(is_(Finished))
        with tf.locked() as fake:
            assert fake.received_lines == [line.text for line in lines]
            assert fake.max_rx_bytes_used <= 127
        assert worker.streamer.lines_acked == 300


def test_start_refused_while_moving():
    with running(motion_program(5), tf_kw={"motion_settle_time": 10}) as (worker, tf):
        tf.write(b"G1X100F100\n")
        worker.wait_until(lambda: worker.machine.state == "Run")
        worker.send("start")
        assert isinstance(worker.wait_for(is_(StreamRefused)), StreamRefused)


def test_pause_and_resume():
    with running(motion_program(300), tf_kw={"line_time": 0.002}) as (worker, tf):
        worker.send("start")
        worker.wait_for(lambda e: isinstance(e, Progress) and e.lines_acked >= 20)
        worker.send("pause")
        worker.wait_until(lambda: worker.streamer.can_resume)
        acked = worker.streamer.lines_acked
        worker.wait_until(lambda: worker.streamer.bytes_in_flight == 0)
        assert worker.streamer.lines_sent == worker.streamer.lines_acked >= acked
        worker.send("resume")
        worker.wait_for(is_(Finished))


def test_stop_waits_for_slow_deceleration():
    tf_kw = {"line_time": 0.005, "decel_time": 0.3, "motion_settle_time": 10}
    with running(motion_program(300), tf_kw=tf_kw) as (worker, tf):
        worker.send("start")
        worker.wait_for(lambda e: isinstance(e, Progress) and e.lines_acked >= 5)
        worker.send("stop")
        worker.wait_until(lambda: worker.machine.substate == 1)
        with tf.locked() as fake:
            assert SOFT_RESET not in fake.realtime_received  # still decelerating
        stopped = worker.wait_for(is_(Stopped))
        assert not stopped.forced
        assert stopped.alarm_code is None
        assert worker.streamer.state is StreamState.STOPPED
        worker.wait_until(lambda: worker.machine.state == "Idle")
        assert worker.machine.last_alarm_code is None  # no ALARM:3


def test_stop_forces_reset_when_hold_never_completes():
    tf_kw = {"line_time": 0.005, "decel_time": 60, "motion_settle_time": 10}
    with running(motion_program(100), tf_kw=tf_kw, hold_timeout=0.3) as (worker, tf):
        worker.send("start")
        worker.wait_for(lambda e: isinstance(e, Progress) and e.lines_acked >= 5)
        worker.send("stop")
        stopped = worker.wait_for(is_(Stopped))
        assert stopped.forced
        assert stopped.alarm_code == 3  # reset during motion: position lost, re-home


def test_alarm_mid_stream_aborts():
    with running(motion_program(300), tf_kw={"line_time": 0.002}) as (worker, tf):
        worker.send("start")
        worker.wait_for(lambda e: isinstance(e, Progress) and e.lines_acked >= 10)
        with tf.locked() as fake:
            fake.trigger_alarm(9)
        abort = worker.wait_for(is_(AlarmAbort))
        assert abort.code == 9
        assert worker.streamer.bytes_in_flight == 0
        worker.wait_until(lambda: worker.machine.state == "Alarm")


def test_error_mid_stream_pauses_with_line_number():
    lines = motion_program(200)
    with running(lines, tf_kw={"line_time": 0.002}) as (worker, tf):
        with tf.locked() as fake:
            fake.scripted_errors[lines[49].text] = 33
        worker.send("start")
        error = worker.wait_for(is_(LineError))
        assert (error.line_no, error.code) == (50, 33)
        worker.wait_until(lambda: worker.streamer.state is StreamState.PAUSED_ON_ERROR)
        worker.wait_until(lambda: worker.streamer.can_resume)
        worker.send("resume")
        worker.wait_for(is_(Finished))


@pytest.mark.parametrize("repeat", range(3))
def test_stop_right_after_start(repeat):
    with running(motion_program(100)) as (worker, tf):
        worker.send("start")
        worker.send("stop")
        stopped = worker.wait_for(is_(Stopped))
        assert (stopped.forced, stopped.alarm_code) == (False, None)
        with tf.locked() as fake:
            sent = fake.realtime_received
            assert sent.index(FEED_HOLD) < sent.index(SOFT_RESET)
            assert sent.count(SOFT_RESET) == 1


def test_resume_too_early_is_refused_then_works():
    tf_kw = {"line_time": 0.005, "decel_time": 0.3, "motion_settle_time": 0.05}
    with running(motion_program(100), tf_kw=tf_kw) as (worker, tf):
        worker.send("start")
        worker.wait_for(lambda e: isinstance(e, Progress) and e.lines_acked >= 5)
        worker.send("pause")
        worker.wait_until(lambda: worker.machine.substate == 1)
        worker.send("resume")
        # Refused either as "no fresh report yet" or "still stopping (Hold:1)", by timing.
        worker.wait_for(is_(StreamRefused))
        assert worker.streamer.state is StreamState.PAUSED
        with tf.locked() as fake:
            assert CYCLE_START not in fake.realtime_received
        worker.wait_until(lambda: worker.streamer.can_resume)
        worker.send("resume")
        worker.wait_for(is_(Finished))


def test_program_pause_in_file_can_be_resumed():
    lines = [CleanLine(1, "G1X1F500"), CleanLine(2, "M0"), *motion_program(20)[1:]]
    lines = [CleanLine(i + 1, line.text) for i, line in enumerate(lines)]
    with running(lines) as (worker, tf):
        worker.send("start")
        worker.wait_for(is_(MachineHold))
        assert worker.streamer.state is StreamState.PAUSED
        worker.send("resume")
        worker.wait_for(is_(Finished))


def test_unplug_mid_stream_faults_the_stream():
    with running(motion_program(300), tf_kw={"line_time": 0.002}) as (worker, tf):
        worker.send("start")
        worker.wait_for(lambda e: isinstance(e, Progress) and e.lines_acked >= 10)
        with tf.locked() as fake:
            fake.unplug()
        fault = worker.wait_for(is_(Fault))
        assert "connection lost" in fault.reason
        assert worker.streamer.state is StreamState.FAULTED


def test_resume_button_after_m0_continues_the_stream():
    lines = [CleanLine(1, "G1X1F500"), CleanLine(2, "M0"), *motion_program(30)[2:]]
    with running(lines) as (worker, tf):
        worker.send("start")
        worker.wait_for(is_(MachineHold))
        with tf.locked() as fake:
            fake.press_resume()
        worker.wait_for(is_(MachineResume))
        worker.wait_for(is_(Finished))
        with tf.locked() as fake:
            assert CYCLE_START not in fake.realtime_received
