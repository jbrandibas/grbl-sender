import time

import pytest

from grbl_sender.core.protocol import FEED_HOLD, STATUS_QUERY, Status, parse_line
from grbl_sender.core.transport import Transport, TransportError
from grbl_sender.sim.fake_grbl import WELCOME
from grbl_sender.sim.threaded_fake import BackgroundError, ThreadedFakeGrbl


@pytest.fixture
def tf():
    with ThreadedFakeGrbl() as link:
        assert link.read_line(1) == WELCOME
        yield link


def status(link):
    link.write(STATUS_QUERY)
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        response = parse_line(link.read_line(1) or "")
        if isinstance(response, Status):
            return response
    raise TimeoutError


def wait_state(link, state, substate=None, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        s = status(link)
        if (s.state, s.substate) == (state, substate):
            return
        time.sleep(0.002)
    raise TimeoutError(f"never reached {state}:{substate}")


def test_is_a_transport():
    assert isinstance(ThreadedFakeGrbl(), Transport)


def test_read_line_blocks_until_timeout(tf):
    started = time.monotonic()
    assert tf.read_line(0.05) is None
    assert time.monotonic() - started >= 0.045


def test_lines_processed_in_background(tf):
    tf.write(b"G21\n")
    assert tf.read_line(1) == "ok"


def test_motion_settles_to_idle(tf):
    tf.write(b"G1X10F500\n")
    assert tf.read_line(1) == "ok"
    wait_state(tf, "Idle")


def test_feed_hold_decelerates_then_completes():
    with ThreadedFakeGrbl(decel_time=0.1, motion_settle_time=10) as tf:
        tf.read_line(1)
        tf.write(b"G1X10F500\n")
        assert tf.read_line(1) == "ok"
        tf.write(FEED_HOLD)
        assert (status(tf).state, status(tf).substate) == ("Hold", 1)
        wait_state(tf, "Hold", 0)


def test_locked_gives_safe_access(tf):
    with tf.locked() as fake:
        fake.trigger_alarm(9)
    assert tf.read_line(1) == "ALARM:9"


def test_unplug_raises_on_read(tf):
    with tf.locked() as fake:
        fake.unplug()
    with pytest.raises(TransportError):
        tf.read_line(0.1)


def test_background_error_surfaces():
    def boom():
        raise RuntimeError("step failed")

    tf = ThreadedFakeGrbl()
    tf.open()
    assert tf.read_line(1) == WELCOME
    with tf.locked() as fake:
        fake.step = boom
    tf.write(b"G21\n")
    with pytest.raises(BackgroundError):
        tf.read_line(1)
    with pytest.raises(BackgroundError):
        tf.close()


def test_close_stops_thread():
    tf = ThreadedFakeGrbl()
    tf.open()
    tf.close()
    assert tf._thread is None
    assert not tf.is_open
