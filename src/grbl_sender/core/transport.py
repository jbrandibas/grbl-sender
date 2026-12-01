"""The byte-level link to a GRBL controller.

``Transport`` is the seam between the protocol logic and the outside world. The real
implementation (``SerialTransport``, added in a later slice) wraps pyserial; tests use
``tests/fake_grbl.FakeGrbl``.
"""

from abc import ABC, abstractmethod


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
