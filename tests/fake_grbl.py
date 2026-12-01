"""In-memory GRBL 1.1 simulator implementing ``Transport``.

Design: fully deterministic and single-threaded. Bytes written by the sender land in a
simulated RX buffer and sit there until the test calls ``step()`` (process one line) or
``process_all()``. That gives tests exact control over when buffer space frees up, which
is what character-counting streamer tests need. ``read_line`` never waits.

What it simulates:
- Welcome line on open and on soft reset; optional boot into Alarm (homing lock)
- A finite RX buffer (default 127 bytes). Overflow raises ``BufferOverflowError`` by
  default so sender bugs fail loudly, or silently drops bytes like real GRBL
- ``ok`` / ``error:N`` per line, ``error:11`` for over-long lines, scripted errors
- ``\\r`` and ``\\n`` both end a line, as in GRBL (so ``\\r\\n`` yields two ``ok``s)
- Real-time bytes handled immediately, never entering the RX buffer
- State changes: Idle, Run, Hold, Jog, Alarm; feed hold, resume, jog cancel, soft reset
- Feed hold decelerates: ``Hold:1`` until ``complete_motion()``, then ``Hold:0``.
  A soft reset during ``Hold:1`` is a reset during motion (``ALARM:3``). A feed hold
  while Idle goes straight to ``Hold:0``. A cycle start (``~``) only resumes ``Hold:0``;
  during ``Hold:1`` it is dropped. Resuming returns to Run, or to Idle if nothing was moving
- ``M0``/``M1`` program pause goes to ``Hold:0`` (immediately; real GRBL waits for the
  planner to empty first)
- Alarms on demand. Hard/soft limit alarms (1, 2) lock everything until a soft reset.
  All other alarms reset the controller at once: the RX buffer is flushed (lines already
  sent never get a reply), then the welcome and unlock lines are printed
- ``$X``, ``$H``, ``$J=``, ``$$``, ``$#``, ``$G``, ``$I``, ``$N``, ``$n=value``
- USB unplug: every later ``write``/``read_line`` raises ``TransportError``

What it does NOT simulate (on purpose): G-code interpretation, motion, positions changing,
the planner buffer (use ``planner_full`` to stall line processing), check mode, overrides,
probing, door, sleep. Behaviours not yet confirmed on the real machine are listed in
docs/HARDWARE-CHECKS.md.
"""

import re
from collections import deque
from enum import Enum

from grbl_sender.core.grbl_codes import CRITICAL_ALARMS
from grbl_sender.core.protocol import (
    CYCLE_START,
    FEED_HOLD,
    JOG_CANCEL,
    SOFT_RESET,
    STATUS_QUERY,
    is_realtime_byte,
)
from grbl_sender.core.transport import Transport, TransportError

WELCOME = "Grbl 1.1h ['$' for help]"
UNLOCK_MSG = "[MSG:'$H'|'$X' to unlock]"
UNLOCKED_MSG = "[MSG:Caution: Unlocked]"
RESET_TO_CONTINUE_MSG = "[MSG:Reset to continue]"

_MOTION_STATES = frozenset({"Run", "Jog", "Home"})
_PROGRAM_PAUSE = frozenset({"M0", "M00", "M1", "M01"})
_AXIS_WORD = re.compile(r"[XYZ][-+.\d]")
_SETTING_WRITE = re.compile(r"\$(\d+|N\d)=.*")
_QUERY_REPLIES: dict[str, list[str]] = {
    "$$": ["$0=10", "$10=1", "$22=1", "$110=5000.000", "$111=5000.000", "$112=1000.000"],
    "$G": ["[GC:G0 G54 G17 G21 G90 G94 M5 M9 T0 F0 S0]"],
    "$I": ["[VER:1.1h.20190825:]", "[OPT:V,15,128]"],
    "$N": ["$N0=", "$N1="],
}


class OverflowMode(Enum):
    RAISE = "raise"
    DROP = "drop"


class BufferOverflowError(Exception):
    """The sender wrote more bytes than the RX buffer can hold. Always a sender bug."""


class FakeGrbl(Transport):
    def __init__(
        self,
        *,
        rx_buffer_size: int = 127,
        max_line_length: int = 79,
        overflow_mode: OverflowMode = OverflowMode.RAISE,
        start_in_alarm: bool = False,
        wco_report_interval: int = 10,
        welcome: str = WELCOME,
    ) -> None:
        self.rx_buffer_size = rx_buffer_size
        self.max_line_length = max_line_length
        self.overflow_mode = overflow_mode
        self.start_in_alarm = start_in_alarm
        self.wco_report_interval = wco_report_interval
        self.welcome = welcome

        # Machine state. Tests may set these directly.
        self.state = "Idle"
        self.substate: int | None = None
        self.mpos: tuple[float, ...] = (0.0, 0.0, 0.0)
        self.wco: tuple[float, ...] = (0.0, 0.0, 0.0)
        self.feed = 0.0
        self.spindle = 0.0

        # Test controls and records.
        self.planner_full = False  # True stalls step(), as if the planner had no room
        self.scripted_errors: dict[str, int] = {}  # normalized line -> error code
        self.received_lines: list[str] = []  # every line taken from the RX buffer
        self.realtime_received: list[bytes] = []
        self.dropped_bytes = 0
        self.max_rx_bytes_used = 0

        self._rx = bytearray()
        self._out: deque[str] = deque()
        self._open = False
        self._unplugged = False
        self._locked_until_reset = False
        self._status_count = 0
        self._resume_to = "Run"  # state a cycle start returns to from a completed hold

    # --- Transport -------------------------------------------------------------------

    def open(self) -> None:
        if self._unplugged:
            raise TransportError("device not present")
        self._open = True
        self._out.clear()
        self.state = "Alarm" if self.start_in_alarm else "Idle"
        self._boot()

    def close(self) -> None:
        self._open = False

    @property
    def is_open(self) -> bool:
        return self._open and not self._unplugged

    def write(self, data: bytes) -> None:
        self._check_link()
        for byte in data:
            if is_realtime_byte(byte):
                self._realtime(bytes([byte]))
            else:
                self._receive(byte)

    def read_line(self, timeout: float) -> str | None:
        self._check_link()
        return self._out.popleft() if self._out else None

    # --- Test helpers ----------------------------------------------------------------

    @property
    def rx_bytes_used(self) -> int:
        return len(self._rx)

    @property
    def pending_output(self) -> list[str]:
        """Lines waiting to be read, without consuming them."""
        return list(self._out)

    def read_all(self) -> list[str]:
        """Drain and return every line waiting to be read."""
        lines = list(self._out)
        self._out.clear()
        return lines

    def step(self) -> bool:
        """Take one complete line out of the RX buffer and respond to it.

        Returns False if there is no complete line, the planner is stalled, or GRBL is
        locked after a critical alarm.
        """
        if self.planner_full or self._locked_until_reset:
            return False
        end = next((i for i, b in enumerate(self._rx) if b in (0x0A, 0x0D)), None)
        if end is None:
            return False
        raw = self._rx[:end].decode("ascii", errors="replace")
        del self._rx[: end + 1]
        self.received_lines.append(raw)
        self._out.extend(self._execute("".join(raw.split()).upper()))
        return True

    def process_all(self) -> int:
        """Step until nothing more can be processed. Returns the number of lines handled."""
        count = 0
        while self.step():
            count += 1
        return count

    def complete_motion(self) -> None:
        """Let motion come to rest: Run or Jog goes to Idle, Hold:1 (decelerating) to Hold:0."""
        if self.state in ("Run", "Jog"):
            self.state = "Idle"
        elif self.state == "Hold" and self.substate == 1:
            self.substate = 0

    def trigger_alarm(self, code: int) -> None:
        """Raise ALARM:code the way GRBL 1.1 does.

        Critical alarms (hard/soft limit) lock GRBL until a soft reset. Every other alarm
        resets the controller straight away, flushing the RX buffer.
        """
        self.state = "Alarm"
        self.substate = None
        self._out.append(f"ALARM:{code}")
        if code in CRITICAL_ALARMS:
            self._locked_until_reset = True
            self._out.append(RESET_TO_CONTINUE_MSG)
        else:
            self._boot()

    def inject(self, line: str) -> None:
        """Queue an arbitrary line for the sender to read (junk, odd firmware output)."""
        self._out.append(line)

    def unplug(self) -> None:
        self._unplugged = True

    def status_report(self) -> str:
        state = self.state if self.substate is None else f"{self.state}:{self.substate}"
        parts = [state, f"MPos:{_axes(self.mpos)}", f"FS:{self.feed:.0f},{self.spindle:.0f}"]
        if self.wco_report_interval and self._status_count % self.wco_report_interval == 0:
            parts.append(f"WCO:{_axes(self.wco)}")
        self._status_count += 1
        return "<" + "|".join(parts) + ">"

    # --- Internals -------------------------------------------------------------------

    def _check_link(self) -> None:
        if self._unplugged:
            raise TransportError("device disconnected")
        if not self._open:
            raise TransportError("transport is closed")

    def _boot(self) -> None:
        self._rx.clear()
        self.substate = None
        self._locked_until_reset = False
        self._status_count = 0
        self._out.append(self.welcome)
        if self.state == "Alarm":
            self._out.append(UNLOCK_MSG)

    def _receive(self, byte: int) -> None:
        if len(self._rx) >= self.rx_buffer_size:
            if self.overflow_mode is OverflowMode.RAISE:
                raise BufferOverflowError(
                    f"RX buffer full ({self.rx_buffer_size} bytes); sender wrote one more"
                )
            self.dropped_bytes += 1
            return
        self._rx.append(byte)
        self.max_rx_bytes_used = max(self.max_rx_bytes_used, len(self._rx))

    def _realtime(self, command: bytes) -> None:
        self.realtime_received.append(command)
        if command == SOFT_RESET:
            self._soft_reset()
        elif command == STATUS_QUERY:
            self._out.append(self.status_report())
        elif self._locked_until_reset:
            return
        elif command == FEED_HOLD:
            if self.state == "Run":
                self._hold(substate=1, resume_to="Run")  # decelerating
            elif self.state == "Idle":
                self._hold(substate=0, resume_to="Idle")  # nothing moving: hold complete
            elif self.state == "Jog":
                self.state = "Idle"  # feed hold cancels a jog in GRBL 1.1
        elif command == CYCLE_START:
            # GRBL 1.1 only resumes a completed hold; a '~' during Hold:1 is dropped.
            if self.state == "Hold" and self.substate == 0:
                self.state, self.substate = self._resume_to, None
        elif command == JOG_CANCEL and self.state == "Jog":
            self.state = "Idle"
        # Override and other extended bytes are recorded but otherwise ignored.

    def _hold(self, *, substate: int, resume_to: str) -> None:
        self.state, self.substate = "Hold", substate
        self._resume_to = resume_to

    def _soft_reset(self) -> None:
        if self._in_motion():
            self.trigger_alarm(3)  # reset during motion: position lost
            return
        if self.state != "Alarm":
            self.state = "Idle"  # includes Hold:0: position kept, no alarm
        self._boot()

    def _in_motion(self) -> bool:
        return self.state in _MOTION_STATES or (self.state == "Hold" and self.substate == 1)

    def _execute(self, text: str) -> list[str]:
        if not text:
            return ["ok"]
        if len(text) > self.max_line_length:
            return ["error:11"]
        if text in self.scripted_errors:
            return [f"error:{self.scripted_errors[text]}"]
        if text.startswith("$"):
            return self._system_command(text)
        return self._gcode(text)

    def _gcode(self, text: str) -> list[str]:
        if self.state in ("Alarm", "Jog"):
            return ["error:9"]
        if text in _PROGRAM_PAUSE:
            # Simplified: real GRBL waits for the planner to empty before holding.
            self._hold(substate=0, resume_to="Idle")
        elif self.state == "Idle" and _AXIS_WORD.search(text):
            self.state = "Run"
        return ["ok"]

    def _system_command(self, text: str) -> list[str]:
        if text == "$X":
            if self.state == "Alarm":
                self.state = "Idle"
                return [UNLOCKED_MSG, "ok"]
            return ["ok"]
        if text == "$H":
            if self.state not in ("Idle", "Alarm"):
                return ["error:8"]
            self.state = "Idle"  # homing completes instantly in the fake
            return ["ok"]
        if text.startswith("$J="):
            if self.state not in ("Idle", "Jog"):
                return ["error:8"]
            self.state = "Jog"
            return ["ok"]
        if text == "$#":
            return [f"[G54:{_axes(self.wco)}]", "ok"]
        if text in _QUERY_REPLIES:
            return [*_QUERY_REPLIES[text], "ok"]
        if _SETTING_WRITE.fullmatch(text):
            return ["ok"] if self.state in ("Idle", "Alarm") else ["error:8"]
        return ["error:3"]


def _axes(values: tuple[float, ...]) -> str:
    return ",".join(f"{v:.3f}" for v in values)
