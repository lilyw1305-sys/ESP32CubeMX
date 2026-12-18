"""An editable ESP-IDF partition table and its byte-accurate Flash map."""
from __future__ import annotations

import csv
import io
import re
from html import escape
from pathlib import Path

from PySide6.QtCore import QIODevice, QRectF, QSaveFile, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QBoxLayout, QCheckBox, QComboBox, QFileDialog, QHBoxLayout,
    QHeaderView, QLabel, QMessageBox, QPushButton, QStyledItemDelegate, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..core.contracts import (
    Diagnostic, DiagnosticSeverity, PartitionEntry, PartitionLayoutItem, PartitionManagerProtocol,
    PartitionTableConfig, ProjectConfig, ThemeMode,
)
from .theme import get_palette, get_stylesheet


_MB, _SECTOR, _APP_ALIGN = 1024**2, 0x1000, 0x10000
_PRESETS = {"default_single_app": "单应用默认", "dual_ota": "双 OTA",
            "dual_ota_littlefs": "双 OTA + LittleFS", "factory_spiffs": "单应用 + SPIFFS"}
_HEADERS = ("名称", "类型", "子类型", "偏移 (Hex)", "大小", "加密", "结束地址")
_HINTS = ("分区名称", "双击选择 app 或 data", "例如 factory、ota_0、nvs、littlefs",
          "十六进制字节地址；留空时自动对齐", "字节数，例如 24576、24K、1M 或 0x100000",
          "是否设置 encrypted 标志", "不含此地址，即起始偏移 + 大小；只读")


def _data_start(config: PartitionTableConfig) -> int:
    return max(config.offset_base + _SECTOR, 0x9000)


class _StandalonePreview:
    """Minimal preview service for the isolated UI branch, not a substitute for core DRC."""

    def list_presets(self):
        return list(_PRESETS)

    def build_preset(self, preset_id, flash_size_mb):
        config = PartitionTableConfig(preset=preset_id, use_custom_table=preset_id != "default_single_app")
        total = flash_size_mb * _MB
        if preset_id.startswith("dual_ota"):
            fs = total // 4 if preset_id == "dual_ota_littlefs" else 0
            slot = max(_APP_ALIGN, (total-2*_APP_ALIGN-fs)//(2*_APP_ALIGN)*_APP_ALIGN)
            config.entries[1:] = [PartitionEntry(name="otadata", subtype="ota", size=2*_SECTOR),
                                  PartitionEntry(name="phy_init", subtype="phy", size=_SECTOR)]
            config.entries.extend(PartitionEntry(name=name, type="app", subtype=name, size=slot)
                                  for name in ("ota_0", "ota_1"))
            if fs:
                config.entries.append(PartitionEntry(name="storage", subtype="littlefs",
                                                      size=max(_SECTOR, total-2*_APP_ALIGN-2*slot)))
        elif preset_id == "factory_spiffs":
            config.entries.append(PartitionEntry(name="storage", subtype="spiffs",
                                                  size=max(_SECTOR, total-_APP_ALIGN-_MB)))
        return config

    def resolve_layout(self, config, flash_size_mb):
        start = cursor = _data_start(config)
        items = []
        for entry in config.entries:
            align = _APP_ALIGN if entry.type == "app" else _SECTOR
            offset = (cursor+align-1)//align*align if entry.offset is None else entry.offset
            end = offset + entry.size
            bad = (offset < start or offset % align or entry.size <= 0 or entry.size % _SECTOR
                   or end > flash_size_mb*_MB)
            for other in items:
                if offset < other.end and other.offset < end:
                    other.has_error = bad = True
            items.append(PartitionLayoutItem(**{**entry.model_dump(), "offset": offset},
                                              end=end, has_error=bool(bad)))
            cursor = max(cursor, end)
        diagnostics = [Diagnostic(severity=DiagnosticSeverity.ERROR, code="PREVIEW_LAYOUT",
                                  message=f"分区「{item.name}」的容量、重叠或对齐有误。")
                       for item in items if item.has_error]
        return items, diagnostics

    def render_csv(self, config):
        buf = io.StringIO()
        buf.write("# Name, Type, SubType, Offset, Size, Flags\n")
        writer = csv.writer(buf, lineterminator="\n")
        for entry in config.entries:
            writer.writerow((entry.name, entry.type, entry.subtype, "" if entry.offset is None
                             else hex(entry.offset), hex(entry.size), "encrypted" if entry.encrypted else ""))
        return buf.getvalue()


def _default_manager():
    try:
        from ..core.partitions import PartitionManager
    except ModuleNotFoundError as exc:
        if exc.name != "esp32cubemx.core.partitions":
            raise
        return _StandalonePreview()
    return PartitionManager()


def _read_number(text: str, *, offset: bool) -> int | None:
    raw = text.strip()
    if offset and not raw:
        return None
    if len(raw) > 64:
        raise ValueError("地址或大小过长，请使用 32 位字节数。")
    if offset:
        if not re.fullmatch(r"(?:0[xX])?[\da-fA-F]+", raw, re.ASCII):
            raise ValueError("偏移须为十六进制地址，例如 0x10000；也可留空以自动对齐。")
        value = int(raw, 16)
    else:
        match = re.fullmatch(r"(0[xX][\da-fA-F]+|\d+)([kKmM]?)", raw, re.ASCII)
        if not match:
            raise ValueError("大小须填写字节数，支持 24K、1M 或 0x100000。")
        number, unit = match.groups()
        value = int(number, 16 if number.lower().startswith("0x") else 10) * {
            "": 1, "k": 1024, "m": _MB}[unit.lower()]
    if value > 0xFFFFFFFF:
        raise ValueError("超出 32 位分区字段范围。")
    return value


def _size_label(size: int) -> str:
    if size > 0 and not size % _MB:
        return f"{size // _MB}M"
    if size > 0 and not size % 1024:
        return f"{size // 1024}K"
    return str(size)


class PartitionBarWidget(QWidget):
    """Intervals include the boot/table reservation; holes and overlaps count exactly once."""

    partition_clicked = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.colors = get_palette(ThemeMode.DARK)
        self.items: list[PartitionLayoutItem] = []
        self.total = self.reserved = self.free = 0
        self.holes: list[tuple[int, int]] = []
        self.summary = ""
        self.setFixedHeight(27)
        self.setMouseTracking(True)
        self.setAccessibleName("Flash 容量布局")

    def set_layout(self, items, reserved, flash_mb):
        self.items = list(items)
        self.total = max(0, flash_mb * _MB)
        self.reserved = max(0, min(self.total, reserved))
        self.holes = []
        cursor = self.reserved
        for start, end in sorted((max(0, p.offset), min(self.total, p.end)) for p in self.items):
            if end <= start:
                continue
            if start > cursor:
                self.holes.append((cursor, start))
            cursor = max(cursor, end)
        if cursor < self.total:
            self.holes.append((cursor, self.total))
        self.free = sum(b-a for a, b in self.holes)
        self.summary = (f"已用 {(self.total-self.free)/_MB:.2f} MB / 总计 {flash_mb} MB"
                        f"（剩余 {self.free/1024:,.0f} KB）")
        if flash_mb <= 0:
            self.summary = "Flash 容量无效，请在系统配置中设置正容量。"
        self.setToolTip(self.summary)
        self.setAccessibleDescription(self.summary)
        self.update()

    def _band(self):
        return QRectF(self.rect()).adjusted(1, 2, -1, -2)

    def _fill(self, item):
        p = self.colors
        if item.type == "app":
            return p.partition_app_alt if item.subtype == "ota_1" else p.partition_app
        return {"nvs": p.partition_nvs, "nvs_keys": p.partition_nvs, "ota": p.partition_ota,
                "otadata": p.partition_ota, "littlefs": p.partition_fs,
                "spiffs": p.partition_fs}.get(item.subtype, p.partition_data)

    def paintEvent(self, _event):
        band, palette = self._band(), self.colors
        with QPainter(self) as painter:
            painter.fillRect(band, QColor(palette.partition_free))
            if not self.total or band.width() < 1:
                return

            def x(addr):
                return band.left() + (max(0, min(addr, self.total))/self.total) * band.width()

            def rect(a, b):
                return QRectF(x(a), band.top(), max(0, x(b)-x(a)), band.height())

            def segment(a, b, color, label):
                area = rect(a, b)
                painter.fillRect(area, QColor(color))
                if area.width() > 12 + painter.fontMetrics().horizontalAdvance(label):
                    painter.setPen(QColor("white"))
                    painter.drawText(area, Qt.AlignmentFlag.AlignCenter, label)

            segment(0, self.reserved, palette.partition_boot, "引导 / 分区表")
            for item in self.items:
                segment(item.offset, item.end, self._fill(item), item.name)
            painter.setPen(QPen(QColor(palette.border), 1, Qt.PenStyle.DashLine))
            for a, b in self.holes:
                area = rect(a, b)
                if area.width() >= 3:
                    painter.drawRect(area.adjusted(.5, .5, -.5, -.5))
            # Paint errors last, even when wholly outside Flash, or under a later partition.
            for item in self.items:
                if not item.has_error:
                    continue
                area = rect(item.offset, item.end)
                if area.width() < 4:
                    area = QRectF(min(area.left(), band.right()-4), band.top(), 4, band.height())
                painter.fillRect(area, QColor(palette.partition_error))
                painter.fillRect(area, QBrush(QColor("#ffd9de"), Qt.BrushStyle.BDiagPattern))
            painter.setPen(QPen(QColor(palette.border), 1))
            painter.drawRect(band.adjusted(.5, .5, -.5, -.5))

    def _at(self, position):
        band = self._band()
        if not self.total or band.width() <= 0 or not band.contains(position):
            return None, []
        addr = min(self.total-1, int((position.x()-band.left()) / band.width() * self.total))
        return addr, [i for i, p in enumerate(self.items) if p.offset <= addr < p.end]

    def mouseMoveEvent(self, event):
        addr, rows = self._at(event.position())
        parts = [f"{self.items[i].name}：{self.items[i].offset:#x} 至 {self.items[i].end:#x}（不含）"
                 for i in rows]
        if addr is not None and not rows:
            parts.append("引导区 / 分区表" if addr < self.reserved else "未分配空间")
        self.setToolTip("<qt>" + "<br>".join(escape(text) for text in [self.summary, *parts]) + "</qt>")
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        _, rows = self._at(event.position())
        if rows and event.button() == Qt.MouseButton.LeftButton:
            self.partition_clicked.emit(rows[0])
        super().mousePressEvent(event)


class _TypeDelegate(QStyledItemDelegate):
    def createEditor(self, parent, option, index):
        combo = QComboBox(parent)
        combo.addItems(["app", "data"])
        combo.activated.connect(lambda _: self._commit(combo))
        return combo

    def _commit(self, editor):
        self.commitData.emit(editor)
        self.closeEditor.emit(editor, self.EndEditHint.NoHint)

    def setEditorData(self, editor, index):
        editor.setCurrentText(index.data(Qt.ItemDataRole.EditRole))

    def setModelData(self, editor, model, index):
        model.setData(index, editor.currentText(), Qt.ItemDataRole.EditRole)


class PartitionEditorPanel(QWidget):
    partitions_modified = Signal()

    def __init__(self, manager: PartitionManagerProtocol | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.manager = _default_manager() if manager is None else manager
        self._project: ProjectConfig | None = None
        self._snapshot = None
        self._updating = False
        self._diagnostics: list[Diagnostic] = []
        self.custom_checkbox = QCheckBox("启用自定义分区表 (生成 partitions.csv)")
        self.custom_checkbox.setToolTip("关闭时保留表格，但生成工程使用 ESP-IDF 默认分区。编辑或新增分区会自动启用。")
        self.preset_combo = QComboBox()
        self.preset_combo.setAccessibleName("分区预设")
        self.preset_combo.setPlaceholderText("自定义 · 选择预设")
        for ident in self.manager.list_presets():
            self.preset_combo.addItem(_PRESETS.get(ident, ident), ident)
        self.apply_button = QPushButton("套用预设")
        self.add_button = QPushButton("+ 新增分区")
        self.delete_button = QPushButton("− 删除选中")
        self.export_button = QPushButton("导出 CSV")
        self.usage = QLabel()
        self.bar = PartitionBarWidget()
        self.table = QTableWidget(0, len(_HEADERS))
        self.table.setAccessibleName("可编辑分区表")
        self.table.setHorizontalHeaderLabels(_HEADERS)
        for i, hint in enumerate(_HINTS):
            self.table.horizontalHeaderItem(i).setToolTip(hint)
        self.table.setItemDelegateForColumn(1, _TypeDelegate(self.table))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.verticalHeader().setDefaultSectionSize(24)
        self.table.setMinimumHeight(116)  # Keep several editable rows visible in the bottom splitter.
        header = self.table.horizontalHeader()
        for i, width in enumerate((112, 64, 100, 112, 90, 64, 108)):
            self.table.setColumnWidth(i, width)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setMinimumSectionSize(56)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setAccessibleName("分区校验状态")
        controls = QHBoxLayout()
        controls.addWidget(self.custom_checkbox)
        controls.addWidget(self.preset_combo)
        controls.addWidget(self.apply_button)
        self.actions = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        buttons = QHBoxLayout()
        for button in (self.add_button, self.delete_button, self.export_button):
            buttons.addWidget(button)
        self.actions.addLayout(controls)
        self.actions.addStretch()
        self.actions.addLayout(buttons)
        self.capacity_line = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.capacity_line.addWidget(self.bar, 1)
        self.capacity_line.addWidget(self.usage)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 5, 8, 5)
        layout.setSpacing(3)
        layout.addLayout(self.actions)
        layout.addLayout(self.capacity_line)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.status)
        self.custom_checkbox.toggled.connect(self._custom_toggled)
        self.apply_button.clicked.connect(self._apply_preset)
        self.preset_combo.currentIndexChanged.connect(self._buttons)
        self.add_button.clicked.connect(self._add)
        self.delete_button.clicked.connect(self._delete)
        self.export_button.clicked.connect(self._choose_export)
        self.table.itemChanged.connect(self._edit)
        self.table.itemSelectionChanged.connect(self._buttons)
        self.bar.partition_clicked.connect(self.table.selectRow)
        self.set_theme(ThemeMode.DARK)
        self.setEnabled(False)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.actions.setDirection(QBoxLayout.Direction.TopToBottom if event.size().width() < 765
                                  else QBoxLayout.Direction.LeftToRight)
        self.capacity_line.setDirection(QBoxLayout.Direction.TopToBottom if event.size().width() < 520
                                        else QBoxLayout.Direction.LeftToRight)

    def set_project(self, project: ProjectConfig) -> None:
        replaced = project is not self._project
        self._project = project
        self.setEnabled(True)
        state = (project.system.flash_size_mb, project.partitions)
        if replaced or state != self._snapshot:
            self._refresh(reset_preset=replaced or self._snapshot is None
                          or self._snapshot[1].preset != project.partitions.preset)

    def set_theme(self, mode: ThemeMode) -> None:
        self.colors = self.bar.colors = get_palette(mode)
        self.setStyleSheet(get_stylesheet(mode))
        self.bar.update()
        if self._project is not None:
            self._refresh()

    def _buttons(self, *_args):
        self.apply_button.setEnabled(self._project is not None and self.preset_combo.currentIndex() >= 0)
        self.delete_button.setEnabled(bool(self.table.selectionModel().selectedRows()))
        self.export_button.setEnabled(self._project is not None and not any(
            d.severity == DiagnosticSeverity.ERROR for d in self._diagnostics))

    def _refresh(self, *, reset_preset=False):
        config, flash = self._project.partitions, self._project.system.flash_size_mb
        items, self._diagnostics = self.manager.resolve_layout(config, flash)
        self._updating = True
        try:
            self.custom_checkbox.setChecked(config.use_custom_table)
            if reset_preset:
                self.preset_combo.setCurrentIndex(self.preset_combo.findData(config.preset))
            self.table.setRowCount(len(config.entries))
            for r, (entry, resolved) in enumerate(zip(config.entries, items, strict=True)):
                values = (entry.name, entry.type, entry.subtype, "" if entry.offset is None
                          else hex(entry.offset), _size_label(entry.size), "", hex(resolved.end))
                for c, value in enumerate(values):
                    cell = self.table.item(r, c)
                    if cell is None:
                        cell = QTableWidgetItem()
                        if c in (5, 6):
                            flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                            if c == 5:
                                flags |= Qt.ItemFlag.ItemIsUserCheckable
                            cell.setFlags(flags)
                        self.table.setItem(r, c, cell)
                    cell.setText(value)
                    if c == 5:
                        cell.setCheckState(Qt.CheckState.Checked if entry.encrypted else Qt.CheckState.Unchecked)
                    hint = _HINTS[c]
                    if c == 3 and entry.offset is None:
                        hint += f"；当前自动偏移 {resolved.offset:#x}"
                    cell.setToolTip(hint)
                    if c == 6:
                        cell.setForeground(QBrush(QColor(self.colors.pin_error if resolved.has_error
                                                         else self.colors.text_muted)))
            self.bar.set_layout(items, _data_start(config), flash)
            self.usage.setText(self.bar.summary)
            self._snapshot = (flash, config.model_copy(deep=True))
            self._buttons()
            self._show_status()
        finally:
            self._updating = False

    def _show_status(self, rejection=""):
        errors = [d for d in self._diagnostics if d.severity == DiagnosticSeverity.ERROR]
        warnings = [d for d in self._diagnostics if d.severity == DiagnosticSeverity.WARNING]
        text = rejection or next((d.message for d in [*errors, *warnings]), "")
        if not text:
            text = ("将生成 partitions.csv。" if self._project.partitions.use_custom_table
                    else "生成时使用 ESP-IDF 默认表；编辑分区会启用自定义表。")
        suffix = "（独立预览，非完整校验）" if isinstance(self.manager, _StandalonePreview) else ""
        self.status.setText(f"错误 {len(errors)} · 警告 {len(warnings)}　{text}{suffix}")
        messages = [f"{d.code}：{d.message} {d.suggestion}" for d in self._diagnostics] or [self.status.text()]
        self.status.setToolTip("<qt>" + "<br>".join(escape(line) for line in messages) + "</qt>")
        color = (self.colors.pin_error if errors or rejection else self.colors.pin_warning if warnings
                 else self.colors.text_muted)
        self.status.setStyleSheet(f"color: {color};")

    def _custom_toggled(self, checked):
        if self._updating or self._project is None:
            return
        self._project.partitions.use_custom_table = checked
        self._refresh()
        self.partitions_modified.emit()

    def _apply_preset(self):
        key = self.preset_combo.currentData()
        if self._project is None or key is None:
            return
        try:
            self._project.partitions = self.manager.build_preset(key, self._project.system.flash_size_mb)
        except ValueError as exc:
            self._show_status(str(exc))
            return
        self._refresh(reset_preset=True)
        self.partitions_modified.emit()

    def _changed_entries(self):
        self._project.partitions.use_custom_table = True
        self._project.partitions.preset = "custom"
        self._refresh(reset_preset=True)
        self.partitions_modified.emit()

    def _add(self):
        entries = self._project.partitions.entries
        names = {e.name for e in entries}
        name, n = "storage", 1
        while name in names:
            n += 1
            name = f"storage_{n}"
        entries.append(PartitionEntry(name=name, subtype="nvs", size=_SECTOR))
        self._changed_entries()
        self.table.selectRow(len(entries)-1)

    def _delete(self):
        rows = sorted({idx.row() for idx in self.table.selectionModel().selectedRows()}, reverse=True)
        if not rows:
            return
        entries = self._project.partitions.entries
        for row in rows:
            del entries[row]
        self._changed_entries()
        if entries:
            self.table.selectRow(min(rows[-1], len(entries)-1))

    def _edit(self, cell):
        if self._updating or self._project is None or cell.column() == 6:
            return
        c, row, text = cell.column(), cell.row(), cell.text().strip()
        entry = self._project.partitions.entries[row]
        try:
            if c in (3, 4):
                value = _read_number(text, offset=c == 3)
            elif c == 5:
                value = cell.checkState() == Qt.CheckState.Checked
            elif c == 1:
                value = text.lower()
                if value not in ("app", "data"):
                    raise ValueError("类型须为 app 或 data。")
            else:
                value = text
        except ValueError as exc:
            # Reject a malformed token atomically, never display a different table than we generate.
            self._refresh()
            self._show_status(f"第 {row+1} 行未修改：{exc}")
            return
        field = ("name", "type", "subtype", "offset", "size", "encrypted")[c]
        if getattr(entry, field) != value:
            setattr(entry, field, value)
            self._changed_entries()
        else:
            self._refresh()

    def export_csv(self, path: Path) -> None:
        if self._project is None or any(d.severity == DiagnosticSeverity.ERROR for d in self._diagnostics):
            raise ValueError("请先修复分区错误再导出。")
        payload = self.manager.render_csv(self._project.partitions).encode("utf-8")
        out = QSaveFile(str(path))
        if not out.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError(out.errorString())
        if out.write(payload) != len(payload):
            out.cancelWriting()
            raise OSError(out.errorString())
        if not out.commit():
            raise OSError(out.errorString())

    def _choose_export(self):
        filename, _ = QFileDialog.getSaveFileName(self, "导出当前分区表", "partitions.csv", "CSV 文件 (*.csv)")
        if filename:
            path = Path(filename)
            try:
                self.export_csv(path if path.suffix else path.with_suffix(".csv"))
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "导出失败", str(exc))
