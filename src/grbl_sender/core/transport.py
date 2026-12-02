"""The byte-level link to a GRBL controller.

``Transport`` is the seam between the protocol logic and the outside world.
``SerialTransport`` wraps pyserial for the real machine; tests and ``--simulator`` use
``grbl_sender.sim.fake_grbl.FakeGrbl``.
"""

from abc import ABC, abstractmethod
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, NoReturn

import serial
from serial.tools import list_ports as _list_ports

DEFAULT_BAUD_RATE = 115200
# A line longer than this with no line ending is junk (wrong baud rate, noise). Hand it
# up as one line so the buffer can't grow without limit.
MAX_UNTERMINATED_LINE = 1024
_WRITE_TIMEOUT = 1.0  # a USB-serial write that blocks longer than this is a dead link


class TransportError(Exception):
    """The link failed or is closed (for example, the USB cable was unplugged)."""


class Transport(ABC):
    @abstractmethod
    def open(self) -> None:
        """Open the link. On real hardware this resets the board, which then prints its
        welcome line."""

    @abstractmethod
    def close(self) -> None:
        """Close the link. Safe to call more than once."""

    @property
    @abstractmethod
    def is_open(self) -> bool: ...

    @abstractmethod
    def write(self, data: bytes) -> None:
        """Send bytes as-is. Raises TransportError if the link is closed or lost."""

    @abstractmethod
    def read_line(self, timeout: float) -> str | None:
        """Return the next line without its line ending, or None if nothing arrived
        within ``timeout`` seconds. Raises TransportError if the link is closed or lost."""


@dataclass(frozen=True, slots=True)
class PortInfo:
    device: str  # e.g. "COM3"
    description: str  # e.g. "USB-SERIAL CH340 (COM3)"


def list_ports() -> list[PortInfo]:
    """Serial ports Windows currently knows about, sorted by port number."""
    ports = [PortInfo(p.device, p.description or p.device) for p in _list_ports.comports()]
    return sorted(ports, key=lambda p: _port_sort_key(p.device))


def _port_sort_key(device: str) -> tuple[str, int]:
    prefix = device.rstrip("0123456789")
    digits = device[len(prefix) :]
    return (prefix, int(digits) if digits else -1)


# Opens a pyserial port. ``serial.serial_for_url`` accepts plain port names ("COM3") and
# also URLs such as "loop://", which tests use so they never touch a real port.
SerialOpener = Callable[..., Any]


class SerialTransport(Transport):
    """GRBL over a USB serial port at 115200 baud.

    GRBL ends lines with ``\\r\\n``; ``read_line`` splits on ``\\n`` and drops the ``\\r``.
    Partial lines are kept between calls. Any pyserial or OS error closes the port and
    becomes ``TransportError``, which is how an unplugged cable shows up.
    """

    def __init__(
        self,
        port: str,
        baud_rate: int = DEFAULT_BAUD_RATE,
        *,
        opener: SerialOpener = serial.serial_for_url,
    ) -> None:
        self.port = port
        self.baud_rate = baud_rate
        self._opener = opener
        self._serial: Any = None
        self._buffer = bytearray()
        self._timeout: float | None = None

    def open(self) -> None:
        if self._serial is not None:
            return
        try:
            self._serial = self._opener(
                self.port, baudrate=self.baud_rate, timeout=0, write_timeout=_WRITE_TIMEOUT
            )
        except (serial.SerialException, OSError, ValueError) as exc:
            raise TransportError(f"could not open {self.port}: {exc}") from exc
        self._timeout = 0
        self._buffer.clear()

    def close(self) -> None:
        port, self._serial = self._serial, None
        self._buffer.clear()
        if port is not None:
            # Already gone (unplugged) means nothing is left to release.
            with suppress(serial.SerialException, OSError):
                port.close()

    @property
    def is_open(self) -> bool:
        return self._serial is not None and bool(self._serial.is_open)

    def write(self, data: bytes) -> None:
        port = self._require_open()
        try:
            port.write(data)
        except (serial.SerialException, OSError) as exc:
            self._fail(exc)

    def read_line(self, timeout: float) -> str | None:
        port = self._require_open()
        line = self._take_line()
        if line is not None:
            return line
        try:
            self._set_timeout(port, timeout)
            first = port.read(1)  # waits up to ``timeout`` for the first byte
            if first:
                self._buffer += first
                waiting = port.in_waiting
                if waiting:
                    self._buffer += port.read(waiting)
        except (serial.SerialException, OSError) as exc:
            self._fail(exc)
        return self._take_line()

    def _take_line(self) -> str | None:
        """Pop the next complete line from the buffer, skipping blank ones."""
        while True:
            end = self._buffer.find(b"\n")
            if end < 0:
                if len(self._buffer) < MAX_UNTERMINATED_LINE:
                    return None
                end = len(self._buffer)
            raw = bytes(self._buffer[:end]).rstrip(b"\r")
            del self._buffer[: end + 1]
            if raw:
                return raw.decode("ascii", errors="replace")

    def _set_timeout(self, port: Any, timeout: float) -> None:  # noqa: ANN401
        # Changing the timeout is a driver call on Windows, so only do it when needed.
        if timeout != self._timeout:
            port.timeout = timeout
            self._timeout = timeout

    def _require_open(self) -> Any:  # noqa: ANN401
        if self._serial is None:
            raise TransportError("port is closed")
        return self._serial

    def _fail(self, exc: BaseException) -> NoReturn:
        self.close()
        raise TransportError(f"{self.port}: connection lost ({exc})") from exc
