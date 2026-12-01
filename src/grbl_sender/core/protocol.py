"""Parse lines received from GRBL into typed responses.

``parse_line`` never raises. Anything it does not recognise comes back as ``Unknown``,
and status reports tolerate missing, extra, or malformed fields (``$10`` changes which
fields are reported).
"""

import re
from dataclasses import dataclass

from grbl_sender.core.grbl_codes import alarm_message, error_message

# Real-time commands. GRBL acts on these the moment they arrive, they never enter the
# RX buffer, and they must never be counted against it (CLAUDE.md rule 5).
STATUS_QUERY = b"?"
FEED_HOLD = b"!"
CYCLE_START = b"~"
SOFT_RESET = b"\x18"
JOG_CANCEL = b"\x85"
REALTIME_COMMANDS = frozenset({STATUS_QUERY, FEED_HOLD, CYCLE_START, SOFT_RESET, JOG_CANCEL})


def is_realtime_byte(byte: int) -> bool:
    """True for any byte GRBL 1.1 handles in real time, including override bytes (>= 0x80)."""
    return bytes([byte]) in REALTIME_COMMANDS or byte >= 0x80


Axes = tuple[float, ...]


@dataclass(frozen=True, slots=True)
class Ok:
    pass


@dataclass(frozen=True, slots=True)
class Error:
    code: int | None  # None for pre-1.1 text-only errors
    message: str


@dataclass(frozen=True, slots=True)
class Alarm:
    code: int | None
    message: str


@dataclass(frozen=True, slots=True)
class Welcome:
    version: str
    raw: str


@dataclass(frozen=True, slots=True)
class Status:
    state: str
    substate: int | None = None
    mpos: Axes | None = None
    wpos: Axes | None = None
    wco: Axes | None = None
    feed: float | None = None
    spindle: float | None = None
    planner_blocks_free: int | None = None
    rx_bytes_free: int | None = None
    line_number: int | None = None
    overrides: tuple[int, ...] | None = None
    pins: str | None = None
    accessories: str | None = None


@dataclass(frozen=True, slots=True)
class Feedback:
    """Bracketed messages: [MSG:...], [GC:...], [VER:...], [OPT:...], [PRB:...], etc."""

    kind: str
    text: str


@dataclass(frozen=True, slots=True)
class Setting:
    """A ``$key=value`` line from ``$$`` or ``$N``. Key is e.g. ``"110"`` or ``"N0"``."""

    key: str
    value: str


@dataclass(frozen=True, slots=True)
class StartupResult:
    """Result of a startup block: ``>G54:ok`` or ``>G54:error:N``."""

    line: str
    error_code: int | None  # None means ok


@dataclass(frozen=True, slots=True)
class Unknown:
    raw: str


Response = Ok | Error | Alarm | Welcome | Status | Feedback | Setting | StartupResult | Unknown

_WELCOME = re.compile(r"^Grbl\w*\s+(\S+)", re.IGNORECASE)
_SETTING = re.compile(r"^\$(\d+|N\d+)=(.*)$")
_STARTUP = re.compile(r"^>(.*):(ok|error:(\d+))$")


def parse_line(line: str) -> Response:
    text = line.strip()
    if text == "ok":
        return Ok()
    if text.startswith("error:"):
        code = _code_after_colon(text)
        return Error(code, error_message(code) if code is not None else _detail(text))
    if text.startswith("ALARM:"):
        code = _code_after_colon(text)
        return Alarm(code, alarm_message(code) if code is not None else _detail(text))
    if text.startswith("<") and text.endswith(">"):
        return parse_status(text) or Unknown(text)
    if text.startswith("[") and text.endswith("]"):
        kind, _, body = text[1:-1].partition(":")
        return Feedback(kind, body)
    if match := _SETTING.match(text):
        return Setting(match.group(1), match.group(2))
    if match := _STARTUP.match(text):
        code = match.group(3)
        return StartupResult(match.group(1), int(code) if code else None)
    if match := _WELCOME.match(text):
        return Welcome(match.group(1), text)
    return Unknown(text)


def _code_after_colon(text: str) -> int | None:
    detail = _detail(text)
    return int(detail) if detail.isdigit() else None


def _detail(text: str) -> str:
    return text.partition(":")[2].strip()


def parse_status(text: str) -> Status | None:
    """Parse ``<State|Field:val|...>``. Returns None if there is no state at all."""
    parts = text.strip()[1:-1].split("|")
    state, _, sub = parts[0].partition(":")
    if not state:
        return None
    fields: dict[str, object] = {"state": state, "substate": _to_int(sub)}
    for part in parts[1:]:
        name, _, value = part.partition(":")
        fields.update(_parse_field(name, value))
    return Status(**fields)  # type: ignore[arg-type]


def _parse_field(name: str, value: str) -> dict[str, object]:
    """Map one status field to Status attributes. Unknown or malformed fields map to {}."""
    try:
        match name:
            case "MPos":
                return {"mpos": _floats(value)}
            case "WPos":
                return {"wpos": _floats(value)}
            case "WCO":
                return {"wco": _floats(value)}
            case "FS":
                feed, speed = _floats(value)[:2]
                return {"feed": feed, "spindle": speed}
            case "F":
                return {"feed": float(value)}
            case "Bf":
                blocks, rx = _ints(value)[:2]
                return {"planner_blocks_free": blocks, "rx_bytes_free": rx}
            case "Ln":
                return {"line_number": int(value)}
            case "Ov":
                return {"overrides": _ints(value)}
            case "Pn":
                return {"pins": value}
            case "A":
                return {"accessories": value}
    except ValueError:
        pass
    return {}


def _floats(value: str) -> Axes:
    return tuple(float(v) for v in value.split(","))


def _ints(value: str) -> tuple[int, ...]:
    return tuple(int(v) for v in value.split(","))


def _to_int(value: str) -> int | None:
    return int(value) if value.isdigit() else None
