"""Filterable routing diagnostics."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QHeaderView, QHBoxLayout, QLabel, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from esp32cubemx.core.contracts import Diagnostic, DiagnosticSeverity


SEVERITY_NAMES = {
    DiagnosticSeverity.ERROR: "错误", DiagnosticSeverity.WARNING: "警告", DiagnosticSeverity.INFO: "提示",
}


class DiagnosticsPanel(QWidget):
    gpio_jump_requested = Signal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._diagnostics = []
        self.summary = QLabel()
        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setHeaderLabels(["级别", "规则", "引脚 / 外设", "诊断", "建议"])
        self.tree.setWordWrap(True)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        # Leave most of the width for messages, even when a rule ID is long.
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.resizeSection(1, 198)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.resizeSection(2, 98)
        for column in (3, 4):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        self.tree.itemDoubleClicked.connect(self._jump)
        box = QHBoxLayout()
        box.addWidget(self.summary)
        box.addStretch(1)
        self.filters = {}
        for severity in DiagnosticSeverity:
            check = QCheckBox(SEVERITY_NAMES[severity])
            check.setChecked(True)
            self.filters[severity] = check
            check.toggled.connect(self._refresh)
            box.addWidget(check)
        layout = QVBoxLayout(self)
        layout.addLayout(box)
        layout.addWidget(self.tree)
        self._refresh()

    def set_diagnostics(self, diagnostics: list[Diagnostic]) -> None:
        self._diagnostics = list(diagnostics)
        self._refresh()

    def _refresh(self):
        counts = {s: 0 for s in DiagnosticSeverity}
        self.tree.clear()
        for diag in self._diagnostics:
            counts[diag.severity] += 1
            if not self.filters[diag.severity].isChecked():
                continue
            location = ", ".join(filter(None, (
                f"GPIO{diag.gpio}" if diag.gpio is not None else "", diag.peripheral
            )))
            item = QTreeWidgetItem([SEVERITY_NAMES[diag.severity], diag.code, location,
                                    diag.message, diag.suggestion])
            item.setData(0, Qt.ItemDataRole.UserRole, diag.gpio)
            for column in range(item.columnCount()):
                item.setToolTip(column, item.text(column))
            self.tree.addTopLevelItem(item)
        self.summary.setText("错误 {}  ·  警告 {}  ·  提示 {}".format(
            *(counts[s] for s in DiagnosticSeverity)))

    def _jump(self, item, column):
        gpio = item.data(0, Qt.ItemDataRole.UserRole)
        if gpio is not None:
            self.gpio_jump_requested.emit(gpio)
