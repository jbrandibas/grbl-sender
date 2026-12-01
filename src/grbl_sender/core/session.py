"""One connection to GRBL: open, wait for the welcome line, poll status, run the console.

``Session`` is single-threaded and non-blocking, like ``Streamer``. The UI's worker thread
owns it and calls:

- ``connect()`` once, then ``step()`` in a loop. ``step`` sends the ``?`` poll when it is
  due, reads whatever GRBL sent, and checks the timeouts.
- ``send_line()`` for console input, ``send_realtime()`` for real-time bytes, and
  ``disconnect()``.

Every call returns a list of events for the worker to pass to the UI. Nothing here
raises on a lost link: a ``TransportError`` closes the session and becomes
``Disconnected``.

Console lines use character counting, like the streamer. A line is written only when it
fits in GRBL's RX buffer alongside every console line still waiting for its reply.
Otherwise it waits in a local queue. Each ``ok`` or ``error`` is matched to the oldest
line in flight. A controller reset (welcome line, alarm, or our own soft reset) flushes
GRBL's buffer, so the count and the queue are cleared then too.

Safety (spec, "Safety rules"; CLAUDE.md rule 6): console lines are refused unless the
state is known and allows them. See ``console_refusal``.
"""

import time
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from enum import Enum, auto

from grbl_sender.core.gcode import GCodeError, clean_line
from grbl_sender.core.machine import Action, MachineModel, MachineState, allowed_actions
from grbl_sender.core.protocol import (
    CYCLE_START,
    FEED_HOLD,
    JOG_CANCEL,
    SOFT_RESET,
    STATUS_QUERY,
    Alarm,
    Error,
    Ok,
    Response,
    Welcome,
    is_realtime_byte,
    parse_line,
)
from grbl_sender.core.streamer import DEFAULT_RX_BUFFER_SIZE
from grbl_sender.core.transport import Transport, TransportError

DEFAULT_POLL_INTERVAL = 0.2  # spec: poll with ? every 200 ms
FAST_POLL_INTERVAL = 0.1  # for the air tests that watch hold substates change
POLL_INTERVALS = (DEFAULT_POLL_INTERVAL, FAST_POLL_INTERVAL)
DEFAULT_WELCOME_TIMEOUT = 5.0  # spec: board resets on connect; give up after 5 s
DEFAULT_RESET_TIMEOUT = 5.0
MAX_LINES_PER_STEP = 50  # read at most this many lines per step, so commands get a turn
BUILD_INFO_QUERY = "$I"  # sent after every welcome line: full version and buffer size

# G-code (not $ commands) is accepted in these states. Alarm and Jog lock G-code out in
# GRBL itself (error:9); Door, Home and Sleep are not states to queue moves in.
_GCODE_STATES = frozenset({"Idle", "Run", "Hold", "Check"})
_PROGRAM_DELIMITER = "%"  # sent as-is for HARDWARE-CHECKS #18; the cleaner would drop it

REALTIME_NAMES: dict[bytes, str] = {
    STATUS_QUERY: "status query",
    FEED_HOLD: "feed hold",
    CYCLE_START: "cycle start",
    SOFT_RESET: "soft reset",
    JOG_CANCEL: "jog cancel",
}


class SessionState(Enum):
    DISCONNECTED = auto()
    CONNECTING = auto()  # port open, waiting for the welcome line
    CONNECTED = auto()


# --- Events ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Connected:
    version: str
    welcome: str


@dataclass(frozen=True, slots=True)
class ConnectFailed:
    reason: str


@dataclass(frozen=True, slots=True)
class Disconnected:
    reason: str
    expected: bool  # True when the operator asked; False when the link was lost


@dataclass(frozen=True, slots=True)
class LineSent:
    text: str  # without the line ending


@dataclass(frozen=True, slots=True)
class LineQueued:
    """A console line is waiting for room in GRBL's RX buffer."""

    text: str
    waiting: int  # lines in the local queue, including this one


@dataclass(frozen=True, slots=True)
class RealtimeSent:
    data: bytes


@dataclass(frozen=True, slots=True)
class Received:
    raw: str
    response: Response
    reply_to: str | None = None  # the console line an ok/error answers


@dataclass(frozen=True, slots=True)
class UnmatchedReply:
    """An ok or error arrived with no console line waiting for one."""

    raw: str


@dataclass(frozen=True, slots=True)
class MachineChanged:
    machine: MachineState


@dataclass(frozen=True, slots=True)
class Refused:
    text: str
    reason: str


@dataclass(frozen=True, slots=True)
class Notice:
    message: str


SessionEvent = (
    Connected
    | ConnectFailed
    | Disconnected
    | LineSent
    | LineQueued
    | RealtimeSent
    | Received
    | UnmatchedReply
    | MachineChanged
    | Refused
    | Notice
)


# --- Console helpers (pure) -----------------------------------------------------------


class ConsoleInputError(ValueError):
    """Console input that cannot be sent."""


def prepare_console_line(text: str) -> str:
    """Clean console input the same way as file lines.

    Returns ``""`` for nothing to send. A lone ``%`` is kept (HARDWARE-CHECKS #18).
    Raises ConsoleInputError for real-time or control characters inside a line.
    """
    stripped = text.strip()
    if stripped == _PROGRAM_DELIMITER:
        return stripped
    try:
        return clean_line(stripped)
    except GCodeError as exc:
        raise ConsoleInputError(exc.reason) from None


def lone_realtime_command(text: str) -> bytes | None:
    """``?``, ``!`` or ``~`` typed on their own mean the real-time command."""
    stripped = text.strip()
    data = stripped.encode("ascii", errors="ignore")
    return data if data in (STATUS_QUERY, FEED_HOLD, CYCLE_START) else None


def is_unlock_command(text: str) -> bool:
    """True if console input is ``$X``. The UI confirms it first, like the Unlock button."""
    try:
        return prepare_console_line(text) == "$X"
    except ConsoleInputError:
        return False


def console_action(line: str) -> Action | None:
    """The safety action a cleaned console line needs, if it maps to one."""
    if line == "$H":
        return Action.HOME
    if line == "$X":
        return Action.UNLOCK
    if line.startswith("$J="):
        return Action.JOG
    return None


def console_refusal(line: str, machine: MachineState) -> str | None:
    """Why a cleaned console line may not be sent in this state, or None if it may.

    - Nothing is sent until a status report shows the state (after connect or reset).
    - ``$H``, ``$X`` and ``$J=`` follow ``allowed_actions``, like their buttons will.
    - Other ``$`` commands pass through. GRBL answers ``error:8`` itself when it needs
      Idle, and settings writes work in Alarm (HARDWARE-CHECKS #17).
    - G-code is allowed in Idle, Run, Hold and Check only.
    - A lone ``%`` is allowed whenever the state is known.
    """
    state = machine.state
    if state is None:
        return "machine state unknown; wait for the first status report"
    if machine.needs_reset:
        return "GRBL is locked after a limit alarm; only a soft reset clears it"
    action = console_action(line)
    if action is not None:
        if action in allowed_actions(machine):
            return None
        return f"{line[:2]} is not allowed while the machine is in {state}"
    if line.startswith("$") or line == _PROGRAM_DELIMITER:
        return None
    if state not in _GCODE_STATES:
        return f"G-code is not allowed while the machine is in {state}"
    return None


def parse_realtime_burst(text: str) -> bytes:
    """Parse the burst field into bytes sent in one write.

    Accepts ``?``, ``!``, ``~`` characters and hex bytes (``0x18``, ``0x85``), separated
    by spaces or run together: ``!?``, ``! ?``, ``0x85 ?``. Every byte must be a
    real-time command, so nothing in a burst can enter GRBL's RX buffer.
    """
    data = bytearray()
    for token in text.split():
        if token.lower().startswith("0x"):
            try:
                value = int(token, 16)
            except ValueError:
                raise ConsoleInputError(f"{token!r} is not a hex byte") from None
            if not 0 <= value <= 0xFF:
                raise ConsoleInputError(f"{token!r} is not a single byte")
            data.append(value)
        else:
            data += token.encode("ascii", errors="replace")
    if not data:
        raise ConsoleInputError("nothing to send")
    for byte in data:
        if not is_realtime_byte(byte):
            raise ConsoleInputError(
                f"{bytes([byte])!r} is not a real-time command; use the console for lines"
            )
    return bytes(data)


def describe_realtime(data: bytes) -> str:
    """``b"!?"`` -> ``"! ? (feed hold, status query)"``, for the log."""
    shown = " ".join(_show_byte(b) for b in data)
    names = ", ".join(REALTIME_NAMES.get(bytes([b]), "override") for b in data)
    return f"{shown} ({names})"


def _show_byte(byte: int) -> str:
    return chr(byte) if 0x21 <= byte <= 0x7E else f"0x{byte:02X}"


# --- Session --------------------------------------------------------------------------


@dataclass(slots=True)
class _InFlight:
    text: str
    size: int  # bytes in GRBL's RX buffer, including the newline


class Session:
    def __init__(
        self,
        transport: Transport,
        *,
        clock: Callable[[], float] = time.monotonic,
        rx_buffer_size: int = DEFAULT_RX_BUFFER_SIZE,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        welcome_timeout: float = DEFAULT_WELCOME_TIMEOUT,
        reset_timeout: float = DEFAULT_RESET_TIMEOUT,
    ) -> None:
        self._transport = transport
        self._clock = clock
        self.rx_buffer_size = rx_buffer_size
        self._poll_interval = poll_interval
        self._welcome_timeout = welcome_timeout
        self._reset_timeout = reset_timeout
        self._state = SessionState.DISCONNECTED
        self._model = MachineModel()
        self._in_flight: deque[_InFlight] = deque()
        self._queue: deque[str] = deque()
        self._welcome_deadline = 0.0
        self._next_poll = 0.0
        self._reset_deadline: float | None = None  # set while our soft reset is pending

    # --- Read-only views ---------------------------------------------------------------

    @property
    def state(self) -> SessionState:
        return self._state

    @property
    def machine(self) -> MachineState:
        return self._model.state

    @property
    def poll_interval(self) -> float:
        return self._poll_interval

    @property
    def bytes_in_flight(self) -> int:
        return sum(item.size for item in self._in_flight)

    @property
    def queued_lines(self) -> int:
        return len(self._queue)

    # --- Commands ----------------------------------------------------------------------

    def connect(self) -> list[SessionEvent]:
        if self._state is not SessionState.DISCONNECTED:
            return []
        try:
            self._transport.open()
        except TransportError as exc:
            return [ConnectFailed(str(exc))]
        self._state = SessionState.CONNECTING
        self._welcome_deadline = self._clock() + self._welcome_timeout
        return []

    def disconnect(self, reason: str = "disconnected") -> list[SessionEvent]:
        if self._state is SessionState.DISCONNECTED:
            return []
        self._close()
        return [Disconnected(reason, expected=True)]

    def set_poll_interval(self, seconds: float) -> None:
        if seconds not in POLL_INTERVALS:
            raise ValueError(f"poll interval must be one of {POLL_INTERVALS}")
        self._poll_interval = seconds
        self._next_poll = min(self._next_poll, self._clock() + seconds)

    def send_line(self, text: str) -> list[SessionEvent]:
        """Send one console line, or say why not. Never raises."""
        if (realtime := lone_realtime_command(text)) is not None:
            return self.send_realtime(realtime)
        try:
            line = prepare_console_line(text)
        except ConsoleInputError as exc:
            return [Refused(text.strip(), str(exc))]
        if not line:
            return []
        if reason := self._line_refusal(line):
            return [Refused(line, reason)]
        self._queue.append(line)
        events = self._pump()
        if self._queue and self._queue[-1] == line:
            events.append(LineQueued(line, len(self._queue)))
        return events

    def send_realtime(self, data: bytes) -> list[SessionEvent]:
        """Send real-time bytes in one write. They are never counted (rule 5)."""
        shown = describe_realtime(data) if data else ""
        if self._state is not SessionState.CONNECTED:
            return [Refused(shown, "not connected")]
        if not data or not all(is_realtime_byte(b) for b in data):
            return [Refused(shown or repr(data), "not a real-time command")]
        events = self._write(data, [RealtimeSent(data)])
        if SOFT_RESET in data and self._state is SessionState.CONNECTED:
            events += self._expect_reset()
        return events

    # --- The loop ----------------------------------------------------------------------

    def step(self, read_timeout: float = 0.0) -> list[SessionEvent]:
        """Poll if due, read what GRBL sent, check timeouts. Call this in a loop."""
        if self._state is SessionState.DISCONNECTED:
            return []
        events: list[SessionEvent] = []
        try:
            self._poll_if_due()
            line = self._transport.read_line(read_timeout)
            count = 0
            while line is not None:
                events += self._handle(line)
                count += 1
                if self._state is SessionState.DISCONNECTED or count >= MAX_LINES_PER_STEP:
                    break
                line = self._transport.read_line(0)
        except TransportError as exc:
            return events + self._lost(str(exc))
        return events + self._check_timeouts()

    # --- Internals ---------------------------------------------------------------------

    def _line_refusal(self, line: str) -> str | None:
        if self._state is SessionState.CONNECTING:
            return "still connecting; waiting for GRBL's welcome line"
        if self._state is not SessionState.CONNECTED:
            return "not connected"
        if self._reset_deadline is not None:
            return "waiting for GRBL to finish a soft reset"
        if len(line) + 1 > self.rx_buffer_size:
            return f"is {len(line)} characters; GRBL's buffer holds {self.rx_buffer_size - 1}"
        return console_refusal(line, self.machine)

    def _poll_if_due(self) -> None:
        if self._state is not SessionState.CONNECTED:
            return
        now = self._clock()
        if now >= self._next_poll:
            self._transport.write(STATUS_QUERY)
            self._next_poll = now + self._poll_interval

    def _handle(self, raw: str) -> list[SessionEvent]:
        response = parse_line(raw)
        events: list[SessionEvent] = []
        before = self._model.state
        after = self._model.apply(response)

        match response:
            case Welcome():
                events.append(Received(raw, response))
                events += self._on_welcome(response)
            case Ok() | Error():
                if self._in_flight:
                    events.append(Received(raw, response, self._in_flight.popleft().text))
                else:
                    events += [Received(raw, response), UnmatchedReply(raw)]
            case Alarm():
                events.append(Received(raw, response))
                events += self._flush_console("alarm")
            case _:
                events.append(Received(raw, response))

        if after != before:
            events.append(MachineChanged(after))
        if self._state is SessionState.CONNECTED:
            events += self._pump()
        return events

    def _on_welcome(self, welcome: Welcome) -> list[SessionEvent]:
        events: list[SessionEvent] = []
        if self._state is SessionState.CONNECTING:
            self._state = SessionState.CONNECTED
            events.append(Connected(welcome.version, welcome.raw))
        else:
            ours = self._reset_deadline is not None
            if not ours:
                events.append(Notice("GRBL reset (welcome line received unexpectedly)"))
            events += self._flush_console("reset")
        self._reset_deadline = None
        self._next_poll = self._clock()  # learn the new state straight away
        self._queue.append(BUILD_INFO_QUERY)
        return events

    def _expect_reset(self) -> list[SessionEvent]:
        """We sent 0x18: GRBL flushes its RX buffer, so drop our count and queue now."""
        events = self._flush_console("soft reset")
        self._reset_deadline = self._clock() + self._reset_timeout
        return events

    def _flush_console(self, cause: str) -> list[SessionEvent]:
        lost = len(self._in_flight) + len(self._queue)
        self._in_flight.clear()
        self._queue.clear()
        if not lost:
            return []
        return [Notice(f"{lost} console line(s) dropped by the {cause}; they got no reply")]

    def _pump(self) -> list[SessionEvent]:
        """Write queued lines while they fit in GRBL's RX buffer."""
        events: list[SessionEvent] = []
        while self._queue and self._state is SessionState.CONNECTED:
            line = self._queue[0]
            size = len(line) + 1
            if self.bytes_in_flight + size > self.rx_buffer_size:
                break
            self._queue.popleft()
            self._in_flight.append(_InFlight(line, size))
            events += self._write(line.encode("ascii") + b"\n", [LineSent(line)])
        return events

    def _write(self, data: bytes, events: list[SessionEvent]) -> list[SessionEvent]:
        try:
            self._transport.write(data)
        except TransportError as exc:
            return self._lost(str(exc))
        return events

    def _check_timeouts(self) -> list[SessionEvent]:
        now = self._clock()
        if self._state is SessionState.CONNECTING and now >= self._welcome_deadline:
            self._close()
            return [
                ConnectFailed(
                    f"no GRBL welcome line within {self._welcome_timeout:g} s. Check the port, "
                    "that the controller is powered, and that no other program has it open."
                )
            ]
        if self._reset_deadline is not None and now >= self._reset_deadline:
            self._reset_deadline = None
            return [Notice("no welcome line after the soft reset; console unblocked")]
        return []

    def _lost(self, reason: str) -> list[SessionEvent]:
        was_connecting = self._state is SessionState.CONNECTING
        self._close()
        if was_connecting:
            return [ConnectFailed(reason)]
        return [Disconnected(reason, expected=False)]

    def _close(self) -> None:
        self._state = SessionState.DISCONNECTED
        self._in_flight.clear()
        self._queue.clear()
        self._reset_deadline = None
        with suppress(TransportError):
            self._transport.close()
