"""Threaded wrapper that makes ``FakeGrbl`` behave like a live serial link.

``FakeGrbl`` is deterministic and does nothing until a test calls ``step()``. This wrapper
adds a background thread that does that work on a timer, so code that runs its own loop
(the streamer worker) can be tested end to end:

- ``read_line(timeout)`` really blocks, up to ``timeout``, like pyserial
- one line is processed every ``line_time`` seconds
- ``Hold:1`` becomes ``Hold:0`` after ``decel_time`` (raise it to prove Stop waits)
- ``Run``/``Jog`` become ``Idle`` once the RX buffer has been empty for
  ``motion_settle_time``

One lock guards every access to the wrapped fake, which is not thread-safe. Tests use
``with tf.locked() as fake:`` to inspect it or inject alarms without racing the thread.
An exception in the background thread is re-raised from the next ``read_line``/``write``
and from ``close()``, so it can never fail silently.
"""

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

from grbl_sender.core.transport import Transport
from grbl_sender.sim.fake_grbl import FakeGrbl


class BackgroundError(Exception):
    """The fake's background thread crashed."""


class ThreadedFakeGrbl(Transport):
    def __init__(
        self,
        fake: FakeGrbl | None = None,
        *,
        line_time: float = 0.001,
        decel_time: float = 0.005,
        motion_settle_time: float = 0.005,
        tick: float = 0.001,
    ) -> None:
        self.fake = fake or FakeGrbl()
        self.line_time = line_time
        self.decel_time = decel_time
        self.motion_settle_time = motion_settle_time
        self._tick = tick
        self._cond = threading.Condition()
        self._thread: threading.Thread | None = None
        self._running = False
        self._error: BaseException | None = None
        self._last_line_at = 0.0
        self._hold_started_at: float | None = None
        self._rx_empty_since: float | None = None

    # --- Transport -------------------------------------------------------------------

    def open(self) -> None:
        with self._cond:
            self.fake.open()
            self._last_line_at = time.monotonic()  # line_time applies from the start
            self._running = True
            self._cond.notify_all()
        self._thread = threading.Thread(target=self._run, name="fake-grbl", daemon=True)
        self._thread.start()

    def close(self) -> None:
        with self._cond:
            self.fake.close()
            self._running = False
            self._cond.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
        self._raise_background_error()

    @property
    def is_open(self) -> bool:
        with self._cond:
            return self.fake.is_open

    def write(self, data: bytes) -> None:
        with self._cond:
            self._raise_background_error()
            self.fake.write(data)
            self._cond.notify_all()

    def read_line(self, timeout: float) -> str | None:
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                self._raise_background_error()
                line = self.fake.read_line(0)
                if line is not None:
                    return line
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(remaining)

    # --- Test helpers ----------------------------------------------------------------

    @contextmanager
    def locked(self) -> Iterator[FakeGrbl]:
        with self._cond:
            yield self.fake
            self._cond.notify_all()

    def __enter__(self) -> "ThreadedFakeGrbl":
        self.open()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- Background thread -----------------------------------------------------------

    def _run(self) -> None:
        try:
            with self._cond:
                while self._running:
                    if self.fake.is_open:
                        self._advance(time.monotonic())
                    self._cond.notify_all()
                    self._cond.wait(self._tick)
        except BaseException as exc:  # surfaced to the test thread
            with self._cond:
                self._error = exc
                self._running = False
                self._cond.notify_all()

    def _advance(self, now: float) -> None:
        fake = self.fake
        # Process every line that is due. Thread waits on Windows last ~15 ms however
        # short the timeout, so one line per wake-up would make line_time meaningless.
        while now - self._last_line_at >= self.line_time:
            if not fake.step():
                self._last_line_at = now
                break
            self._last_line_at += self.line_time

        if fake.state == "Hold" and fake.substate == 1:
            if self._hold_started_at is None:
                self._hold_started_at = now
            elif now - self._hold_started_at >= self.decel_time:
                fake.complete_motion()
        else:
            self._hold_started_at = None

        if fake.state in ("Run", "Jog") and fake.rx_bytes_used == 0:
            if self._rx_empty_since is None:
                self._rx_empty_since = now
            elif now - self._rx_empty_since >= self.motion_settle_time:
                fake.complete_motion()
        else:
            self._rx_empty_since = None

    def _raise_background_error(self) -> None:
        if self._error is not None:
            raise BackgroundError("fake GRBL background thread failed") from self._error
