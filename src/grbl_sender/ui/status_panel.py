"""Machine status: state, work and machine positions, feed and spindle, last alarm."""

from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QGridLayout, QGroupBox, QLabel, QVBoxLayout, QWidget

from grbl_sender.core.grbl_codes import alarm_message
from grbl_sender.core.machine import MachineState

AXES = ("X", "Y", "Z")

# Background colours for the state badge. Mid-tones with white text read in light and
# dark themes alike.
STATE_COLOURS = {
    "Idle": "#2e7d32",
    "Run": "#1565c0",
    "Jog": "#1565c0",
    "Home": "#1565c0",
    "Hold": "#ef6c00",
    "Door": "#ef6c00",
    "Check": "#6a1b9a",
    "Sleep": "#546e7a",
    "Alarm": "#c62828",
}
_UNKNOWN_COLOUR = "#757575"


def state_text(machine: MachineState | None, *, stale: bool = False) -> str:
    if machine is None:
        return "Not connected"
    if stale:
        return f"{state_text(machine)} (no reports)"
    if machine.state is None:
        return "Unknown"
    if machine.substate is None:
        return machine.state
    return f"{machine.state}:{machine.substate}"


def format_axis(value: float | None) -> str:
    return "—" if value is None else f"{value:.3f}"


class StatusPanel(QGroupBox):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Machine", parent)
        mono = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)

        self.state_label = QLabel()
        badge_font = QFont(self.font())
        badge_font.setPointSize(badge_font.pointSize() + 6)
        badge_font.setBold(True)
        self.state_label.setFont(badge_font)
        self.state_label.setMinimumHeight(44)

        grid = QGridLayout()
        grid.addWidget(QLabel(""), 0, 0)
        grid.addWidget(QLabel("<b>Work</b>"), 0, 1)
        grid.addWidget(QLabel("<b>Machine</b>"), 0, 2)
        self.work_labels: dict[str, QLabel] = {}
        self.machine_labels: dict[str, QLabel] = {}
        for row, axis in enumerate(AXES, start=1):
            grid.addWidget(QLabel(f"<b>{axis}</b>"), row, 0)
            for column, labels in ((1, self.work_labels), (2, self.machine_labels)):
                label = QLabel()
                label.setFont(mono)
                label.setMinimumWidth(90)
                grid.addWidget(label, row, column)
                labels[axis] = label

        self.feed_label = QLabel()
        self.spindle_label = QLabel()
        grid.addWidget(QLabel("<b>Feed</b>"), 4, 0)
        grid.addWidget(self.feed_label, 4, 1, 1, 2)
        grid.addWidget(QLabel("<b>Spindle</b>"), 5, 0)
        grid.addWidget(self.spindle_label, 5, 1, 1, 2)

        self.alarm_label = QLabel()
        self.alarm_label.setWordWrap(True)
        self.lock_label = QLabel("Locked after a limit alarm. Soft reset to continue.")
        self.lock_label.setWordWrap(True)
        self.lock_label.setStyleSheet("color: #c62828; font-weight: bold;")

        layout = QVBoxLayout(self)
        layout.addWidget(self.state_label)
        layout.addLayout(grid)
        layout.addWidget(self.alarm_label)
        layout.addWidget(self.lock_label)
        self.show_machine(None)

    def show_machine(self, machine: MachineState | None, *, stale: bool = False) -> None:
        """Show a snapshot, or ``None`` for "not connected". ``stale`` greys the state
        out: status reports have stopped, so it may no longer be true."""
        text = state_text(machine, stale=stale)
        state = machine.state if machine is not None and not stale else None
        colour = STATE_COLOURS.get(state or "", _UNKNOWN_COLOUR)
        self.state_label.setText(f"  {text}")
        self.state_label.setStyleSheet(
            f"background-color: {colour}; color: white; border-radius: 4px; padding: 4px;"
        )
        m = machine or MachineState()
        for i, axis in enumerate(AXES):
            self.work_labels[axis].setText(format_axis(_axis(m.wpos, i)))
            self.machine_labels[axis].setText(format_axis(_axis(m.mpos, i)))
        self.feed_label.setText("—" if m.feed is None else f"{m.feed:g} mm/min")
        self.spindle_label.setText("—" if m.spindle is None else f"{m.spindle:g} RPM")
        if m.last_alarm_code is not None:
            self.alarm_label.setText(
                f"Last alarm {m.last_alarm_code}: {alarm_message(m.last_alarm_code)}"
            )
            self.alarm_label.setVisible(True)
        else:
            self.alarm_label.setVisible(False)
        self.lock_label.setVisible(m.needs_reset)


def _axis(values: tuple[float, ...] | None, index: int) -> float | None:
    if values is None or index >= len(values):
        return None
    return values[index]
