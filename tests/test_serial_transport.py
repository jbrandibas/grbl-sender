"""SerialTransport tests. No real port is opened: pyserial's in-memory ``loop://`` URL
echoes writes back as reads, and a stub port simulates driver errors (unplugged cable)."""

import pytest
import serial
from serial.tools import list_ports_common

from grbl_sender.core import transport as transport_module
from grbl_sender.core.transport import (
    MAX_UNTERMINATED_LINE,
    PortInfo,
    SerialTransport,
    TransportError,
    list_ports,
)


def loop() -> SerialTransport:
    t = SerialTransport("loop://")
    t.open()
    return t


def test_opens_and_closes_loopback():
    t = loop()
    assert t.is_open
    t.close()
    assert not t.is_open
    t.close()  # safe twice


def test_reads_lines_without_line_endings():
    t = loop()
    t.write(b"Grbl 1.1h ['$' for help]\r\nok\r\n")
    assert t.read_line(0.1) == "Grbl 1.1h ['$' for help]"
    assert t.read_line(0.1) == "ok"
    assert t.read_line(0.01) is None


def test_partial_line_is_kept_until_it_ends():
    t = loop()
    t.write(b"<Idle|MPos:0.000")
    assert t.read_line(0.02) is None
    t.write(b",0.000,0.000>\r\n")
    assert t.read_line(0.1) == "<Idle|MPos:0.000,0.000,0.000>"


def test_blank_lines_are_skipped():
    t = loop()
    t.write(b"\r\n\r\nok\r\n")
    assert t.read_line(0.1) == "ok"


def test_bare_newline_endings_work():
    t = loop()
    t.write(b"ok\nerror:20\n")
    assert [t.read_line(0.1), t.read_line(0.1)] == ["ok", "error:20"]


def test_endless_junk_is_returned_in_chunks():
    t = loop()
    t.write(b"x" * (MAX_UNTERMINATED_LINE + 10))
    line = t.read_line(0.1)
    assert line is not None and len(line) >= MAX_UNTERMINATED_LINE


def test_non_ascii_bytes_do_not_crash():
    t = loop()
    t.write(b"\xff\xfeok\r\n")
    assert t.read_line(0.1).endswith("ok")


def test_read_and_write_when_closed_raise():
    t = SerialTransport("loop://")
    with pytest.raises(TransportError):
        t.write(b"?")
    with pytest.raises(TransportError):
        t.read_line(0)


def test_open_failure_becomes_transport_error():
    def opener(*args, **kwargs):
        raise serial.SerialException("could not open port 'COM99'")

    t = SerialTransport("COM99", opener=opener)
    with pytest.raises(TransportError, match="COM99"):
        t.open()
    assert not t.is_open


def test_opens_at_115200_with_write_timeout():
    seen = {}

    def opener(port, **kwargs):
        seen.update(kwargs, port=port)
        return StubPort()

    SerialTransport("COM3", opener=opener).open()
    assert seen["port"] == "COM3"
    assert seen["baudrate"] == 115200
    assert seen["write_timeout"] > 0


class StubPort:
    """Minimal pyserial stand-in whose read/write can be made to fail like an unplug."""

    def __init__(self) -> None:
        self.is_open = True
        self.timeout = 0
        self.fail_with: Exception | None = None
        self.closed = False

    def write(self, data):
        if self.fail_with:
            raise self.fail_with
        return len(data)

    def read(self, size):
        if self.fail_with:
            raise self.fail_with
        return b""

    @property
    def in_waiting(self):
        return 0

    def close(self):
        self.closed = True
        if self.fail_with:
            raise self.fail_with


def stub_transport() -> tuple[SerialTransport, StubPort]:
    port = StubPort()
    t = SerialTransport("COM3", opener=lambda *a, **k: port)
    t.open()
    return t, port


def test_unplug_during_read_closes_and_raises():
    t, port = stub_transport()
    port.fail_with = serial.SerialException("ClearCommError failed")
    with pytest.raises(TransportError, match="connection lost"):
        t.read_line(0.01)
    assert not t.is_open
    assert port.closed


def test_unplug_during_write_closes_and_raises():
    t, port = stub_transport()
    port.fail_with = OSError("device not ready")
    with pytest.raises(TransportError):
        t.write(b"?")
    assert not t.is_open


def test_write_timeout_is_a_lost_link():
    t, port = stub_transport()
    port.fail_with = serial.SerialTimeoutException("Write timeout")
    with pytest.raises(TransportError):
        t.write(b"G0X1\n")


def test_list_ports_sorts_numerically(monkeypatch):
    def info(device, description):
        p = list_ports_common.ListPortInfo(device, skip_link_detection=True)
        p.description = description
        return p

    monkeypatch.setattr(
        transport_module._list_ports,
        "comports",
        lambda: [info("COM10", "USB-SERIAL CH340 (COM10)"), info("COM3", ""), info("COM1", "x")],
    )
    assert list_ports() == [
        PortInfo("COM1", "x"),
        PortInfo("COM3", "COM3"),
        PortInfo("COM10", "USB-SERIAL CH340 (COM10)"),
    ]
