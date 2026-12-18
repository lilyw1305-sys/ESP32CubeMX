"""Searchable pin map with CSV and Markdown export."""
import csv
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QHBoxLayout, QLineEdit, QMenu,
                               QMessageBox, QPushButton, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from esp32cubemx.core.contracts import ResolvedPinView

HEADERS = ("物理引脚", "焊盘", "GPIO", "用户标签", "绑定信号", "路由", "能力", "状态")
GPIO_ROLE = Qt.ItemDataRole.UserRole


def _values(pin):
    cap = pin.capabilities
    capabilities = []
    if cap:
        if cap.adc_unit is not None:
            capabilities.append(f"ADC{cap.adc_unit}_CH{cap.adc_channel}")
        if cap.touch_channel is not None:
            capabilities.append(f"TOUCH{cap.touch_channel}")
        if cap.strapping is not None:
            capabilities.append("Strapping")
    status = [s for s in (pin.reserved_reason or "Reserved" if pin.is_reserved else "",
                            "Locked" if pin.locked else "",
                            pin.severity.value if pin.severity else "") if s]
    return [str(pin.pin_number), pin.pad_name, "" if pin.gpio is None else str(pin.gpio),
            pin.user_label, pin.assigned_signal or "", pin.routing.value, ", ".join(capabilities),
            ", ".join(status)]


class PinTablePanel(QWidget):
    gpio_selected = Signal(int)
    pin_label_edited = Signal(int, str)
    pin_clear_requested = Signal(int)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._pins = []
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索引脚、标签、信号")
        self.assigned = QCheckBox("只显示已分配引脚")
        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setHeaderLabels(list(HEADERS))
        self.tree.setEditTriggers(QTreeWidget.EditTrigger.NoEditTriggers)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.itemSelectionChanged.connect(self._selected)
        self.tree.itemChanged.connect(self._edit)
        self.tree.itemDoubleClicked.connect(self._start_edit)
        self.tree.customContextMenuRequested.connect(self._menu)
        self.search.textChanged.connect(self._refresh)
        self.assigned.toggled.connect(self._refresh)
        row = QHBoxLayout()
        row.addWidget(self.search)
        row.addWidget(self.assigned)
        for extension, callback in (("csv", self.export_csv), ("md", self.export_markdown)):
            button = QPushButton("导出 " + ("CSV" if extension == "csv" else "Markdown"))
            button.clicked.connect(lambda _=False, e=extension, cb=callback: self._save(e, cb))
            row.addWidget(button)
        layout = QVBoxLayout(self)
        layout.addLayout(row)
        layout.addWidget(self.tree)

    def set_pin_views(self, pin_views: list[ResolvedPinView]) -> None:
        self._pins = list(pin_views)
        self._refresh()

    def _refresh(self):
        query = self.search.text().strip().casefold()
        current = self.tree.currentItem()
        selected = current.text(0) if current else None
        with QSignalBlocker(self.tree):
            self.tree.clear()
            for pin in self._pins:
                cells = _values(pin)
                haystack = " ".join(cells + ([f"GPIO{pin.gpio}"] if pin.gpio is not None else []))
                if (self.assigned.isChecked() and not pin.assigned_signal) or query not in haystack.casefold():
                    continue
                row = QTreeWidgetItem(cells)
                row.setData(0, GPIO_ROLE, pin.gpio)
                if pin.gpio is not None and pin.assigned_signal:
                    row.setFlags(row.flags() | Qt.ItemFlag.ItemIsEditable)
                self.tree.addTopLevelItem(row)
                if selected == cells[0]:
                    self.tree.setCurrentItem(row)

    def _selected(self):
        item = self.tree.currentItem()
        if item and (gpio := item.data(0, GPIO_ROLE)) is not None:
            self.gpio_selected.emit(gpio)

    def _start_edit(self, item, column):
        if column == 3 and item.flags() & Qt.ItemFlag.ItemIsEditable:
            self.tree.editItem(item, column)

    def _edit(self, item, column):
        if column == 3 and (gpio := item.data(0, GPIO_ROLE)) is not None:
            self.pin_label_edited.emit(gpio, item.text(3))

    def _menu(self, point):
        item = self.tree.itemAt(point)
        if not item or not item.text(4) or (gpio := item.data(0, GPIO_ROLE)) is None:
            return
        menu = QMenu(self)
        clear = menu.addAction("清除绑定")
        if menu.exec(self.tree.viewport().mapToGlobal(point)) is clear:
            self.pin_clear_requested.emit(gpio)

    def _save(self, extension, exporter):
        filename, _ = QFileDialog.getSaveFileName(self, "导出引脚表", f"pinout.{extension}",
                                                 f"*.{extension}")
        if filename:
            try:
                exporter(Path(filename))
            except OSError as exc:
                QMessageBox.warning(self, "导出失败", str(exc))

    def export_csv(self, path: Path) -> None:
        with Path(path).open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(HEADERS)
            for pin in self._pins:
                # Keep spreadsheet software from evaluating user-supplied formulas.
                writer.writerow([f"'{value}" if value.lstrip().startswith(("=", "+", "-", "@"))
                                 else value for value in _values(pin)])

    def export_markdown(self, path: Path) -> None:
        def row(cells):
            escaped = [value.replace("\\", "\\\\").replace("|", "\\|")
                       .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                       .replace("\r\n", "\n").replace("\r", "\n").replace("\n", "<br>")
                       for value in cells]
            return "| " + " | ".join(escaped) + " |"
        lines = ["# 硬件引脚表", "", row(HEADERS), row(["---"] * len(HEADERS))]
        lines.extend(row(_values(pin)) for pin in self._pins)
        Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")
