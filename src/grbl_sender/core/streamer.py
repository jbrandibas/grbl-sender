"""Character-counting G-code streamer.

The streamer keeps a FIFO of lines sent but not yet acknowledged, with their byte counts.
It only writes a line when it fits in GRBL's RX buffer alongside everything still in
flight. Each ``ok`` or ``error`` frees the oldest line. Real-time bytes are never counted.
While a stream is active (``is_active``), nothing else may send ordinary lines to GRBL:
their replies would be matched against stream lines and the byte count would drift.

It is single-threaded and non-blocking: one worker thread owns it and calls ``handle`` for
every parsed response, ``tick`` regularly for timeouts, ``connection_lost`` if the link
fails, and the command methods (``start``, ``pause``, ``resume``, ``stop``) when the
operator asks. Every method returns a list of events for the worker to forward to the UI.

Fresh status reports: a report GRBL sent before it received our latest ``!`` or ``~`` can
still be in transit, and GRBL prints a report requested in the same pass as a hold before
applying the hold. Status-driven decisions therefore only count reports received after
that command, skip the first of those, and need two matching reports in a row.

Stop sequence (spec: feed hold, then soft reset once motion stops):
1. Send ``!`` and ``?``, stop feeding lines. Reports received before this are ignored.
2. Skip the first report after the hold, then wait for two consecutive reports of
   ``Hold:0`` (or ``Idle`` with nothing left in GRBL's RX buffer). Then send ``0x18``.
3. If that doesn't happen within ``hold_timeout``, send ``0x18`` anyway: a held machine
   still has its spindle running, and a reset stops everything. Position may then be
   lost (``ALARM:3``) and the operator is told to re-home.
4. The welcome line confirms the reset. Any other welcome line, at any point in a
   stream, is a reset we didn't cause (Reset button, power blip, USB) and faults the
   stream with "re-home before continuing".

Pause and resume, including the control box's own Pause and Resume buttons:
- ``resume()`` needs a fresh report showing ``Hold:0`` or Idle; GRBL drops a ``~`` sent
  earlier. ``can_resume`` tells the UI when to enable Resume.
- Two fresh ``Hold`` reports while sending (M0, or the Pause button) pause the stream
  (``MachineHold``). Two fresh ``Run`` reports while paused (the Resume button) resume
  it (``MachineResume``), as does the ``ok`` for an ``M0``, which GRBL only sends once
  the hold is released.
"""

import re
import time
from collections import deque
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from enum import Enum, auto

from grbl_sender.core.gcode import CleanLine, GCodeError, clean_line
from grbl_sender.core.machine import Action, MachineState, allowed_actions
from grbl_sender.core.protocol import (
    CYCLE_START,
    FEED_HOLD,
    SOFT_RESET,
    STATUS_QUERY,
    Alarm,
    Error,
    Ok,
    Response,
    Status,
    Welcome,
)
from grbl_sender.core.transport import Transport, TransportError

DEFAULT_RX_BUFFER_SIZE = 127
DEFAULT_HOLD_TIMEOUT = 5.0
DEFAULT_RESET_TIMEOUT = 5.0
CONSECUTIVE_REPORTS = 2  # matching fresh reports needed before acting on machine state
_M_WORD = re.compile(r"M(\d+(?:\.\d*)?)")


class StreamState(Enum):
    READY = auto()
    RUNNING = auto()
    PAUSED = auto()  # by the operator, or by the machine (M0, control box Pause)
    PAUSED_ON_ERROR = auto()
    FINISHING = auto()  # every line acknowledged, machine still running the planner
    STOPPING_HOLD = auto()  # feed hold sent, waiting for motion to stop
    STOPPING_RESET = auto()  # soft reset sent, waiting for the welcome line
    DONE = auto()
    STOPPED = auto()
    ALARMED = auto()
    FAULTED = auto()


TERMINAL_STATES = frozenset(
    {StreamState.DONE, StreamState.STOPPED, StreamState.ALARMED, StreamState.FAULTED}
)
_STOPPABLE = frozenset(
    {
        StreamState.RUNNING,
        StreamState.PAUSED,
        StreamState.PAUSED_ON_ERROR,
        StreamState.FINISHING,
    }
)
_STOPPING = frozenset({StreamState.STOPPING_HOLD, StreamState.STOPPING_RESET})
_FEEDING_OR_FINISHING = frozenset({StreamState.RUNNING, StreamState.FINISHING})
_PAUSED = frozenset({StreamState.PAUSED, StreamState.PAUSED_ON_ERROR})


class StreamRefused(Exception):
    """A command was refused because of the stream or machine state."""


@dataclass(frozen=True, slots=True)
class Progress:
    lines_sent: int
    lines_acked: int
    total_lines: int


@dataclass(frozen=True, slots=True)
class LineError:
    line_no: int  # 1-based line number in the source file
    text: str  # the cleaned line as sent
    code: int | None
    message: str


@dataclass(frozen=True, slots=True)
class AlarmAbort:
    code: int | None
    message: str
    last_acked_line_no: int | None


@dataclass(frozen=True, slots=True)
class MachineHold:
    """The machine is holding and the stream paused itself to match. Resume continues."""

    message: str


@dataclass(frozen=True, slots=True)
class MachineResume:
    """The machine resumed on its own (the control box's Resume button) and the stream
    went back to sending lines."""

    message: str


@dataclass(frozen=True, slots=True)
class Finished:
    pass


@dataclass(frozen=True, slots=True)
class Stopped:
    forced: bool  # True if the reset was sent without seeing motion stop
    alarm_code: int | None
    message: str


@dataclass(frozen=True, slots=True)
class Fault:
    reason: str


StreamEvent = (
    Progress | LineError | AlarmAbort | MachineHold | MachineResume | Finished | Stopped | Fault
)

_STOPPED_CLEAN = "Stopped. Motion had stopped before the reset; position is kept."
_STOPPED_FORCED = (
    "Stop forced a soft reset before the machine reported that motion had stopped. "
    "Position may be lost: re-home before continuing."
)
_STOPPED_BY_ALARM = "Stopped by an alarm during the stop sequence: {message}"
_MACHINE_HOLD = (
    "The machine is holding, so the stream has paused. Usual causes: M0 in the file, "
    "or the Pause button on the control box. Resume to continue."
)
_MACHINE_RESUME = "The machine resumed from the control box; streaming continues."
_CONTROLLER_RESET = "controller was reset; re-home before continuing"


@dataclass(slots=True)
class _InFlight:
    line: CleanLine
    size: int


class Streamer:
    def __init__(
        self,
        transport: Transport,
        program: Sequence[CleanLine],
        *,
        rx_buffer_size: int = DEFAULT_RX_BUFFER_SIZE,
        hold_timeout: float = DEFAULT_HOLD_TIMEOUT,
        reset_timeout: float = DEFAULT_RESET_TIMEOUT,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        _validate_program(program, rx_buffer_size)
        self._transport = transport
        self._program = list(program)
        self.rx_buffer_size = rx_buffer_size
        self.hold_timeout = hold_timeout
        self.reset_timeout = reset_timeout
        self._clock = clock

        self._state = StreamState.READY
        self._in_flight: deque[_InFlight] = deque()
        self._bytes_in_flight = 0
        self._next = 0  # index of the next line to send
        self._acked = 0
        self._last_acked: CleanLine | None = None
        self.errors: list[LineError] = []

        self._started_at: float | None = None
        self._ended_at: float | None = None
        self._stop_started_at = 0.0
        self._reset_sent_at = 0.0
        self._forced_reset = False
        # Fresh-report tracking (see module docstring).
        self._reports_since_command = 0
        self._last_fresh: Status | None = None  # newest report counted as fresh
        self._streak = 0
        self._streak_verdict: str | None = None

    # --- Read-only view ----------------------------------------------------------------

    @property
    def state(self) -> StreamState:
        return self._state

    @property
    def can_resume(self) -> bool:
        """True when ``resume()`` would be accepted. The UI enables Resume on this."""
        return self._state in _PAUSED and _resume_refusal(self._last_fresh) is None

    @property
    def is_active(self) -> bool:
        """True from start until a final state. No other ordinary lines may be sent."""
        return self._state is not StreamState.READY and self._state not in TERMINAL_STATES

    @property
    def lines_sent(self) -> int:
        return self._next

    @property
    def lines_acked(self) -> int:
        return self._acked

    @property
    def total_lines(self) -> int:
        return len(self._program)

    @property
    def percent(self) -> float:
        return 100.0 * self._acked / len(self._program)

    @property
    def bytes_in_flight(self) -> int:
        return self._bytes_in_flight

    @property
    def elapsed(self) -> float:
        if self._started_at is None:
            return 0.0
        end = self._ended_at if self._ended_at is not None else self._clock()
        return end - self._started_at

    # --- Commands ----------------------------------------------------------------------

    def start(self, machine: MachineState) -> list[StreamEvent]:
        if self._state is not StreamState.READY:
            raise StreamRefused(f"stream already {self._state.name.lower()}")
        if Action.STREAM not in allowed_actions(machine):
            raise StreamRefused(f"machine must be Idle to start (state: {machine.state})")
        self._started_at = self._clock()
        self._reports_since_command = 1  # no '!' or '~' sent yet: no report to skip
        self._set_state(StreamState.RUNNING)
        return self.pump()

    def pump(self) -> list[StreamEvent]:
        """Send every line that fits in the RX buffer. Only sends while RUNNING."""
        events: list[StreamEvent] = []
        while self._state is StreamState.RUNNING and self._next < len(self._program):
            line = self._program[self._next]
            size = len(line.text) + 1
            if self._bytes_in_flight + size > self.rx_buffer_size:
                break
            if not self._write(line.text.encode("ascii") + b"\n", events):
                break
            self._in_flight.append(_InFlight(line, size))
            self._bytes_in_flight += size
            self._next += 1
        return events

    def pause(self) -> list[StreamEvent]:
        if self._state not in _FEEDING_OR_FINISHING:
            raise StreamRefused(f"cannot pause while {self._state.name.lower()}")
        events: list[StreamEvent] = []
        if self._send_command(FEED_HOLD, events):
            self._set_state(StreamState.PAUSED)
        return events

    def resume(self) -> list[StreamEvent]:
        """Resume a paused stream.

        GRBL drops a cycle start until the hold is complete, so this needs a fresh status
        report (received after our latest ``!``, first one skipped) showing ``Hold:0`` or
        Idle. The worker's machine snapshot is not used: it can predate the pause.
        """
        if self._state not in _PAUSED:
            raise StreamRefused(f"cannot resume while {self._state.name.lower()}")
        if refusal := _resume_refusal(self._last_fresh):
            raise StreamRefused(refusal)
        events: list[StreamEvent] = []
        if self._send_command(CYCLE_START, events):
            events += self._continue_feeding()
        return events

    def stop(self) -> list[StreamEvent]:
        if self._state is StreamState.READY:
            self._finish(StreamState.STOPPED)
            return [Stopped(False, None, "Stopped before anything was sent.")]
        if self._state not in _STOPPABLE:
            raise StreamRefused(f"cannot stop while {self._state.name.lower()}")
        events: list[StreamEvent] = []
        if self._send_command(FEED_HOLD + STATUS_QUERY, events):
            self._set_state(StreamState.STOPPING_HOLD)
            self._stop_started_at = self._clock()
        return events

    def tick(self) -> list[StreamEvent]:
        """Check the stop timeouts. Call regularly from the worker loop."""
        now = self._clock()
        events: list[StreamEvent] = []
        if (
            self._state is StreamState.STOPPING_HOLD
            and now - self._stop_started_at >= self.hold_timeout
        ):
            self._forced_reset = True
            self._send_reset(events)
        elif (
            self._state is StreamState.STOPPING_RESET
            and now - self._reset_sent_at >= self.reset_timeout
        ):
            events.append(self._fault("no welcome line after the soft reset"))
        return events

    def connection_lost(self, reason: str) -> list[StreamEvent]:
        """The worker's link to GRBL failed. Ends the stream without writing anything."""
        if self._state in TERMINAL_STATES:
            return []
        return [self._fault(f"connection lost: {reason}", hold=False)]

    # --- Responses ---------------------------------------------------------------------

    def handle(self, response: Response) -> list[StreamEvent]:
        """Process one parsed response from GRBL."""
        if not self.is_active:
            return []
        match response:
            case Ok():
                return self._on_ok()
            case Error():
                return self._on_error(response)
            case Alarm():
                return self._on_alarm(response)
            case Welcome():
                return self._on_welcome()
            case Status():
                return self._on_status(response)
        return []

    def _on_ok(self) -> list[StreamEvent]:
        entry = self._pop()
        if entry is None:
            return self._unmatched_reply()
        events: list[StreamEvent] = [self._progress()]
        if self._state in _PAUSED and _is_program_pause(entry.line.text):
            # GRBL only acknowledges an M0 once the hold is released, so this ok means
            # the control box resumed it, even if the moves ended before a Run report.
            events.append(MachineResume(_MACHINE_RESUME))
            return events + self._continue_feeding()
        if self._state is StreamState.RUNNING:
            if self._acked == len(self._program):
                self._set_state(StreamState.FINISHING)
            else:
                events += self.pump()
        return events

    def _on_error(self, error: Error) -> list[StreamEvent]:
        entry = self._pop()
        if entry is None:
            return self._unmatched_reply()
        line_error = LineError(entry.line.line_no, entry.line.text, error.code, error.message)
        self.errors.append(line_error)
        events: list[StreamEvent] = [line_error, self._progress()]
        if self._state in _FEEDING_OR_FINISHING:
            if self._send_command(FEED_HOLD, events):
                self._set_state(StreamState.PAUSED_ON_ERROR)
        elif self._state is StreamState.PAUSED:
            self._set_state(StreamState.PAUSED_ON_ERROR)
        return events

    def _on_alarm(self, alarm: Alarm) -> list[StreamEvent]:
        # Non-critical alarms reset GRBL and flush its RX buffer; critical ones lock it
        # until a reset that flushes it. Either way no more replies come for in-flight lines.
        self._clear_in_flight()
        if self._state in _STOPPING:
            self._finish(StreamState.STOPPED)
            message = _STOPPED_BY_ALARM.format(message=alarm.message)
            return [Stopped(self._forced_reset, alarm.code, message)]
        self._finish(StreamState.ALARMED)
        last = self._last_acked.line_no if self._last_acked else None
        return [AlarmAbort(alarm.code, alarm.message, last)]

    def _on_welcome(self) -> list[StreamEvent]:
        self._clear_in_flight()
        if self._state is StreamState.STOPPING_RESET:  # the reset we sent
            self._finish(StreamState.STOPPED)
            message = _STOPPED_FORCED if self._forced_reset else _STOPPED_CLEAN
            return [Stopped(self._forced_reset, None, message)]
        # Any other welcome is a reset we didn't cause: Reset button, power blip, USB.
        return [self._fault(_CONTROLLER_RESET, hold=False)]

    def _on_status(self, status: Status) -> list[StreamEvent]:
        self._reports_since_command += 1
        if self._reports_since_command < 2:
            return []  # may have been sent before our latest '!' or '~' arrived
        self._last_fresh = status
        verdict = self._classify(status)
        if not self._confirmed(verdict):
            return []
        events: list[StreamEvent] = []
        match verdict:
            case "stopped":
                self._send_reset(events)
            case "held":
                self._set_state(StreamState.PAUSED)
                events.append(MachineHold(_MACHINE_HOLD))
            case "resumed":
                events.append(MachineResume(_MACHINE_RESUME))
                events += self._continue_feeding()
            case "done":
                self._finish(StreamState.DONE)
                events.append(Finished())
        return events

    # --- Internals ---------------------------------------------------------------------

    def _classify(self, status: Status) -> str | None:
        """What this report would mean for the current stream state, if confirmed."""
        if self._state is StreamState.STOPPING_HOLD:
            return "stopped" if self._motion_stopped(status) else None
        if self._state in _FEEDING_OR_FINISHING and status.state == "Hold":
            return "held"
        if self._state is StreamState.FINISHING and status.state == "Idle":
            return "done"
        if self._state in _PAUSED and status.state == "Run":
            return "resumed"
        return None

    def _continue_feeding(self) -> list[StreamEvent]:
        """After a resume (ours or the control box's): back to sending, or finishing."""
        if self._acked == len(self._program):
            self._set_state(StreamState.FINISHING)
            return []
        self._set_state(StreamState.RUNNING)
        return self.pump()

    def _confirmed(self, verdict: str | None) -> bool:
        """Count consecutive fresh reports with the same verdict; True once enough."""
        if verdict is None:
            self._streak, self._streak_verdict = 0, None
        elif verdict == self._streak_verdict:
            self._streak += 1
        else:
            self._streak, self._streak_verdict = 1, verdict
        return self._streak >= CONSECUTIVE_REPORTS

    def _motion_stopped(self, status: Status) -> bool:
        if status.state == "Hold" and status.substate == 0:
            return True
        return status.state == "Idle" and not self._in_flight

    def _send_reset(self, events: list[StreamEvent]) -> None:
        if self._send_command(SOFT_RESET, events):
            self._set_state(StreamState.STOPPING_RESET)
            self._reset_sent_at = self._clock()

    def _set_state(self, state: StreamState) -> None:
        self._state = state
        self._streak, self._streak_verdict = 0, None

    def _pop(self) -> _InFlight | None:
        if not self._in_flight:
            return None
        entry = self._in_flight.popleft()
        self._bytes_in_flight -= entry.size
        self._acked += 1
        self._last_acked = entry.line
        return entry

    def _clear_in_flight(self) -> None:
        self._in_flight.clear()
        self._bytes_in_flight = 0

    def _progress(self) -> Progress:
        return Progress(self._next, self._acked, len(self._program))

    def _unmatched_reply(self) -> list[StreamEvent]:
        """A reply arrived with no line waiting for it: the byte count is out of sync.

        During a stop this is ignored, so the stop sequence always runs to its reset.
        Otherwise the stream faults and holds, since streaming on would risk overflow.
        """
        if self._state in _STOPPING:
            return []
        return [self._fault("reply with no line waiting for it; byte count out of sync")]

    def _fault(self, reason: str, *, hold: bool = True) -> Fault:
        if hold:
            with suppress(TransportError):
                self._transport.write(FEED_HOLD)
        self._finish(StreamState.FAULTED)
        return Fault(reason)

    def _finish(self, state: StreamState) -> None:
        self._set_state(state)
        self._ended_at = self._clock()

    def _send_command(self, data: bytes, events: list[StreamEvent]) -> bool:
        """Write real-time bytes. Status reports already on their way are now stale."""
        if not self._write(data, events):
            return False
        self._reports_since_command = 0
        self._last_fresh = None
        self._streak, self._streak_verdict = 0, None
        return True

    def _write(self, data: bytes, events: list[StreamEvent]) -> bool:
        """Write to the transport. On failure, fault the stream and record the event."""
        try:
            self._transport.write(data)
        except TransportError as exc:
            events.append(self._fault(f"connection lost: {exc}", hold=False))
            return False
        return True


def _validate_program(program: Sequence[CleanLine], rx_buffer_size: int) -> None:
    """Refuse anything ``clean_program`` would have refused, plus lines that can't fit."""
    if not program:
        raise ValueError("program has no lines to send")
    for line in program:
        if line.text.startswith("$"):
            raise GCodeError("'$' system commands are not allowed in a stream", *_where(line))
        try:
            cleaned = clean_line(line.text)
        except GCodeError as exc:
            raise GCodeError(exc.reason, *_where(line)) from None
        if cleaned != line.text:
            raise GCodeError("line is not cleaned G-code", *_where(line))
        if len(line.text) + 1 > rx_buffer_size:
            raise GCodeError(
                f"{len(line.text)} chars + newline does not fit the "
                f"{rx_buffer_size}-byte RX buffer",
                *_where(line),
            )


def _where(line: CleanLine) -> tuple[int, str]:
    return line.line_no, line.text


def _is_program_pause(text: str) -> bool:
    """True if a cleaned line contains M0 (M00). GRBL 1.1 ignores M1 (optional stop)."""
    return any(float(match.group(1)) == 0 for match in _M_WORD.finditer(text))


def _resume_refusal(status: Status | None) -> str | None:
    """Why a resume can't be sent yet, judged on the newest fresh report; None if it can."""
    if status is None:
        return "no status report since the hold yet; try again in a moment"
    if (status.state == "Hold" and status.substate == 0) or status.state == "Idle":
        return None
    described = status.state if status.substate is None else f"{status.state}:{status.substate}"
    if status.state == "Hold":
        return f"machine is still stopping ({described}); resume once it reports Hold:0"
    if status.state in ("Run", "Jog"):
        return (
            f"machine is already moving ({described}), probably resumed from the control "
            "box; the stream continues on its own once that is confirmed"
        )
    return f"cannot resume while the machine is in {described}"
