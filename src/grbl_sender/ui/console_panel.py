"""Console: a timestamped log of everything sent and received, a command line with
history, and a real-time burst field."""

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFontDatabase, QKeyEvent, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from grbl_sender.ui.log_format import LogKind, LogLine, StatusFilter, format_timestamp

MAX_LOG_LINES = 5000
MAX_HISTORY = 100

# Colours chosen to stay readable on light and dark backgrounds. None = default text.
KIND_COLOURS: dict[LogKind, str | None] = {
    LogKind.SENT: None,
    LogKind.RECEIVED: None,
    LogKind.STATUS: "#808080",
    LogKind.ERROR: "#e53935",
    LogKind.ALARM: "#e53935",
    LogKind.REFUSED: "#fb8c00",
    LogKind.NOTE: "#1e88e5",
    LogKind.CONNECTION: "#1e88e5",
}


class HistoryLineEdit(QLineEdit):
    """A line edit with shell-style Up/Down history."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.history: list[str] = []
        self._index = 0

    def remember(self, text: str) -> None:
        if text and (not self.history or self.history[-1] != text):
            self.history.append(text)
            del self.history[:-MAX_HISTORY]
        self._index = len(self.history)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 (Qt override)
        if event.key() == Qt.Key.Key_Up and self.history:
            self._index = max(0, self._index - 1)
            self.setText(self.history[self._index])
        elif event.key() == Qt.Key.Key_Down and self.history:
            self._index = min(len(self.history), self._index + 1)
            self.setText(self.history[self._index] if self._index < len(self.history) else "")
        else:
            super().keyPressEvent(event)


class ConsolePanel(QGroupBox):
    line_submitted = Signal(str)
    burst_submitted = Signal(str)
    status_filter_changed = Signal(object)  # StatusFilter

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Console", parent)
        mono = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setFont(mono)
        self.log.setMaximumBlockCount(MAX_LOG_LINES)
        self.log.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)

        self.status_filter = QComboBox()
        for option in StatusFilter:
            self.status_filter.addItem(option.value, option)
        self.status_filter.setCurrentIndex(self.status_filter.findData(StatusFilter.CHANGES))
        self.status_filter.currentIndexChanged.connect(
            lambda _: self.status_filter_changed.emit(self.status_filter.currentData())
        )
        self.clear_button = QPushButton("Clear")
        self.clear_button.clicked.connect(self.log.clear)
        self.save_button = QPushButton("Save log…")
        self.save_button.clicked.connect(self._save_log)

        top = QHBoxLayout()
        top.addWidget(QLabel("Status reports:"))
        top.addWidget(self.status_filter)
        top.addStretch(1)
        top.addWidget(self.clear_button)
        top.addWidget(self.save_button)

        self.input = HistoryLineEdit()
        self.input.setFont(mono)
        self.input.setPlaceholderText("Command, e.g. $$ or G0 X10. ? ! ~ alone send real-time.")
        self.input.returnPressed.connect(self._submit_line)
        self.send_button = QPushButton("Send")
        self.send_button.clicked.connect(self._submit_line)
        line_row = QHBoxLayout()
        line_row.addWidget(self.input, 1)
        line_row.addWidget(self.send_button)

        self.burst = QLineEdit()
        self.burst.setFont(mono)
        self.burst.setPlaceholderText("Real-time bytes in one write, e.g. !?  or  0x85 ?")
        self.burst.returnPressed.connect(self._submit_burst)
        self.burst_button = QPushButton("Send burst")
        self.burst_button.clicked.connect(self._submit_burst)
        burst_row = QHBoxLayout()
        burst_row.addWidget(QLabel("Burst:"))
        burst_row.addWidget(self.burst, 1)
        burst_row.addWidget(self.burst_button)

        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.log, 1)
        layout.addLayout(line_row)
        layout.addLayout(burst_row)

    def set_input_enabled(self, enabled: bool) -> None:
        for widget in (self.input, self.send_button, self.burst, self.burst_button):
            widget.setEnabled(enabled)

    def append(self, line: LogLine, timestamp: float) -> None:
        """Add a line. Keeps following the end unless the operator has scrolled up."""
        bar = self.log.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum() - 2
        fmt = QTextCharFormat()
        colour = KIND_COLOURS.get(line.kind)
        if colour is not None:
            fmt.setForeground(QColor(colour))
        cursor = QTextCursor(self.log.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if not self.log.document().isEmpty():
            cursor.insertBlock()
        cursor.insertText(f"{format_timestamp(timestamp)}  {line.text}", fmt)
        if at_bottom:
            bar.setValue(bar.maximum())

    def text(self) -> str:
        return self.log.toPlainText()

    def _submit_line(self) -> None:
        text = self.input.text()
        if not text.strip():
            return
        self.input.remember(text)
        self.input.clear()
        self.line_submitted.emit(text)

    def _submit_burst(self) -> None:
        text = self.burst.text()
        if text.strip():
            self.burst_submitted.emit(text)  # kept in the field: air tests repeat bursts

    def _save_log(self) -> None:
        default = f"grbl-log-{datetime.now():%Y%m%d-%H%M%S}.txt"
        path, _ = QFileDialog.getSaveFileName(self, "Save console log", default, "Text (*.txt)")
        if path:
            Path(path).write_text(self.text() + "\n", encoding="utf-8")
