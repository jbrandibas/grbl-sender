"""Machine state model and the safety rules that depend on it.

``MachineModel`` folds parsed GRBL responses into an immutable ``MachineState`` snapshot.
Snapshots are safe to hand across threads. ``allowed_actions`` is the single source of
truth for which controls are allowed in which state (spec, "Safety rules").
"""

from dataclasses import dataclass, replace
from enum import Enum, auto

from grbl_sender.core.grbl_codes import CRITICAL_ALARMS
from grbl_sender.core.protocol import Alarm, Axes, Feedback, Response, Status, Welcome

_UNLOCK_MSG_PREFIX = "'$H'|'$X' to unlock"
_RESET_TO_CONTINUE = "Reset to continue"


@dataclass(frozen=True, slots=True)
class MachineState:
    state: str | None = None  # None until the first status report after a (re)boot
    substate: int | None = None
    mpos: Axes | None = None
    wpos: Axes | None = None
    wco: Axes | None = None
    feed: float | None = None
    spindle: float | None = None
    last_alarm_code: int | None = None  # most recent ALARM:N; not cleared by recovery
    needs_reset: bool = False  # locked after a hard/soft limit alarm
    version: str | None = None
    status_seq: int = 0  # increases with every status report applied


class MachineModel:
    def __init__(self) -> None:
        self._state = MachineState()

    @property
    def state(self) -> MachineState:
        return self._state

    def apply(self, response: Response) -> MachineState:
        """Update the model from one parsed response and return the new snapshot."""
        match response:
            case Status():
                self._state = _apply_status(self._state, response)
            case Alarm(code=code):
                self._state = replace(
                    self._state,
                    state="Alarm",
                    substate=None,
                    last_alarm_code=code,
                    needs_reset=self._state.needs_reset or code in CRITICAL_ALARMS,
                )
            case Welcome(version=version):
                # The board reset. State is unknown until the next status report. Keep
                # positions and WCO for display; they are refreshed by the next report.
                self._state = replace(
                    self._state, state=None, substate=None, needs_reset=False, version=version
                )
            case Feedback(kind="MSG", text=text):
                self._state = _apply_message(self._state, text)
        return self._state


def _apply_status(prev: MachineState, status: Status) -> MachineState:
    wco = status.wco if status.wco is not None else prev.wco
    mpos, wpos = status.mpos, status.wpos
    if mpos is not None and wpos is None:
        wpos = _combine(mpos, wco, -1)  # None if it can't be derived: never show a stale one
    elif wpos is not None and mpos is None:
        mpos = _combine(wpos, wco, +1)
    elif mpos is None and wpos is None:
        mpos, wpos = prev.mpos, prev.wpos
    return replace(
        prev,
        state=status.state,
        substate=status.substate,
        mpos=mpos,
        wpos=wpos,
        wco=wco,
        feed=status.feed if status.feed is not None else prev.feed,
        spindle=status.spindle if status.spindle is not None else prev.spindle,
        status_seq=prev.status_seq + 1,
    )


def _apply_message(prev: MachineState, text: str) -> MachineState:
    if text.startswith(_UNLOCK_MSG_PREFIX):
        return replace(prev, state="Alarm", substate=None)
    if text.startswith(_RESET_TO_CONTINUE):
        return replace(prev, needs_reset=True)
    return prev


def _combine(pos: Axes, wco: Axes | None, sign: int) -> Axes | None:
    """``pos + sign * wco``, or None if WCO is unknown or the axis counts differ."""
    if wco is None or len(wco) != len(pos):
        return None
    return tuple(p + sign * w for p, w in zip(pos, wco, strict=True))


class Action(Enum):
    STREAM = auto()
    JOG = auto()
    HOME = auto()
    UNLOCK = auto()
    ZERO = auto()
    SOFT_RESET = auto()


def allowed_actions(machine: MachineState) -> frozenset[Action]:
    """Actions the safety rules allow in this state. Connection gating is the caller's job."""
    allowed = {Action.SOFT_RESET}
    match machine.state:
        case "Idle":
            allowed |= {Action.STREAM, Action.JOG, Action.HOME, Action.UNLOCK, Action.ZERO}
        case "Jog":
            allowed.add(Action.JOG)
        case "Alarm" if not machine.needs_reset:
            allowed |= {Action.HOME, Action.UNLOCK}
    return frozenset(allowed)
