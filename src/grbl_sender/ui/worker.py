"""Runs the GRBL ``Session`` on its own thread (CLAUDE.md rule 2).

``SessionWorker`` lives in a ``QThread`` and is the only code that touches the session or
the transport. A zero-interval ``QTimer`` calls ``Session.step``, which blocks for at most
``read_timeout`` waiting for a line, so queued commands from the UI get a turn between
steps.

``SessionController`` lives in the UI thread. The UI calls its methods, which emit
signals. Those signals cross to the worker as queued connections, so the UI never waits
on serial I/O. Events come back through ``SessionController.event`` as
``(SessionEvent, wall-clock time)``. The time is taken on the worker thread, as soon as
the line is read, so log timestamps don't include UI delays.
"""

import logging
import time
from collections.abc import Callable

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal, Slot

from grbl_sender.core.session import (
    DEFAULT_POLL_INTERVAL,
    ConnectFailed,
    Disconnected,
    Refused,
    Session,
    SessionEvent,
    SessionState,
)
from grbl_sender.core.transport import Transport

log = logging.getLogger(__name__)

TransportFactory = Callable[[str], Transport]
DEFAULT_READ_TIMEOUT = 0.01
_SHUTDOWN_WAIT_MS = 3000


class SessionWorker(QObject):
    event = Signal(object, float)

    def __init__(
        self, transport_factory: TransportFactory, read_timeout: float = DEFAULT_READ_TIMEOUT
    ) -> None:
        super().__init__()
        self._factory = transport_factory
        self._read_timeout = read_timeout
        self._poll_interval = DEFAULT_POLL_INTERVAL
        self._session: Session | None = None
        self._timer: QTimer | None = None

    @Slot(str)
    def open_port(self, port: str) -> None:
        if self._session is not None and self._session.state is not SessionState.DISCONNECTED:
            return
        try:
            transport = self._factory(port)
        except Exception as exc:  # a factory problem must not kill the worker thread
            self._emit([ConnectFailed(f"could not create the connection: {exc}")])
            return
        self._session = Session(transport, poll_interval=self._poll_interval)
        self._run(self._session.connect)

    @Slot()
    def close_port(self) -> None:
        if self._session is not None:
            self._run(self._session.disconnect)

    @Slot(str)
    def send_line(self, text: str) -> None:
        if self._session is None:
            self._emit([Refused(text.strip(), "not connected")])
            return
        self._run(lambda: self._session.send_line(text))

    @Slot(object)
    def send_realtime(self, data: bytes) -> None:
        if self._session is None:
            self._emit([Refused(repr(data), "not connected")])
            return
        self._run(lambda: self._session.send_realtime(data))

    @Slot(float)
    def set_poll_interval(self, seconds: float) -> None:
        self._poll_interval = seconds
        if self._session is not None:
            self._session.set_poll_interval(seconds)

    @Slot()
    def shutdown(self) -> None:
        """Close the port and stop the loop. Called (blocking) when the app closes."""
        if self._session is not None and self._session.state is not SessionState.DISCONNECTED:
            self._session.disconnect("application closed")
        if self._timer is not None:
            self._timer.stop()

    def _tick(self) -> None:
        if self._session is not None:
            self._run(lambda: self._session.step(self._read_timeout))

    def _run(self, call: Callable[[], list[SessionEvent]]) -> None:
        """Run one session call, forward its events, and start or stop the loop."""
        try:
            events = call()
        except Exception as exc:  # a bug, not a lost link; the session handles those
            log.exception("session call failed")
            events = self._abandon(exc)
        self._emit(events)
        self._update_timer()

    def _abandon(self, exc: Exception) -> list[SessionEvent]:
        """Close the link after an unexpected error, so the app never keeps a session in
        a state nobody understands."""
        session = self._session
        if session is not None and session.state is not SessionState.DISCONNECTED:
            try:
                session.disconnect()
            except Exception:
                log.exception("disconnect after an internal error also failed")
        return [Disconnected(f"internal error ({exc!r}); connection closed", expected=False)]

    def _update_timer(self) -> None:
        running = self._session is not None and self._session.state is not (
            SessionState.DISCONNECTED
        )
        if running and self._timer is None:
            self._timer = QTimer(self)  # created here, so it belongs to the worker thread
            self._timer.setInterval(0)
            self._timer.timeout.connect(self._tick)
        if self._timer is not None:
            if running and not self._timer.isActive():
                self._timer.start()
            elif not running:
                self._timer.stop()

    def _emit(self, events: list[SessionEvent]) -> None:
        now = time.time()
        for event in events:
            self.event.emit(event, now)


class SessionController(QObject):
    """The UI thread's handle on the worker. Every call is a queued signal."""

    event = Signal(object, float)
    _open = Signal(str)
    _close = Signal()
    _line = Signal(str)
    _realtime = Signal(object)
    _poll_interval = Signal(float)
    _shutdown = Signal()

    def __init__(
        self,
        transport_factory: TransportFactory,
        parent: QObject | None = None,
        *,
        read_timeout: float = DEFAULT_READ_TIMEOUT,
    ) -> None:
        super().__init__(parent)
        self._thread = QThread()
        self._thread.setObjectName("grbl-session")
        self._worker = SessionWorker(transport_factory, read_timeout)
        self._worker.moveToThread(self._thread)

        self._open.connect(self._worker.open_port)
        self._close.connect(self._worker.close_port)
        self._line.connect(self._worker.send_line)
        self._realtime.connect(self._worker.send_realtime)
        self._poll_interval.connect(self._worker.set_poll_interval)
        self._shutdown.connect(self._worker.shutdown, Qt.ConnectionType.BlockingQueuedConnection)
        self._worker.event.connect(self.event)
        self._thread.start()

    def open(self, port: str) -> None:
        self._open.emit(port)

    def close(self) -> None:
        self._close.emit()

    def send_line(self, text: str) -> None:
        self._line.emit(text)

    def send_realtime(self, data: bytes) -> None:
        self._realtime.emit(data)

    def set_poll_interval(self, seconds: float) -> None:
        self._poll_interval.emit(seconds)

    @property
    def is_running(self) -> bool:
        return self._thread.isRunning()

    def shutdown(self) -> None:
        """Close the port, then stop the thread. Blocks until both are done."""
        if not self._thread.isRunning():
            return
        self._shutdown.emit()
        self._thread.quit()
        if not self._thread.wait(_SHUTDOWN_WAIT_MS):
            log.error("session thread did not stop within %d ms", _SHUTDOWN_WAIT_MS)
