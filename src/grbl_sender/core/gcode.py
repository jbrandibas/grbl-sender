"""G-code line cleaning.

Turns raw lines from a Fusion 360 or VCarve file into the compact form sent to GRBL:
comments removed, all whitespace removed, uppercased. Blank results are dropped and each
kept line remembers its original line number in the file, so errors can point back to it.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from grbl_sender.core.protocol import is_realtime_byte

# GRBL 1.1 flags overflow once its line buffer holds LINE_BUFFER_SIZE - 1 (79) characters.
# Unconfirmed on this machine: see docs/HARDWARE-CHECKS.md.
DEFAULT_MAX_LINE_LENGTH = 79

_BOM = "﻿"
_PROGRAM_DELIMITER = "%"
_SYSTEM_COMMAND = "$"  # $H, $X, $RST, $SLP, $C... can reset or lock GRBL mid-stream


class GCodeError(ValueError):
    """A line that cannot be sent to GRBL."""

    def __init__(self, reason: str, line_no: int | None = None, raw: str | None = None) -> None:
        self.reason = reason
        self.line_no = line_no
        self.raw = raw
        where = f"line {line_no}: " if line_no is not None else ""
        super().__init__(f"{where}{reason}")


@dataclass(frozen=True)
class CleanLine:
    """A cleaned line plus the 1-based line number it came from in the source file."""

    line_no: int
    text: str


def strip_comments(raw: str) -> str:
    """Remove ``(...)`` comments and everything after ``;``.

    GRBL does not nest parentheses, so the first ``)`` closes a comment.
    Raises GCodeError on an unclosed ``(`` or a stray ``)``.
    """
    kept: list[str] = []
    in_paren = False
    for ch in raw:
        if in_paren:
            if ch == ")":
                in_paren = False
        elif ch == "(":
            in_paren = True
        elif ch == ")":
            raise GCodeError("unmatched ')'")
        elif ch == ";":
            break
        else:
            kept.append(ch)
    if in_paren:
        raise GCodeError("unclosed '(' comment")
    return "".join(kept)


def clean_line(raw: str) -> str:
    """Return the sendable form of one line, or ``""`` if nothing is left to send.

    A line that is only ``%`` (the program start/end marker in Fusion 360 posts) is
    dropped. Raises GCodeError for anything GRBL would mis-handle mid-job.
    """
    code = strip_comments(raw)
    # Check before split()/upper(): both are Unicode-aware and would turn some
    # non-ASCII characters into ASCII ("ß" -> "SS") or delete them (no-break space).
    if not code.isascii():
        raise GCodeError("contains non-ASCII characters")
    text = "".join(code.split()).upper()
    if text == _PROGRAM_DELIMITER:
        return ""
    _check_sendable(text)
    return text


def _check_sendable(text: str) -> None:
    """Reject characters GRBL would act on as commands instead of reading as G-code."""
    for ch in text:
        if is_realtime_byte(ord(ch)):
            raise GCodeError(f"contains real-time command character {ch!r}")
        if ch < " " or ch == "\x7f":
            raise GCodeError(f"contains control character {ch!r}")
        if ch == _PROGRAM_DELIMITER:
            raise GCodeError("'%' is only allowed alone on its own line")


def clean_program(
    lines: Iterable[str], max_line_length: int = DEFAULT_MAX_LINE_LENGTH
) -> list[CleanLine]:
    """Clean every line of a program, dropping blanks.

    Raises GCodeError (with the 1-based source line number) on the first bad line,
    so a file is either fully sendable or rejected before anything is sent.
    """
    cleaned: list[CleanLine] = []
    for line_no, raw in enumerate(lines, start=1):
        if line_no == 1:
            raw = raw.removeprefix(_BOM)
        try:
            text = clean_line(raw)
        except GCodeError as exc:
            raise GCodeError(exc.reason, line_no, raw) from None
        if text.startswith(_SYSTEM_COMMAND):
            raise GCodeError(
                f"'{text}' is a GRBL system command; '$' commands are not allowed in a "
                "streamed file",
                line_no,
                raw,
            )
        if len(text) > max_line_length:
            raise GCodeError(
                f"is {len(text)} characters after cleaning (max {max_line_length})",
                line_no,
                raw,
            )
        if text:
            cleaned.append(CleanLine(line_no, text))
    return cleaned
