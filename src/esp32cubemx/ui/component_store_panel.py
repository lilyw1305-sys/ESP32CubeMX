"""Project-local ESP-IDF component selection and manifest preview."""
from __future__ import annotations

import json
import re
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import QIODevice, QSaveFile, QSignalBlocker, QThread, Qt, Signal, Slot
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSplitter, QStyledItemDelegate,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..core.contracts import (
    ChipSpec, ComponentDependency, ComponentRegistryProtocol, ComponentsConfig, ProjectConfig,
    RegistryComponentInfo, ThemeMode,
)
from .theme import get_stylesheet


_YAML_FILTER = "组件清单 (*.yml *.yaml);;所有文件 (*)"
_MAX_IMPORT_BYTES = 2 * 1024 * 1024
_NAMESPACE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*/[A-Za-z0-9_][A-Za-z0-9_-]*")
_READ_ONLY = Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled
_CHECKABLE = _READ_ONLY | Qt.ItemFlag.ItemIsUserCheckable


def _key(name):
    # The component manager expands a manifest's unqualified registry dependency.
    return (name if "/" in name else "espressif/" + name).casefold()


def _official_service(registry):
    base = getattr(registry, "api_base", None)
    if base is None:  # An injected in-memory protocol implementation has no HTTP endpoint.
        return True
    try:
        url = urlsplit(base)
        return (url.scheme == "https" and url.hostname in {"components.espressif.com", "api.components.espressif.com"}
                and url.port in (None, 443) and url.username is None and url.password is None
                and not url.query and not url.fragment)
    except (ValueError, TypeError):
        return False


class _StandaloneRegistry:
    """Isolated UI checkout only. Do not invent published versions or contact a service."""

    def __init__(self):
        self.items = [
            RegistryComponentInfo(name=name, namespace=name.split("/")[0], slug=name.split("/")[1],
                                  latest_version="*", category=category, targets=targets)
            for name, category, targets in (
                ("espressif/led_strip", "灯光", []), ("joltwallet/littlefs", "文件系统", []),
                ("espressif/esp_wifi_remote", "网络", ["esp32p4"]),
            )
        ]

    def list_curated(self):
        return list(self.items)

    def list_categories(self):
        return sorted({item.category for item in self.items})

    def search(self, query="", target=None, category=None, online=False):
        return [c for c in self.items if (not category or c.category == category)
                and (not target or not c.targets or target in c.targets)
                and query.casefold() in f"{c.name} {c.category}".casefold()]

    def recommend_for_project(self, project, chip):
        wanted = (any(c.enabled for c in project.peripherals.rmt.values()),
                  any(e.subtype == "littlefs" for e in project.partitions.entries), not chip.has_wifi)
        return [c for c, enabled in zip(self.items, wanted) if enabled]

    def render_manifest(self, config):
        # Use the same block-YAML subset accepted by the full registry. A whole
        # JSON document is valid YAML, but is outside its dependency-only reader.
        def quoted(value):
            return json.dumps(value, ensure_ascii=False)

        lines = ["dependencies:", "  idf: " + quoted(config.idf_version_constraint)]
        for dep in config.dependencies:
            key = f"  {quoted(dep.name)}:"
            if not (dep.git or dep.path or dep.rules or dep.pre_release) and dep.require:
                lines.append(f"{key} {quoted(dep.version)}")
                continue
            lines.append(key)
            if not (dep.git or dep.path) or dep.version != "*":
                lines.append("    version: " + quoted(dep.version))
            for field in ("git", "path"):
                if (value := getattr(dep, field)) is not None:
                    lines.append(f"    {field}: {quoted(value)}")
            if dep.rules:
                lines.append("    rules:")
                lines.extend("      - if: " + quoted(rule) for rule in dep.rules)
            if not dep.require:
                lines.append("    require: no")
            if dep.pre_release:
                lines.append("    pre_release: true")
        return "\n".join([*lines, "", "# USER CODE BEGIN COMPONENTS", "# USER CODE END COMPONENTS", ""])

    def parse_manifest(self, yaml_text):
        raise ValueError("独立预览版不能导入 YAML，请安装完整组件库。")


def _default_registry() -> ComponentRegistryProtocol:
    try:
        from ..core.component_registry import ComponentRegistry
    except ModuleNotFoundError as exc:
        if exc.name != "esp32cubemx.core.component_registry":
            raise
        return _StandaloneRegistry()
    return ComponentRegistry()


class _Search(QThread):
    """Owned by the app, not a possibly short-lived tab. No widgets on this thread."""

    def __init__(self, registry, filters, epoch):
        app = QApplication.instance()
        super().__init__(app)
        self.registry, self.filters, self.epoch = registry, filters, epoch
        self.items = None
        self.failed = False
        # Closing a panel never blocks. Only process shutdown joins its outstanding requests.
        app.aboutToQuit.connect(self._join)

    @Slot()
    def _join(self):
        self.wait()

    def run(self):
        query, target, category = self.filters
        try:
            self.items = self.registry.search(query=query, target=target, category=category, online=True)
            # Optional diagnostic on W14; read on the same thread that executed search.
            self.failed = bool(getattr(self.registry, "last_online_error", None))
        except Exception:
            # An injected backend may raise instead of returning its offline fallback.
            self.failed = True


def _label(text=""):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def _row(*widgets):
    layout = QHBoxLayout()
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(5)
    for widget in widgets:
        layout.addWidget(widget)
    return layout


def _table(headers, widths, name):
    table = QTableWidget(0, len(headers))
    table.setAccessibleName(name)
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(30)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setWordWrap(False)
    for col, width in enumerate(widths):
        table.setColumnWidth(col, width)
    return table


class _RuleEditor(QStyledItemDelegate):
    """Keep conditions lossless, including quoted strings, commas and semicolons."""

    def createEditor(self, parent, option, index):
        role = Qt.ItemDataRole.EditRole
        text, ok = QInputDialog.getMultiLineText(
            parent, "编辑条件规则", "每行一条 if 表达式；留空表示无条件。", index.data(role) or "",
        )
        if ok:
            index.model().setData(index, text, role)
        return None


class _ManualDialog(QDialog):
    def __init__(self, existing, parent):
        super().__init__(parent)
        self.setWindowTitle("手动添加组件")
        self.existing = existing
        self.name_edit, self.version_edit = QLineEdit(), QLineEdit("*")
        self.git_edit, self.path_edit = QLineEdit(), QLineEdit()
        self.name_edit.setPlaceholderText("namespace/name")
        self.git_edit.setPlaceholderText("可选：Git 仓库地址（不在此处下载）")
        self.path_edit.setPlaceholderText("可选：本地路径，或 Git 仓库中的子目录")
        form = QFormLayout(self)
        for caption, widget in (("组件名", self.name_edit), ("版本 / Git 引用", self.version_edit),
                                ("Git", self.git_edit), ("Path", self.path_edit)):
            form.addRow(caption, widget)
        self.notice = _label()
        form.addRow(self.notice)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        form.addRow(buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.resize(450, self.sizeHint().height())

    def accept(self):
        name = self.name_edit.text().strip()
        if not _NAMESPACE_NAME.fullmatch(name):
            self.notice.setText("请使用 namespace/name 格式，例如 espressif/led_strip。")
            return
        if _key(name) in self.existing:
            self.notice.setText("此组件已添加，可直接在依赖表中编辑。")
            return
        super().accept()

    def dependency(self):
        return ComponentDependency(name=self.name_edit.text().strip(), version=self.version_edit.text().strip() or "*",
                                   git=self.git_edit.text().strip() or None, path=self.path_edit.text().strip() or None)


class ComponentStorePanel(QWidget):
    components_modified = Signal()

    def __init__(self, registry: ComponentRegistryProtocol | None = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.registry = _default_registry() if registry is None else registry
        self._standalone = isinstance(self.registry, _StandaloneRegistry)
        self._project: ProjectConfig | None = None
        self._chip: ChipSpec | None = None
        self._target: str | None = None
        self._snapshot: ComponentsConfig | None = None
        self._items: list[RegistryComponentInfo] = []
        self._offline_items: list[RegistryComponentInfo] = []
        self._recs_key = None
        self._epoch = 0
        self._job: _Search | None = None

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self._make_browser())
        self.splitter.addWidget(self._make_editor())
        self.splitter.setSizes([510, 540])
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(3, 2, 3, 2)
        layout.addWidget(self.splitter)
        self.set_theme(ThemeMode.DARK)
        self.setEnabled(False)

    def _make_browser(self):
        pane = QWidget()
        layout = QVBoxLayout(pane)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(3)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索组件名或关键词…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setAccessibleName("搜索组件")
        self.online_button = QPushButton("在线检索")
        self.online_button.setToolTip("仅在点击后将本次关键词发往乐鑫官方组件库；不会发送工程、Git 或路径。")
        layout.addLayout(_row(self.search_edit, self.online_button))
        self.category_combo = QComboBox()
        self.category_combo.setAccessibleName("组件分类")
        self.category_combo.addItem("全部分类", None)
        for category in self.registry.list_categories():
            self.category_combo.addItem(category, category)
        self.compatible_check = QCheckBox("仅兼容当前芯片")
        self.compatible_check.setChecked(True)
        layout.addLayout(_row(self.category_combo, self.compatible_check))

        self._rec_row = QHBoxLayout()
        self._rec_row.setContentsMargins(0, 0, 0, 0)
        self._rec_row.setSpacing(4)
        recs = QWidget()
        recs.setLayout(self._rec_row)
        scroll = QScrollArea()
        scroll.setWidget(recs)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFixedHeight(self.fontMetrics().height() + 34)
        layout.addLayout(_row(_label("智能推荐"), scroll))
        self.recommendation_buttons: dict[str, QPushButton] = {}

        self.catalog_table = _table(("组件名", "版本", "分类", "简介", "来源", "操作"),
                                    (148, 62, 62, 85, 45, 68), "组件目录")
        self.catalog_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.catalog_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        layout.addWidget(self.catalog_table, 1)
        self.search_status = _label()
        self.search_status.setAccessibleName("检索状态")
        self.search_status.setWordWrap(True)
        layout.addWidget(self.search_status)
        self.search_edit.textChanged.connect(self._search_local)
        self.category_combo.currentIndexChanged.connect(self._search_local)
        self.compatible_check.toggled.connect(self._search_local)
        self.online_button.clicked.connect(self._start_search)
        return pane

    def _make_editor(self):
        pane = QWidget()
        layout = QVBoxLayout(pane)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(3)
        self.idf_edit = QLineEdit()
        self.idf_edit.setAccessibleName("IDF 版本约束")
        self.idf_edit.setPlaceholderText(">=6.1.0")
        self.idf_edit.setToolTip("按 Enter 或离开输入框应用。")
        self.manual_button = QPushButton("+ 手动添加组件")
        self.import_button, self.export_button = QPushButton("导入 YAML"), QPushButton("导出 YAML")
        self.import_button.setEnabled(not self._standalone)
        layout.addLayout(_row(_label("IDF 版本约束"), self.idf_edit, self.manual_button))
        commands = _row(_label("main/idf_component.yml"))
        commands.addStretch()
        commands.addWidget(self.import_button)
        commands.addWidget(self.export_button)
        layout.addLayout(commands)
        self.dependencies_table = _table(("组件名", "版本约束", "条件规则 rules", "pre_release", "require", "操作"),
                                        (145, 77, 95, 74, 55, 54), "已选组件依赖")
        self.dependencies_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.dependencies_table.setItemDelegateForColumn(2, _RuleEditor(self.dependencies_table))
        self.yaml_preview = QPlainTextEdit()
        self.yaml_preview.setAccessibleName("YAML 实时预览")
        self.yaml_preview.setReadOnly(True)
        self.yaml_preview.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.yaml_preview.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        stack = QSplitter(Qt.Orientation.Vertical)
        stack.setChildrenCollapsible(False)
        stack.addWidget(self.dependencies_table)
        stack.addWidget(self.yaml_preview)
        stack.setSizes([140, 95])
        layout.addWidget(stack, 1)
        self.edit_status = _label()
        self.edit_status.setWordWrap(True)
        self.edit_status.setVisible(False)
        layout.addWidget(self.edit_status)
        self.idf_edit.editingFinished.connect(self._idf_edited)
        self.manual_button.clicked.connect(self._manual_add)
        self.import_button.clicked.connect(self._import_yaml)
        self.export_button.clicked.connect(self._export_yaml)
        self.dependencies_table.itemChanged.connect(self._dependency_edited)
        return pane

    def set_project(self, project: ProjectConfig, chip: ChipSpec) -> None:
        changed = project is not self._project or chip.idf_target != self._target
        self._project, self._chip, self._target = project, chip, chip.idf_target
        self.setEnabled(True)
        if changed:
            self._snapshot = None
            self._notice("")
            self._search_local()
        self._sync_config()
        self._recommend()

    def set_theme(self, mode: ThemeMode) -> None:
        self.setStyleSheet(get_stylesheet(mode))

    def _filters(self):
        return (self.search_edit.text().strip(), self._target if self.compatible_check.isChecked() else None,
                self.category_combo.currentData())

    def _enable_online(self):
        allowed = not self._standalone and _official_service(self.registry)
        self.online_button.setEnabled(allowed and self._job is None and bool(self.search_edit.text().strip()))
        if not allowed:
            self.online_button.setToolTip("仅完整的乐鑫官方 HTTPS 组件库可启用在线检索。")

    @Slot()
    def _search_local(self):
        self._epoch += 1  # Invalidate stale remote responses even if filters later cycle back.
        self._enable_online()
        if self._project is None:
            return
        query, target, category = self._filters()
        self._offline_items = self.registry.search(query=query, target=target, category=category, online=False)
        self._items = self._offline_items
        self._populate_catalog()
        source = "独立预览（无在线组件库）" if self._standalone else "离线精选"
        self.search_status.setText(f"{source} · {len(self._items)} 个匹配")

    @Slot()
    def _start_search(self):
        self._enable_online()
        if not self.online_button.isEnabled() or self._project is None:
            return
        job = self._job = _Search(self.registry, self._filters(), self._epoch)
        self._enable_online()
        self.search_status.setText("正在检索乐鑫官方组件库…")
        job.finished.connect(self._search_finished, Qt.ConnectionType.QueuedConnection)
        job.finished.connect(job.deleteLater)
        job.start()

    @Slot()
    def _search_finished(self):
        job, self._job = self._job, None
        self._enable_online()
        if job is None or job.epoch != self._epoch:
            return
        self._items = self._offline_items if job.failed else (job.items or [])
        self._populate_catalog()
        if job.failed:
            status = "在线检索失败，已回退至离线精选"
        elif any(c.source == "online" for c in self._items):
            status = "在线检索完成（含本地匹配）"
        else:
            status = "未返回额外在线结果，显示本地匹配"
        self.search_status.setText(f"{status} · {len(self._items)} 个匹配")

    def _populate_catalog(self):
        table = self.catalog_table
        table.setRowCount(0)
        table.setRowCount(len(self._items))
        for row, c in enumerate(self._items):
            source = "在线" if c.source == "online" else ("内置" if self._standalone else "精选")
            for col, text in enumerate((c.name, c.latest_version, c.category, c.description, source)):
                item = QTableWidgetItem(text)
                item.setToolTip("<qt>" + escape(text) + "</qt>")
                table.setItem(row, col, item)
            button = QPushButton()
            button.setAccessibleName(f"添加 {c.name}")
            button.clicked.connect(lambda _=False, info=c: self._add_info(info))
            table.setCellWidget(row, 5, button)
        self._mark_added()

    def _names(self):
        return {_key(d.name) for d in self._project.components.dependencies}

    def _mark_added(self):
        names = self._names()
        for row, info in enumerate(self._items):
            added = _key(info.name) in names
            button = self.catalog_table.cellWidget(row, 5)
            button.setText("已添加" if added else "+ 添加")
            button.setEnabled(not added)

    def _recommend(self):
        names = self._names()
        recs = [c for c in self.registry.recommend_for_project(self._project, self._chip)
                if _key(c.name) not in names]
        key = [(c.name, c.latest_version, c.description) for c in recs]
        if key == self._recs_key:
            return
        self._recs_key = key
        while self._rec_row.count():
            widget = self._rec_row.takeAt(0).widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self.recommendation_buttons.clear()
        for c in recs:
            button = QPushButton(f"+ {c.name}")
            button.setToolTip("<qt>" + escape(c.description or c.name) + "</qt>")
            button.clicked.connect(lambda _=False, info=c: self._add_info(info))
            self._rec_row.addWidget(button)
            self.recommendation_buttons[c.name] = button
        if not recs:
            self._rec_row.addWidget(_label("当前配置暂无推荐"))
        self._rec_row.addStretch()

    def _add_info(self, info):
        self._add(ComponentDependency(name=info.name, version=info.latest_version or "*"))

    def _add(self, dep):
        if _key(dep.name) in self._names():
            return
        candidate = self._project.components.model_copy(deep=True)
        candidate.dependencies.append(dep)
        self._commit(candidate)

    def _remove(self, index):
        candidate = self._project.components.model_copy(deep=True)
        if 0 <= index < len(candidate.dependencies):
            del candidate.dependencies[index]
            self._commit(candidate)

    def _idf_edited(self):
        if self._project is None:
            return
        candidate = self._project.components.model_copy(deep=True)
        candidate.idf_version_constraint = self.idf_edit.text().strip()
        if not candidate.idf_version_constraint:
            self.idf_edit.setText(self._project.components.idf_version_constraint)
            self._notice("IDF 版本约束不能为空；已保留原值。")
            return
        self._commit(candidate)

    def _dependency_edited(self, item):
        row, col = item.row(), item.column()
        if self._project is None or col not in (1, 2, 3, 4):
            return
        candidate = self._project.components.model_copy(deep=True)
        dep = candidate.dependencies[row]
        if col == 1:
            dep.version = item.text().strip() or "*"
        elif col == 2:
            dep.rules = [line.strip() for line in item.text().splitlines() if line.strip()]
        elif col == 3:
            dep.pre_release = item.checkState() == Qt.CheckState.Checked
        else:
            dep.require = item.checkState() == Qt.CheckState.Checked
        self._commit(candidate)

    def _notice(self, text):
        self.edit_status.setText(text)
        self.edit_status.setVisible(bool(text))

    def _commit(self, candidate):
        current = self._project.components
        try:
            preview = self.registry.render_manifest(candidate)
        except (ValueError, TypeError) as exc:
            self._sync_config(force=True)
            self._notice(f"清单未更改：{exc}")
            return False
        changed = candidate != current
        if changed:
            current.idf_version_constraint = candidate.idf_version_constraint
            current.dependencies[:] = candidate.dependencies
        self._sync_config(force=True, preview=preview)
        if changed:
            self._recommend()
            self._notice("")
            self.components_modified.emit()
        return True

    def _sync_config(self, *, force=False, preview=None):
        config = self._project.components
        if not force and config == self._snapshot:
            return
        if self.idf_edit.text() != config.idf_version_constraint:
            self.idf_edit.setText(config.idf_version_constraint)
        table = self.dependencies_table
        old_names = [] if self._snapshot is None else [d.name for d in self._snapshot.dependencies]
        new_names = [d.name for d in config.dependencies]
        with QSignalBlocker(table):
            if old_names != new_names or self._snapshot is None:
                table.setRowCount(0)
                table.setRowCount(len(new_names))
                for row in range(len(new_names)):
                    for col in range(5):
                        item = QTableWidgetItem()
                        if col == 0 or col >= 3:
                            item.setFlags(_READ_ONLY if col == 0 else _CHECKABLE)
                        table.setItem(row, col, item)
                    remove = QPushButton("移除")
                    remove.setAccessibleName(f"移除 {new_names[row]}")
                    remove.clicked.connect(lambda _=False, i=row: self._remove(i))
                    table.setCellWidget(row, 5, remove)
                self._mark_added()
            for row, dep in enumerate(config.dependencies):
                for col, value in enumerate((dep.name, dep.version, "\n".join(dep.rules))):
                    item = table.item(row, col)
                    if item.text() != value:
                        item.setText(value)
                table.item(row, 2).setToolTip("双击编辑，每行一条 if 条件。")
                for col, flag in ((3, dep.pre_release), (4, dep.require)):
                    table.item(row, col).setCheckState(Qt.CheckState.Checked if flag else Qt.CheckState.Unchecked)
        if preview is None:
            try:
                preview = self.registry.render_manifest(config)
            except (ValueError, TypeError) as exc:
                preview = f"# 无法预览当前清单：{exc}"
        if self.yaml_preview.toPlainText() != preview:
            self.yaml_preview.setPlainText(preview)
        self._snapshot = config.model_copy(deep=True)

    def _manual_add(self):
        dialog = _ManualDialog(self._names(), self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._add(dialog.dependency())
        dialog.deleteLater()

    def _import_yaml(self):
        filename, _ = QFileDialog.getOpenFileName(self, "导入组件依赖清单", "", _YAML_FILTER)
        if not filename:
            return
        try:
            with Path(filename).open("rb") as source:
                data = source.read(_MAX_IMPORT_BYTES + 1)
            if len(data) > _MAX_IMPORT_BYTES:
                raise ValueError("文件超过 2 MiB。")
            parsed = self.registry.parse_manifest(data.decode("utf-8-sig"))
            count = len(self._project.components.dependencies)
            if count and parsed != self._project.components:
                answer = QMessageBox.question(self, "替换已选依赖？",
                                              f"将以新清单替换当前 {count} 个依赖及 IDF 版本约束。是否继续？",
                                              QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                              QMessageBox.StandardButton.Cancel)
                if answer != QMessageBox.StandardButton.Yes:
                    return
            if self._commit(parsed):
                self._notice(f"已导入 {len(parsed.dependencies)} 个依赖。")
        except (OSError, ValueError, TypeError) as exc:
            self._notice(f"导入失败，原清单未改动：{exc}")

    def _export_yaml(self):
        filename, _ = QFileDialog.getSaveFileName(self, "导出组件依赖清单", "idf_component.yml", _YAML_FILTER)
        if not filename:
            return
        try:
            data = self.registry.render_manifest(self._project.components).encode("utf-8")
            out = QSaveFile(filename)
            if not out.open(QIODevice.OpenModeFlag.WriteOnly):
                raise OSError(out.errorString())
            if out.write(data) != len(data) or not out.commit():
                raise OSError(out.errorString())
            self._notice(f"已导出至 {Path(filename).name}。")
        except (OSError, ValueError, TypeError) as exc:
            self._notice(f"导出失败：{exc}")
