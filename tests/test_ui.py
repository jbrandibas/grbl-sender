"""UI tests: the real worker thread and window against the threaded fake. Offscreen."""

import pytest

from grbl_sender.core.protocol import FEED_HOLD, SOFT_RESET
from grbl_sender.core.session import (
    Connected,
    ConnectFailed,
    Disconnected,
    Received,
)
from grbl_sender.core.transport import PortInfo, TransportError
from grbl_sender.sim import SIMULATOR_PORT
from grbl_sender.sim.fake_grbl import FakeGrbl
from grbl_sender.sim.threaded_fake import ThreadedFakeGrbl
from grbl_sender.ui.main_window import MainWindow
from grbl_sender.ui.worker import SessionController

WAIT_MS = 3000


def fast_fake(**kwargs) -> ThreadedFakeGrbl:
    return ThreadedFakeGrbl(FakeGrbl(**kwargs), line_time=0.002, decel_time=0.05)


class Recorder:
    def __init__(self, controller: SessionController) -> None:
        self.events = []
        controller.event.connect(lambda event, _ts: self.events.append(event))

    def of(self, kind):
        return [e for e in self.events if isinstance(e, kind)]


@pytest.fixture
def controller_for(qtbot):
    made = []

    def make(factory):
        controller = SessionController(factory)
        made.append(controller)
        return controller, Recorder(controller)

    yield make
    for controller in made:
        controller.shutdown()
        assert not controller.is_running


# --- Worker and controller ------------------------------------------------------------


def test_controller_connects_and_runs_console_lines(qtbot, controller_for):
    fake = fast_fake()
    controller, rec = controller_for(lambda port: fake)
    controller.open("ANY")
    qtbot.waitUntil(lambda: bool(rec.of(Connected)), timeout=WAIT_MS)
    qtbot.waitUntil(lambda: fake.fake.received_lines[-1:] == ["$I"], timeout=WAIT_MS)
    qtbot.wait(300)  # let a status report arrive so the state is known
    controller.send_line("$$")
    qtbot.waitUntil(lambda: any(e.reply_to == "$$" for e in rec.of(Received)), timeout=WAIT_MS)


def test_controller_reports_unplug(qtbot, controller_for):
    fake = fast_fake()
    controller, rec = controller_for(lambda port: fake)
    controller.open("ANY")
    qtbot.waitUntil(lambda: bool(rec.of(Connected)), timeout=WAIT_MS)
    with fake.locked() as f:
        f.unplug()
    qtbot.waitUntil(lambda: bool(rec.of(Disconnected)), timeout=WAIT_MS)
    assert not rec.of(Disconnected)[0].expected


def test_controller_reports_a_factory_failure(qtbot, controller_for):
    def factory(port):
        raise TransportError(f"could not open {port}")

    controller, rec = controller_for(factory)
    controller.open("COM99")
    qtbot.waitUntil(lambda: bool(rec.of(ConnectFailed)), timeout=WAIT_MS)
    assert "COM99" in rec.of(ConnectFailed)[0].reason


def test_controller_closes_the_port_on_shutdown(qtbot, controller_for):
    fake = fast_fake()
    controller, rec = controller_for(lambda port: fake)
    controller.open("ANY")
    qtbot.waitUntil(lambda: bool(rec.of(Connected)), timeout=WAIT_MS)
    controller.shutdown()
    assert not controller.is_running
    assert not fake.is_open


def test_controller_survives_a_crash_in_the_transport(qtbot, controller_for):
    class Broken(ThreadedFakeGrbl):
        def read_line(self, timeout):
            raise RuntimeError("bug")

    fake = Broken(FakeGrbl())
    controller, rec = controller_for(lambda port: fake)
    controller.open("ANY")
    qtbot.waitUntil(lambda: bool(rec.of(Disconnected)), timeout=WAIT_MS)
    assert "internal error" in rec.of(Disconnected)[0].reason
    assert controller.is_running  # the thread is still there for the next connect


# --- Main window ----------------------------------------------------------------------


@pytest.fixture
def window(qtbot):
    fakes: list[ThreadedFakeGrbl] = []

    def factory(port):
        fake = fast_fake(start_in_alarm=True)
        fakes.append(fake)
        return fake

    win = MainWindow(lambda: [PortInfo(SIMULATOR_PORT, "Simulated")], factory)
    win.fakes = fakes
    qtbot.addWidget(win)
    yield win
    win.close()
    assert not win.controller.is_running


def connect(qtbot, win: MainWindow) -> None:
    win.connect_button.click()
    qtbot.waitUntil(lambda: win.status_panel.state_label.text().strip() == "Alarm", timeout=WAIT_MS)


def log_has(win: MainWindow, text: str) -> bool:
    return text in win.console.text()


def test_controls_follow_the_connection(qtbot, window):
    assert not window.console.input.isEnabled()
    assert not any(b.isEnabled() for b in window.realtime_buttons)
    assert window.connect_button.text() == "Connect"
    connect(qtbot, window)
    assert window.connect_button.text() == "Disconnect"
    assert window.console.input.isEnabled()
    assert all(b.isEnabled() for b in window.realtime_buttons)
    assert not window.port_combo.isEnabled()
    assert "Grbl 1.1h" in window.connection_label.text()

    window.connect_button.click()
    qtbot.waitUntil(lambda: window.connect_button.text() == "Connect", timeout=WAIT_MS)
    assert not window.console.input.isEnabled()
    assert window.status_panel.state_label.text().strip() == "Not connected"
    assert not window.fakes[0].is_open


def test_console_logs_sent_and_received_lines(qtbot, window):
    connect(qtbot, window)
    window.console.input.setText("$$")
    window.console.input.returnPressed.emit()
    qtbot.waitUntil(lambda: log_has(window, "<< ok  [$$]"), timeout=WAIT_MS)
    assert log_has(window, ">> $$")
    assert log_has(window, "<< $110=")
    assert window.console.input.history == ["$$"]


def test_gcode_in_alarm_is_refused_with_a_reason(qtbot, window):
    connect(qtbot, window)
    window.console.line_submitted.emit("G0 X10")
    qtbot.waitUntil(lambda: log_has(window, "!! not sent: G0X10"), timeout=WAIT_MS)
    assert window.fakes[0].fake.received_lines == ["$I"]


def test_unlock_asks_first_and_can_be_cancelled(qtbot, window):
    connect(qtbot, window)
    asked = []
    window.confirm_unlock = lambda: asked.append(True) or False
    window.console.line_submitted.emit("$x")
    assert asked
    assert log_has(window, "unlock cancelled")
    qtbot.wait(100)
    assert "$X" not in window.fakes[0].fake.received_lines


def test_confirmed_unlock_goes_to_idle(qtbot, window):
    connect(qtbot, window)
    window.confirm_unlock = lambda: True
    window.console.line_submitted.emit("$X")
    qtbot.waitUntil(
        lambda: window.status_panel.state_label.text().strip() == "Idle", timeout=WAIT_MS
    )


def test_realtime_buttons_and_burst(qtbot, window):
    connect(qtbot, window)
    fake = window.fakes[0]
    window.hold_button.click()
    qtbot.waitUntil(lambda: FEED_HOLD in fake.fake.realtime_received, timeout=WAIT_MS)
    assert log_has(window, ">> ! (feed hold)")

    window.console.burst.setText("not realtime")
    window.console.burst.returnPressed.emit()
    assert log_has(window, "!! not sent: not realtime")

    window.console.burst.setText("~?")
    window.console.burst.returnPressed.emit()
    qtbot.waitUntil(lambda: log_has(window, ">> ~ ? (cycle start, status query)"), timeout=WAIT_MS)

    window.reset_button.click()
    qtbot.waitUntil(lambda: SOFT_RESET in fake.fake.realtime_received, timeout=WAIT_MS)
    assert window.reset_button.text() == "Soft reset"  # spec: never labelled "E-stop"
    assert "not an emergency stop" in window.reset_button.toolTip()


def test_unplug_marks_disconnected(qtbot, window):
    connect(qtbot, window)
    with window.fakes[0].locked() as f:
        f.unplug()
    qtbot.waitUntil(lambda: window.connect_button.text() == "Connect", timeout=WAIT_MS)
    assert "Connection lost" in window.connection_label.text()
    assert log_has(window, "== connection lost")
    assert not window.console.input.isEnabled()


def test_status_filter_all_logs_every_report(qtbot, window):
    connect(qtbot, window)
    window.console.status_filter.setCurrentIndex(window.console.status_filter.findText("All"))
    before = window.console.text().count("<< <Alarm")
    qtbot.waitUntil(lambda: window.console.text().count("<< <Alarm") >= before + 2, timeout=WAIT_MS)


def test_poll_selector_offers_200_and_100_ms(window):
    assert [window.poll_combo.itemText(i) for i in range(window.poll_combo.count())] == [
        "200 ms",
        "100 ms",
    ]
    assert window.poll_combo.currentText() == "200 ms"


def test_simulator_window_builds(qtbot):
    from grbl_sender.app import build_window

    win = build_window(simulator=True)
    qtbot.addWidget(win)
    assert "simulator" in win.windowTitle()
    assert win.port_combo.currentData() == SIMULATOR_PORT
    win.close()


def test_connecting_is_logged_with_a_timestamp(qtbot, window):
    connect(qtbot, window)
    log = window.console.text()
    assert log.index("== connecting") < log.index("== connected")


def test_stale_status_greys_out_the_state(qtbot, window):
    import time

    from grbl_sender.core.session import StatusStale

    connect(qtbot, window)
    window._on_event(StatusStale(True, 2.0), time.time())
    assert window.status_panel.state_label.text().strip() == "Alarm (no reports)"
    window._on_event(StatusStale(False, 0.0), time.time())
    assert window.status_panel.state_label.text().strip() == "Alarm"


def test_poll_interval_reaches_the_session(qtbot, controller_for):
    from grbl_sender.core.protocol import STATUS_QUERY

    fake = fast_fake()
    controller, rec = controller_for(lambda port: fake)
    controller.open("ANY")
    qtbot.waitUntil(lambda: bool(rec.of(Connected)), timeout=WAIT_MS)

    def polls_in(seconds):
        with fake.locked() as f:
            start = f.realtime_received.count(STATUS_QUERY)
        qtbot.wait(int(seconds * 1000))
        with fake.locked() as f:
            return f.realtime_received.count(STATUS_QUERY) - start

    slow = polls_in(1.0)  # about 5 at 200 ms
    controller.set_poll_interval(0.1)
    qtbot.wait(150)
    fast = polls_in(1.0)  # about 10 at 100 ms
    assert slow <= 6 and fast >= 8, (slow, fast)


# --- Settings resets ------------------------------------------------------------------


def test_settings_reset_asks_and_can_be_cancelled(qtbot, window):
    connect(qtbot, window)
    asked = []
    window.confirm_unlock = lambda: True
    window.confirm_settings_reset = lambda command, erased: asked.append(command) or False
    window.console.line_submitted.emit(" $rst=* ")
    assert asked == ["$RST=*"]
    assert log_has(window, "!! not sent: $RST=*: settings reset cancelled")
    window.console.line_submitted.emit("$$")
    qtbot.waitUntil(lambda: log_has(window, "<< ok  [$$]"), timeout=WAIT_MS)
    assert not any(line.startswith("$RST") for line in window.fakes[0].fake.received_lines)


@pytest.mark.parametrize("command", ["$RST=$", "$RST=#", "$RST=*"])
def test_confirmed_settings_reset_is_sent(qtbot, window, command):
    connect(qtbot, window)
    window.confirm_settings_reset = lambda c, erased: True
    window.console.line_submitted.emit(command)
    qtbot.waitUntil(lambda: log_has(window, f"<< ok  [{command}]"), timeout=WAIT_MS)


def test_settings_reset_warning_text():
    from grbl_sender.core.session import SETTINGS_RESETS
    from grbl_sender.ui.main_window import UNLOCK_WARNING, settings_reset_warning

    text = settings_reset_warning("$RST=*", SETTINGS_RESETS["$RST=*"])
    assert "PERMANENTLY ERASES" in text
    assert "cannot be undone" in text
    assert "docs/MACHINE-SETTINGS.md" in text
    for item in SETTINGS_RESETS["$RST=*"]:
        assert item in text
    assert "PERMANENTLY" not in UNLOCK_WARNING
