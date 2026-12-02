"""Turn session events into console log lines. No Qt, so it is tested with plain pytest.

Line prefixes, so a saved log reads on its own:

- ``>>`` sent by us
- ``<<`` received from GRBL
- ``!!`` not sent (refused), with the reason
- ``--`` a note from the sender
- ``==`` connection changes
"""

from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from grbl_sender.core.protocol import Alarm, Error, Ok, Status, Welcome
from grbl_sender.core.session import (
    Connected,
    ConnectFailed,
    Connecting,
    Disconnected,
    LineQueued,
    LineSent,
    Notice,
    RealtimeSent,
    Received,
    Refused,
    SessionEvent,
    StatusStale,
    UnmatchedReply,
    describe_realtime,
)


class StatusFilter(Enum):
    OFF = "Off"
    CHANGES = "Changes only"
    ALL = "All"


class LogKind(Enum):
    SENT = "sent"
    RECEIVED = "received"
    STATUS = "status"
    ERROR = "error"
    ALARM = "alarm"
    REFUSED = "refused"
    NOTE = "note"
    CONNECTION = "connection"


@dataclass(frozen=True, slots=True)
class LogLine:
    kind: LogKind
    text: str


def format_timestamp(timestamp: float) -> str:
    """Wall-clock time with milliseconds: ``14:03:07.215``."""
    return datetime.fromtimestamp(timestamp).strftime("%H:%M:%S.%f")[:-3]


class LogFormatter:
    """Stateful only for the "changes only" status filter."""

    def __init__(self, status_filter: StatusFilter = StatusFilter.CHANGES) -> None:
        self.status_filter = status_filter
        self._last_status: tuple[str, int | None] | None = None

    def format(self, event: SessionEvent) -> LogLine | None:
        """The log line for an event, or None if it shouldn't be logged."""
        match event:
            case LineSent(text=text):
                return LogLine(LogKind.SENT, f">> {text}")
            case RealtimeSent(data=data):
                return LogLine(LogKind.SENT, f">> {describe_realtime(data)}")
            case LineQueued(text=text, waiting=waiting):
                return LogLine(LogKind.NOTE, f"-- {text} queued; {waiting} waiting for room")
            case Received():
                return self._received(event)
            case UnmatchedReply():
                return LogLine(LogKind.NOTE, "-- that reply had no console line waiting for it")
            case Refused(text=text, reason=reason):
                return LogLine(LogKind.REFUSED, f"!! not sent: {text}: {reason}")
            case Notice(message=message):
                return LogLine(LogKind.NOTE, f"-- {message}")
            case Connecting():
                return LogLine(
                    LogKind.CONNECTION, "== connecting: port open, waiting for the welcome line"
                )
            case StatusStale(stale=True):
                self._last_status = None  # log the first report when they come back
                return None  # the session's Notice says it in words
            case Connected(welcome=welcome):
                self._last_status = None
                return LogLine(LogKind.CONNECTION, f"== connected: {welcome}")
            case ConnectFailed(reason=reason):
                return LogLine(LogKind.ERROR, f"== connect failed: {reason}")
            case Disconnected(reason=reason, expected=expected):
                self._last_status = None
                kind = LogKind.CONNECTION if expected else LogKind.ERROR
                prefix = "disconnected" if expected else "connection lost"
                return LogLine(kind, f"== {prefix}: {reason}")
        return None  # MachineChanged and anything else: shown in the status panel

    def _received(self, event: Received) -> LogLine | None:
        response, raw = event.response, event.raw
        answers = f"  [{event.reply_to}]" if event.reply_to is not None else ""
        match response:
            case Status():
                return self._status(response, raw)
            case Ok():
                return LogLine(LogKind.RECEIVED, f"<< ok{answers}")
            case Error(message=message):
                return LogLine(LogKind.ERROR, f"<< {raw}  {message}{answers}")
            case Alarm(message=message):
                self._last_status = None
                return LogLine(LogKind.ALARM, f"<< {raw}  {message}")
            case Welcome():
                self._last_status = None
        return LogLine(LogKind.RECEIVED, f"<< {raw}")

    def _status(self, status: Status, raw: str) -> LogLine | None:
        key = (status.state, status.substate)
        changed = key != self._last_status
        self._last_status = key
        if self.status_filter is StatusFilter.ALL or (
            self.status_filter is StatusFilter.CHANGES and changed
        ):
            return LogLine(LogKind.STATUS, f"<< {raw}")
        return None
