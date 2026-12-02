"""Main window: port selection, connect/disconnect, machine status, real-time buttons,
and the console.

Everything here runs on the UI thread. Commands go to the session worker through
``SessionController``, and its events come back as signals. This window never touches the
serial port (CLAUDE.md rule 2).
"""

import time
from collections.abc import Callable
from enum import Enum, auto

from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QComboBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from grbl_sender.core.protocol import (
    CYCLE_START,
    FEED_HOLD,
    JOG_CANCEL,
    SOFT_RESET,
    STATUS_QUERY,
    Feedback,
)
from grbl_sender.core.session import (
    DEFAULT_POLL_INTERVAL,
    FAST_POLL_INTERVAL,
    Connected,
    ConnectFailed,
    ConsoleInputError,
    Disconnected,
    MachineChanged,
    Received,
    Refused,
    SessionEvent,
    StatusStale,
    is_unlock_command,
    parse_realtime_burst,
    prepare_console_line,
    settings_reset_scope,
)
from grbl_sender.core.transport import PortInfo
from grbl_sender.ui.console_panel import ConsolePanel
from grbl_sender.ui.log_format import LogFormatter, StatusFilter
from grbl_sender.ui.status_panel import StatusPanel
from grbl_sender.ui.worker import SessionController, TransportFactory

PortLister = Callable[[], list[PortInfo]]

UNLOCK_WARNING = (
    "Unlock ($X) clears the alarm lock without homing.\n\n"
    "The machine's position may be wrong, and moves can run into the limits. "
    "Home ($H) instead if you can.\n\nUnlock anyway?"
)
SOFT_RESET_TOOLTIP = (
    "Software reset (0x18). Stops GRBL, but it is not an emergency stop: "
    "the machine's hardware e-stop is the safety device."
)


def settings_reset_warning(command: str, erased: tuple[str, ...]) -> str:
    """Dialog text for ``$RST=...``. Deliberately blunter than the ``$X`` warning."""
    items = "\n".join(f"  •  {item}" for item in erased)
    return (
        f"{command} PERMANENTLY ERASES this from the controller:\n\n{items}\n\n"
        "This cannot be undone from the sender. If the settings are wrong afterwards, "
        "the machine can move the wrong distance, at the wrong speed, or past its limits.\n\n"
        "Before you continue, make sure your $$ and $# output is saved in "
        "docs/MACHINE-SETTINGS.md so you can put it back.\n\n"
        "Erase it now?"
    )


def port_label(port: PortInfo) -> str:
    if port.description in ("", port.device):
        return port.device
    return f"{port.device}: {port.description}"


class Link(Enum):
    DISCONNECTED = auto()
    CONNECTING = auto()
    CONNECTED = auto()


class MainWindow(QMainWindow):
    def __init__(
        self,
        port_lister: PortLister,
        transport_factory: TransportFactory,
        *,
        title_suffix: str = "",
    ) -> None:
        super().__init__()
        self.setWindowTitle(f"GRBL Sender{title_suffix}")
        self.resize(1100, 700)
        self._list_ports = port_lister
        self._formatter = LogFormatter()
        self._link = Link.DISCONNECTED
        self._version_text = ""
        self._machine = None
        self._stale = False

        self.controller = SessionController(transport_factory, self)
        self.controller.event.connect(self._on_event)

        self.status_panel = StatusPanel()
        self.console = ConsolePanel()
        self.console.line_submitted.connect(self._on_line_submitted)
        self.console.burst_submitted.connect(self._on_burst_submitted)
        self.console.status_filter_changed.connect(self._on_status_filter_changed)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.addWidget(self.status_panel)
        left_layout.addWidget(self._build_realtime_box())
        left_layout.addStretch(1)

        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(self.console)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([330, 770])

        central = QWidget()
        layout = QVBoxLayout(central)
        layout.addLayout(self._build_connection_bar())
        layout.addWidget(splitter, 1)
        self.setCentralWidget(central)

        self.refresh_ports()
        self._set_link(Link.DISCONNECTED)

    # --- Layout -------------------------------------------------------------------------

    def _build_connection_bar(self) -> QHBoxLayout:
        self.port_combo = QComboBox()
        self.port_combo.setMinimumWidth(260)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.refresh_ports)
        self.connect_button = QPushButton("Connect")
        self.connect_button.clicked.connect(self._on_connect_clicked)
        self.poll_combo = QComboBox()
        self.poll_combo.addItem("200 ms", DEFAULT_POLL_INTERVAL)
        self.poll_combo.addItem("100 ms", FAST_POLL_INTERVAL)
        self.poll_combo.currentIndexChanged.connect(
            lambda _: self.controller.set_poll_interval(self.poll_combo.currentData())
        )
        self.connection_label = QLabel()

        bar = QHBoxLayout()
        bar.addWidget(QLabel("Port:"))
        bar.addWidget(self.port_combo)
        bar.addWidget(self.refresh_button)
        bar.addWidget(self.connect_button)
        bar.addSpacing(16)
        bar.addWidget(QLabel("Status poll:"))
        bar.addWidget(self.poll_combo)
        bar.addSpacing(16)
        bar.addWidget(self.connection_label, 1)
        return bar

    def _build_realtime_box(self) -> QGroupBox:
        box = QGroupBox("Real-time")
        self.status_button = QPushButton("Status  ?")
        self.hold_button = QPushButton("Feed hold  !")
        self.start_button = QPushButton("Cycle start  ~")
        self.jog_cancel_button = QPushButton("Jog cancel")
        self.reset_button = QPushButton("Soft reset")
        self.reset_button.setToolTip(SOFT_RESET_TOOLTIP)
        buttons = (
            (self.status_button, STATUS_QUERY),
            (self.hold_button, FEED_HOLD),
            (self.start_button, CYCLE_START),
            (self.jog_cancel_button, JOG_CANCEL),
            (self.reset_button, SOFT_RESET),
        )
        grid = QGridLayout(box)
        for i, (button, data) in enumerate(buttons):
            button.clicked.connect(lambda _=False, d=data: self.controller.send_realtime(d))
            grid.addWidget(button, i // 2, i % 2)
        self.realtime_buttons = [b for b, _ in buttons]
        return box

    # --- Connection ---------------------------------------------------------------------

    def refresh_ports(self) -> None:
        current = self.port_combo.currentData()
        self.port_combo.clear()
        for port in self._list_ports():
            self.port_combo.addItem(port_label(port), port.device)
        index = self.port_combo.findData(current)
        if index >= 0:
            self.port_combo.setCurrentIndex(index)
        self._update_controls()

    def _on_connect_clicked(self) -> None:
        if self._link is Link.DISCONNECTED:
            port = self.port_combo.currentData()
            if port is None:
                return
            self._set_link(Link.CONNECTING, f"Connecting to {port}…")
            self.controller.open(port)
        else:
            self.controller.close()

    def _set_link(self, link: Link, message: str = "", *, error: bool = False) -> None:
        self._link = link
        if link is not Link.CONNECTED:
            self._version_text = ""
        if link is Link.DISCONNECTED:
            self._machine, self._stale = None, False
            self.status_panel.show_machine(None)
        self.connection_label.setText(message or link.name.capitalize())
        self.connection_label.setStyleSheet("color: #e53935;" if error else "")
        self._update_controls()

    def _update_controls(self) -> None:
        disconnected = self._link is Link.DISCONNECTED
        connected = self._link is Link.CONNECTED
        self.port_combo.setEnabled(disconnected)
        self.refresh_button.setEnabled(disconnected)
        self.connect_button.setEnabled(not disconnected or self.port_combo.count() > 0)
        self.connect_button.setText(
            {Link.DISCONNECTED: "Connect", Link.CONNECTING: "Cancel"}.get(self._link, "Disconnect")
        )
        for button in self.realtime_buttons:
            button.setEnabled(connected)
        self.console.set_input_enabled(connected)

    # --- Events from the worker ---------------------------------------------------------

    def _on_event(self, event: SessionEvent, timestamp: float) -> None:
        line = self._formatter.format(event)
        if line is not None:
            self.console.append(line, timestamp)
        match event:
            case Connected(welcome=welcome):
                self._version_text = welcome
                self._set_link(Link.CONNECTED, f"Connected: {welcome}")
            case ConnectFailed(reason=reason):
                self._set_link(Link.DISCONNECTED, f"Connect failed: {reason}", error=True)
            case Disconnected(reason=reason, expected=expected):
                if expected:
                    self._set_link(Link.DISCONNECTED, "Disconnected")
                else:
                    self._set_link(Link.DISCONNECTED, f"Connection lost: {reason}", error=True)
            case MachineChanged(machine=machine):
                self._machine = machine
                self.status_panel.show_machine(machine, stale=self._stale)
            case StatusStale(stale=stale):
                self._stale = stale
                self.status_panel.show_machine(self._machine, stale=stale)
            case Received(response=Feedback(kind="VER", text=text)):
                self.connection_label.setText(f"Connected: {self._version_text}  [VER:{text}]")

    # --- Console ------------------------------------------------------------------------

    def confirm_unlock(self) -> bool:
        """Ask before ``$X``, as the spec requires for the Unlock button. Tests replace it."""
        answer = QMessageBox.warning(
            self,
            "Unlock without homing?",
            UNLOCK_WARNING,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def confirm_settings_reset(self, command: str, erased: tuple[str, ...]) -> bool:
        """Ask before ``$RST=$``, ``$RST=#`` or ``$RST=*``. Cancel is the default, and
        the confirm button names the action. Tests replace it."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle(f"Erase GRBL settings ({command})?")
        box.setText(settings_reset_warning(command, erased))
        erase = box.addButton(f"Erase ({command})", QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        return box.clickedButton() is erase

    def _on_line_submitted(self, text: str) -> None:
        if is_unlock_command(text) and not self.confirm_unlock():
            self._log_local(Refused(text.strip(), "unlock cancelled"))
            return
        if (erased := settings_reset_scope(text)) is not None:
            command = prepare_console_line(text)
            if not self.confirm_settings_reset(command, erased):
                self._log_local(Refused(command, "settings reset cancelled"))
                return
        self.controller.send_line(text)

    def _on_burst_submitted(self, text: str) -> None:
        try:
            data = parse_realtime_burst(text)
        except ConsoleInputError as exc:
            self._log_local(Refused(text.strip(), str(exc)))
            return
        self.controller.send_realtime(data)

    def _on_status_filter_changed(self, status_filter: StatusFilter) -> None:
        self._formatter.status_filter = status_filter

    def _log_local(self, event: SessionEvent) -> None:
        line = self._formatter.format(event)
        if line is not None:
            self.console.append(line, time.time())

    # --- Shutdown -----------------------------------------------------------------------

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 (Qt override)
        self.controller.shutdown()
        super().closeEvent(event)
