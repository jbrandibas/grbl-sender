"""Test-side worker loop: the role the QThread worker will play in the app.

It owns the streamer and the machine model and is the only thread that touches them or
the transport. Other threads send commands through a queue (as the UI will through Qt
signals) and receive events through another queue. It polls ``?`` like the app's status
poller, at a faster rate so tests finish quickly.

This stays a test helper until the connection slice builds the real worker
(DECISIONS.md, 2026-12-01).
"""

import queue
import threading
import time
from collections.abc import Callable

from grbl_sender.core.machine import MachineModel, MachineState
from grbl_sender.core.protocol import STATUS_QUERY, parse_line
from grbl_sender.core.streamer import Streamer, StreamEvent, StreamRefused
from grbl_sender.core.transport import Transport, TransportError


class StreamWorker:
    def __init__(
        self,
        transport: Transport,
        streamer: Streamer,
        *,
        poll_interval: float = 0.02,
        read_timeout: float = 0.002,
    ) -> None:
        self.transport = transport
        self.streamer = streamer
        self.model = MachineModel()
        self.poll_interval = poll_interval
        self.read_timeout = read_timeout
        self.events: list[StreamEvent | Exception] = []
        self._commands: queue.Queue[str] = queue.Queue()
        self._events: queue.Queue[StreamEvent | Exception] = queue.Queue()
        self._machine = MachineState()
        self._stop = threading.Event()
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, name="stream-worker", daemon=True)

    # --- Called from the test thread ----------------------------------------------------

    def start_thread(self) -> None:
        self._thread.start()

    def send(self, command: str) -> None:
        """Queue ``start``, ``pause``, ``resume`` or ``stop`` for the worker to run."""
        self._commands.put(command)

    @property
    def machine(self) -> MachineState:
        return self._machine  # immutable snapshot: safe to read from any thread

    def wait_for(self, match: Callable[[StreamEvent | Exception], bool], timeout: float = 5.0):
        """Return the first event (already seen or new) that ``match`` accepts."""
        deadline = time.monotonic() + timeout
        for event in self.events:
            if match(event):
                return event
        while True:
            self._raise_error()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"no matching event; saw {self.events!r}")
            try:
                event = self._events.get(timeout=min(remaining, 0.05))
            except queue.Empty:
                continue
            self.events.append(event)
            if match(event):
                return event

    def wait_until(self, predicate: Callable[[], bool], timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while not predicate():
            self._raise_error()
            if time.monotonic() > deadline:
                raise TimeoutError("condition not met")
            time.sleep(0.002)

    def join(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._thread.join(timeout)
        if self._thread.is_alive():
            raise TimeoutError("worker did not stop")
        self._raise_error()

    # --- Worker thread ------------------------------------------------------------------

    def _run(self) -> None:
        try:
            next_poll = 0.0
            while not self._stop.is_set():
                self._run_commands()
                now = time.monotonic()
                if now >= next_poll:
                    self.transport.write(STATUS_QUERY)
                    next_poll = now + self.poll_interval
                line = self.transport.read_line(self.read_timeout)
                if line is not None:
                    response = parse_line(line)
                    self._machine = self.model.apply(response)
                    self._emit(self.streamer.handle(response))
                self._emit(self.streamer.tick())
        except TransportError as exc:
            # As the real worker must: tell the streamer, then stop using the link.
            self._emit(self.streamer.connection_lost(str(exc)))
        except BaseException as exc:  # surfaced to the test thread
            self._error = exc

    def _run_commands(self) -> None:
        while True:
            try:
                command = self._commands.get_nowait()
            except queue.Empty:
                return
            try:
                if command in ("start", "resume"):
                    self._emit(getattr(self.streamer, command)(self._machine))
                else:
                    self._emit(getattr(self.streamer, command)())
            except StreamRefused as exc:  # goes to the test as an event
                self._events.put(exc)

    def _emit(self, events: list[StreamEvent]) -> None:
        for event in events:
            self._events.put(event)

    def _raise_error(self) -> None:
        if self._error is not None:
            raise RuntimeError("stream worker crashed") from self._error
