from inspect import Parameter, signature
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QMainWindow,
    QMessageBox, QPushButton, QSplitter, QStackedWidget, QStyle, QTabWidget, QVBoxLayout, QWidget,
)

from ..ai.settings import AISettings, load_settings, qt_settings
from ..codegen.generator import IdfV61CodeGenerator
from ..core.contracts import (
    CodeGenResult, DiagnosticSeverity, HardwareDBProtocol, HardwareSelection, ProjectConfig, TargetType, ThemeMode,
)
from ..core.drc import DRCEngine
from ..core.hardware_db import HardwareDB
from ..core.project_model import (
    create_default_project, load_project, save_project, sync_hardware_variant,
)
from ..core.router import SignalRouter
try:
    from ..core.component_registry import ComponentRegistry
except ModuleNotFoundError as exc:  # Independently distributed panel can use its built-in offline fallback.
    if exc.name != "esp32cubemx.core.component_registry":
        raise
    ComponentRegistry = None
try:
    from ..core.partitions import PartitionManager
except ModuleNotFoundError as exc:  # A separately installed UI can use the panel's local layout fallback.
    if exc.name != "esp32cubemx.core.partitions":
        raise
    PartitionManager = None
from .ai_assistant_panel import AIAssistantPanel, backend_label
from .ai_settings_dialog import AISettingsDialog
from .chip_selector_dialog import ChipSelectorDialog
from .code_preview_panel import CodePreviewPanel
try:
    from .component_store_panel import ComponentStorePanel
except ModuleNotFoundError as exc:
    if exc.name != "esp32cubemx.ui.component_store_panel":
        raise
    ComponentStorePanel = None
from .diagnostics_panel import DiagnosticsPanel
from .peripheral_panel import PeripheralPanel
from .partition_editor_panel import PartitionEditorPanel
from .pin_table_panel import PinTablePanel
from .pinout_canvas import PinoutCanvas
from .theme import get_stylesheet


class MainWindow(QMainWindow):
    def __init__(self, hw_db: HardwareDBProtocol | None = None, parent=None, *, start_empty: bool = False):
        super().__init__(parent)
        try:
            from .icon_loader import load_app_icon
        except ModuleNotFoundError as exc:
            if exc.name != f"{__package__}.icon_loader":
                raise
            # Standalone window before the optional asset module is installed.
            icon = self.windowIcon()
            if icon.isNull():
                icon = self.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)
        else:
            icon = load_app_icon()
        self._app_icon = icon
        self.setWindowIcon(icon)
        self.hw_db = hw_db if hw_db is not None else HardwareDB()
        self.router = SignalRouter(self.hw_db)
        self.drc = DRCEngine(self.hw_db, self.router)
        self.codegen = IdfV61CodeGenerator(self.hw_db, self.router)
        self.project = None if start_empty else create_default_project(self.hw_db)
        self._path = None
        self._saved = None if start_empty else self.project.model_copy(deep=True)
        self._ai_undo = None
        self._ai_waiting_close = False
        self._ai_store = qt_settings()
        self._theme = ThemeMode.DARK
        self._last_module = (
            (self.project.hardware.module_id, self.project.hardware.variant_id)
            if self.project is not None else (None, None)
        )
        self._errors = 0
        self._warnings = 0
        self._assigned = 0
        self._target_name = ""
        self._arch = ""
        self._refreshing = False
        self.resize(1400, 860)

        self.canvas = PinoutCanvas()
        self.peripheral_panel = PeripheralPanel(self.hw_db, self.router)
        self.diagnostics_panel = DiagnosticsPanel()
        self.pin_table_panel = PinTablePanel()
        self.partition_editor_panel = PartitionEditorPanel(PartitionManager() if PartitionManager else None)
        self.component_store_panel = (ComponentStorePanel(ComponentRegistry() if ComponentRegistry else None)
                                      if ComponentStorePanel else None)
        self.code_preview_panel = CodePreviewPanel()
        self.tabs = QTabWidget()
        self.tabs.addTab(self.diagnostics_panel, "DRC 诊断")
        self.tabs.addTab(self.pin_table_panel, "引脚总表")
        self.tabs.addTab(self.partition_editor_panel, "分区表")
        store = self.component_store_panel
        self._store_tab = self.tabs.addTab(store if store is not None else QLabel("未安装组件商店面板"), "组件商店")
        if store is None:
            self.tabs.setTabEnabled(self._store_tab, False)
            self.tabs.setTabToolTip(self._store_tab, "未安装组件商店面板")
        self.tabs.addTab(self.code_preview_panel, "代码预览")
        vertical = QSplitter(Qt.Orientation.Vertical)
        vertical.addWidget(self.canvas)
        vertical.addWidget(self.tabs)
        # Leave enough room for the partition controls and several editable rows.
        vertical.setSizes([455, 345])
        horizontal = QSplitter()
        horizontal.addWidget(self.peripheral_panel)
        horizontal.addWidget(vertical)
        horizontal.setSizes([310, 1090])
        self._workspace = horizontal
        self.welcome_screen = self._build_welcome_screen()
        self._stack = QStackedWidget()
        self._stack.addWidget(self.welcome_screen)
        self._stack.addWidget(self._workspace)
        self.setCentralWidget(self._stack)

        file = self.menuBar().addMenu("文件")
        self._action(file, "新建工程", self._new, QKeySequence.StandardKey.New)
        self._action(file, "打开工程", self._open, QKeySequence.StandardKey.Open)
        save_act = self._action(file, "保存", self._save, QKeySequence.StandardKey.Save)
        save_as_act = self._action(file, "另存为", lambda: self._save(True), QKeySequence.StandardKey.SaveAs)
        close_proj_act = self._action(file, "关闭工程", self.close_project)
        generate = self._action(file, "⚡ 生成代码 (ESP-IDF v6.1)", self._generate)
        self._action(file, "退出", self.close, QKeySequence.StandardKey.Quit)
        view = self.menuBar().addMenu("视图")
        target = self._action(view, "切换芯片 / 模组视图", self._switch_view)
        theme = self._action(view, "主题切换", self._switch_theme)
        reset_view_act = self._action(view, "适应画布 (Reset View)", self.canvas.reset_view)
        tools = self.menuBar().addMenu("工具")
        try:
            ai_settings = load_settings(self._ai_store, environ={})
        except ValueError:
            ai_settings = AISettings()
        self.ai_panel = AIAssistantPanel(self, ai_settings)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.ai_panel)
        self.ai_panel.hide()
        self.ai_panel.settings_requested.connect(self._ai_settings)
        self.ai_panel.preview_pins.connect(self.canvas.set_preview_gpios)
        self.ai_panel.idle.connect(self._ai_idle)
        tools.addAction(self.ai_panel.toggleViewAction())
        self._action(tools, "AI 设置", self._ai_settings)
        tools.addSeparator()
        check_act = self._action(tools, "运行 DRC", self._check)
        csv_act = self._action(tools, "导出引脚 CSV", lambda: self._export("csv"))
        md_act = self._action(tools, "导出引脚 Markdown", lambda: self._export("md"))
        self._project_actions = (
            save_act, save_as_act, close_proj_act, generate, target, reset_view_act, check_act, csv_act, md_act,
        )
        toolbar = self.addToolBar("工程")
        for action in file.actions()[:3]:
            toolbar.addAction(action)
        toolbar.addAction(target)
        self.variant_combo = QComboBox()
        self.variant_combo.setAccessibleName("模组变体")
        self.variant_combo.currentIndexChanged.connect(self._variant_changed)
        toolbar.addWidget(self.variant_combo)
        self.wifi_toggle = QCheckBox("Wi-Fi")
        self.wifi_toggle.toggled.connect(self._wifi_changed)
        toolbar.addWidget(self.wifi_toggle)
        self.pin_search = QLineEdit()
        self.pin_search.setPlaceholderText("搜索引脚")
        self.pin_search.returnPressed.connect(self._search)
        toolbar.addWidget(self.pin_search)
        toolbar.addAction(theme)
        toolbar.addAction(self.ai_panel.toggleViewAction())
        toolbar.addAction(generate)
        toolbar.widgetForAction(generate).setObjectName("primaryActionButton")

        self.canvas.pin_assign_requested.connect(self._assign)
        self.canvas.pin_clear_requested.connect(self._clear)
        self.canvas.pin_label_requested.connect(self._label)
        self.canvas.pin_lock_toggled.connect(self._lock)
        self.canvas.pin_clicked.connect(self.peripheral_panel.select_gpio)
        self.pin_table_panel.pin_clear_requested.connect(self._clear)
        self.pin_table_panel.pin_label_edited.connect(self._label)
        self.pin_table_panel.gpio_selected.connect(self._select)
        self.peripheral_panel.gpio_focus_requested.connect(self._focus)
        self.diagnostics_panel.gpio_jump_requested.connect(self._focus)
        self.peripheral_panel.project_modified.connect(self.refresh_all)
        self.partition_editor_panel.partitions_modified.connect(self.refresh_all)
        if store is not None:
            store.components_modified.connect(self.refresh_all)
        self.set_theme(ThemeMode.DARK)
        if self.project is None:
            self._enter_welcome_state()
        else:
            self._set_workspace_active(True)
            self.refresh_all()

    def _build_welcome_screen(self) -> QWidget:
        page = QWidget()
        page.setObjectName("welcomeScreen")
        outer = QVBoxLayout(page)
        outer.setContentsMargins(40, 40, 40, 40)
        outer.addStretch(2)

        card = QFrame()
        card.setObjectName("welcomeCard")
        card.setMaximumWidth(720)
        box = QVBoxLayout(card)
        box.setContentsMargins(36, 32, 36, 32)
        box.setSpacing(14)
        box.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        logo = QLabel()
        logo.setObjectName("welcomeLogo")
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if not self._app_icon.isNull():
            logo.setPixmap(self._app_icon.pixmap(84, 84))
        box.addWidget(logo)

        title = QLabel("ESP32CubeMX")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setStyleSheet("font-size: 26px; font-weight: 700;")
        box.addWidget(title)

        subtitle = QLabel("面向 ESP32 全家族与 ESP-IDF v6.1 的图形化引脚、外设、DMA、分区表与组件配置工具")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet("font-size: 13px; opacity: 0.85;")
        box.addWidget(subtitle)

        actions = QHBoxLayout()
        actions.setSpacing(14)
        actions.setAlignment(Qt.AlignmentFlag.AlignCenter)
        new_btn = QPushButton("⚡ 新建工程（选择芯片 / 模组）")
        new_btn.setObjectName("welcomeNewProjectButton")
        new_btn.setMinimumHeight(40)
        new_btn.setStyleSheet(
            "QPushButton { background-color: #E7352C; color: #FFFFFF; font-weight: 700; "
            "padding: 8px 22px; border-radius: 6px; border: none; }"
            "QPushButton:hover { background-color: #F0463D; }"
            "QPushButton:pressed { background-color: #C92A22; }"
        )
        new_btn.clicked.connect(lambda: self._new())
        open_btn = QPushButton("打开已有工程 (.esp32mx)")
        open_btn.setObjectName("welcomeOpenProjectButton")
        open_btn.setMinimumHeight(40)
        open_btn.setStyleSheet("QPushButton { padding: 8px 20px; border-radius: 6px; }")
        open_btn.clicked.connect(self._open)
        actions.addWidget(new_btn)
        actions.addWidget(open_btn)
        box.addLayout(actions)

        chip_hint = QLabel("点击下方芯片快速新建工程，或通过上方「新建工程」自由挑选模组与变体：")
        chip_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        chip_hint.setStyleSheet("font-size: 11px; margin-top: 10px;")
        box.addWidget(chip_hint)

        chips_row = QHBoxLayout()
        chips_row.setSpacing(8)
        chips_row.setAlignment(Qt.AlignmentFlag.AlignCenter)
        for chip_id in self.hw_db.list_chips():
            chip = self.hw_db.get_chip(chip_id)
            btn = QPushButton(chip.display_name + (" (Preview)" if chip.preliminary else ""))
            btn.setObjectName(f"quickChip_{chip_id}")
            btn.clicked.connect(lambda _checked=False, cid=chip_id: self._new_for_chip(cid))
            chips_row.addWidget(btn)
        box.addLayout(chips_row)

        center = QHBoxLayout()
        center.addStretch(1)
        center.addWidget(card, 1)
        center.addStretch(1)
        outer.addLayout(center)
        outer.addStretch(3)
        return page

    def _new_for_chip(self, chip_id: str) -> None:
        matching = [mid for mid in self.hw_db.list_modules()
                    if self.hw_db.get_module(mid).chip_id == chip_id]
        if matching:
            mod = self.hw_db.get_module(matching[0])
            preferred = HardwareSelection(
                target_type=TargetType.MODULE, chip_id=chip_id,
                module_id=mod.module_id, variant_id=mod.default_variant,
            )
        else:
            preferred = HardwareSelection(
                target_type=TargetType.CHIP, chip_id=chip_id, module_id=None, variant_id=None,
            )
        self._new(preferred_hw=preferred)

    def _set_workspace_active(self, active: bool) -> None:
        self._stack.setCurrentWidget(self._workspace if active else self.welcome_screen)
        for action in self._project_actions:
            action.setEnabled(active)
        self.pin_search.setEnabled(active)
        if not active:
            with QSignalBlocker(self.variant_combo), QSignalBlocker(self.wifi_toggle):
                self.variant_combo.clear()
                self.variant_combo.setEnabled(False)
                self.wifi_toggle.setChecked(False)
                self.wifi_toggle.setEnabled(False)

    def _enter_welcome_state(self) -> None:
        self.project = None
        self._ai_undo = None
        self.ai_panel.reset_project()
        self._path = None
        self._saved = None
        self._errors = 0
        self._warnings = 0
        self._assigned = 0
        self._set_workspace_active(False)
        self.setWindowTitle("ESP32CubeMX")
        self.statusBar().showMessage("就绪 · 请点击「新建工程」选择目标芯片，或打开已有 .esp32mx 工程")

    def close_project(self) -> bool:
        if not self._allow_replace():
            return False
        self._enter_welcome_state()
        return True

    def _action(self, menu, label, callback, shortcut=None):
        action = menu.addAction(label)
        action.triggered.connect(lambda _checked=False: callback())
        if shortcut is not None:
            action.setShortcut(shortcut)
        return action

    def _set_project(self, project, path=None):
        hw = project.hardware
        self.hw_db.get_chip(hw.chip_id)
        if hw.target_type == TargetType.MODULE:
            if hw.module_id is None:
                raise ValueError("工程缺少模组型号")
            module = self.hw_db.get_module(hw.module_id)
            if hw.chip_id != module.chip_id or hw.variant_id not in module.variants:
                raise ValueError("模组、芯片或变体组合无效")
        sync_hardware_variant(project, self.hw_db)
        self._ai_undo = None
        self.ai_panel.reset_project()
        self.project = project
        self._path = path
        self._saved = project.model_copy(deep=True)
        if project.hardware.target_type == TargetType.MODULE:
            self._last_module = (project.hardware.module_id, project.hardware.variant_id)
        self._set_workspace_active(True)
        self.refresh_all()
        self.canvas.reset_view()

    def _allow_replace(self):
        if self.project is None or self.project == self._saved:
            return True
        answer = QMessageBox.question(
            self, "未保存的更改", "是否保存当前工程？",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Save:
            return self._save()
        return answer == QMessageBox.StandardButton.Discard

    def confirm_ai_privacy(self, settings) -> bool:
        key = "ai/privacyNoticeV1"
        if self._ai_store.value(key, False, type=bool):
            return True
        box = QMessageBox(self)
        box.setWindowTitle("首次使用 AI 助手")
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(
            f"本次使用：{backend_label(settings)}\n\n"
            "发送后，所选模型可以看到你的提问、当前对话、芯片与模组、引脚和标签、"
            "外设与参数，以及回答所需的规则检查结果。Wi-Fi 的 STA / AP 名称和密码"
            "不会从工程发给模型。请勿在提问或引脚标签中手动写入秘密。\n\n"
            "API 模式将这些内容发送到你设置的接口；Gemini / Codex CLI 使用自己的登录和模型服务。"
            "若要留在本机，可在 AI 设置选择 Ollama 并使用本机地址。草稿须点“应用”才会修改工程。"
        )
        yes = box.addButton("同意并发送", QMessageBox.ButtonRole.AcceptRole)
        no = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(no)
        box.exec()
        if box.clickedButton() is not yes:
            return False
        self._ai_store.setValue(key, True)
        return True

    def _ai_settings(self):
        if self.ai_panel.busy:
            self.statusBar().showMessage("请先停止当前 AI 请求，再切换模型。", 3000)
            return
        dialog = AISettingsDialog(self.ai_panel.settings, self._ai_store, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.ai_panel.set_settings(dialog.selected)
        dialog.deleteLater()

    def apply_ai_changes(self, draft, *, expected=None) -> bool:
        current = self.project
        if (current is None or not isinstance(draft, ProjectConfig) or current == draft
                or (expected is not None and current != expected)):
            return False
        # Independently guard fields no AI tool has permission to change.
        protected = ("wifi", "hardware", "meta", "components", "partitions")
        if any(getattr(current, key) != getattr(draft, key) for key in protected):
            return False
        if any(pin.locked and draft.pins.get(gpio) != pin for gpio, pin in current.pins.items()):
            return False
        self._ai_undo = self.project.model_copy(deep=True), draft.model_copy(deep=True)
        self.project = draft.model_copy(deep=True)
        # _saved and _path belong to the open document. Applying is not a save.
        self.refresh_all()
        return True

    def can_undo_ai_changes(self) -> bool:
        return self._ai_undo is not None and self.project == self._ai_undo[1]

    def undo_ai_changes(self) -> bool:
        # Replacing the whole document after subsequent manual edits would lose them.
        if not self.can_undo_ai_changes() or self.ai_panel.busy:
            return False
        self.project = self._ai_undo[0]
        self._ai_undo = None
        self.refresh_all()
        self.ai_panel._say("提示", "已撤销本次 AI 修改，工程恢复到应用前。")
        return True

    def _ai_idle(self):
        if self._ai_waiting_close:
            self._ai_waiting_close = False
            QTimer.singleShot(0, self.close)

    def closeEvent(self, event):
        if self.ai_panel.busy:
            # Do not destroy a running QThread or freeze the event loop in wait().
            self._ai_waiting_close = True
            self.ai_panel.stop()
            event.ignore()
            return
        if self._allow_replace():
            super().closeEvent(event)
        else:
            event.ignore()

    def _new(self, preferred_hw: HardwareSelection | None = None):
        if not self._allow_replace():
            return
        initial_hw = preferred_hw if preferred_hw is not None else (
            self.project.hardware if self.project is not None else None
        )
        dialog = ChipSelectorDialog(self.hw_db, initial_hw, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            hw = dialog.selected_hardware()
            project_name = (
                dialog.selected_project_name()
                if hasattr(dialog, "selected_project_name")
                else f"{hw.chip_id}_app"
            )
            try:
                self._set_project(create_default_project(
                    self.hw_db, hw.target_type, hw.chip_id, hw.module_id, hw.variant_id,
                    project_name=project_name, validate_name=True,
                ))
            except (ValueError, KeyError) as exc:
                QMessageBox.warning(self, "无法创建工程", str(exc))

    def _open(self):
        if not self._allow_replace():
            return
        filename, _ = QFileDialog.getOpenFileName(self, "打开工程", "", "ESP32CubeMX (*.esp32mx)")
        if filename:
            try:
                self._set_project(load_project(Path(filename)), Path(filename))
            except (OSError, ValueError, KeyError) as exc:
                QMessageBox.warning(self, "无法打开工程", str(exc))

    def _save(self, save_as=False):
        if self.project is None:
            return False
        path = self._path
        if path is None or save_as:
            filename, _ = QFileDialog.getSaveFileName(
                self, "保存工程", str(path or self.project.meta.project_name),
                "ESP32CubeMX (*.esp32mx)",
            )
            if not filename:
                return False
            path = Path(filename)
            if path.suffix.lower() != ".esp32mx":
                path = path.with_suffix(".esp32mx")
        try:
            save_project(self.project, path)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "无法保存工程", str(exc))
            return False
        self._path = path
        self._saved = self.project.model_copy(deep=True)
        self._update_status()
        return True

    def _switch_view(self):
        if self.project is None:
            return
        hw = self.project.hardware
        if hw.target_type == TargetType.MODULE:
            self._last_module = (hw.module_id, hw.variant_id)
            hw.target_type, hw.module_id, hw.variant_id = TargetType.CHIP, None, None
        else:
            module_id, variant_id = self._last_module
            matching = [mid for mid in self.hw_db.list_modules()
                        if self.hw_db.get_module(mid).chip_id == hw.chip_id]
            if not matching:
                self.statusBar().showMessage("当前芯片没有模组视图", 2500)
                return
            module = self.hw_db.get_module(module_id if module_id in matching else matching[0])
            hw.target_type = TargetType.MODULE
            hw.module_id = module.module_id
            hw.variant_id = (variant_id if module_id == module.module_id and variant_id in module.variants
                             else module.default_variant)
        sync_hardware_variant(self.project, self.hw_db)
        self.refresh_all()
        self.canvas.reset_view()

    def _variant_changed(self, index):
        if self.project is None or index < 0 or self.project.hardware.target_type != TargetType.MODULE:
            return
        self.project.hardware.variant_id = self.variant_combo.itemData(index)
        sync_hardware_variant(self.project, self.hw_db)
        self.refresh_all()

    def _wifi_changed(self, enabled):
        if self.project is None:
            return
        if enabled and not self.wifi_toggle.isEnabled():
            with QSignalBlocker(self.wifi_toggle):
                self.wifi_toggle.setChecked(False)
            return
        self.project.system.wifi_enabled = enabled
        self.refresh_all()

    def _assign(self, gpio, signal):
        self._edit_pin(self.router.assign_signal, gpio, signal)

    def _clear(self, gpio):
        self._edit_pin(self.router.clear_pin, gpio)

    def _label(self, gpio, label):
        self._edit_pin(self.router.set_user_label, gpio, label)

    def _lock(self, gpio, locked):
        self._edit_pin(self.router.set_pin_locked, gpio, locked)

    def _edit_pin(self, fn, *args):
        if self.project is None:
            return
        try:
            fn(self.project, *args)
        except (ValueError, KeyError) as exc:
            QMessageBox.warning(self, "无法修改引脚", str(exc))
        self.refresh_all()

    def _select(self, gpio):
        self.peripheral_panel.select_gpio(gpio)
        self._focus(gpio)

    def _focus(self, gpio):
        self.canvas.highlight_gpio(gpio, center_on=True)

    def _search(self):
        matches = self.canvas.search_pins(self.pin_search.text().strip())
        if matches:
            self._select(matches[0])
        else:
            self.statusBar().showMessage("未找到匹配的引脚", 2500)

    def _check(self):
        if self.project is None:
            return
        self.refresh_all()
        self.tabs.setCurrentWidget(self.diagnostics_panel)

    def _export(self, ext):
        if self.project is None:
            return
        filename, _ = QFileDialog.getSaveFileName(
            self, "导出引脚表", f"pins.{ext}", f"引脚表 (*.{ext})",
        )
        if not filename:
            return
        export = self.pin_table_panel.export_csv if ext == "csv" else self.pin_table_panel.export_markdown
        try:
            path = Path(filename)
            export(path if path.suffix else path.with_suffix(f".{ext}"))
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, "导出失败", str(exc))

    def _switch_theme(self):
        self.set_theme(ThemeMode.LIGHT if self._theme == ThemeMode.DARK else ThemeMode.DARK)

    def set_theme(self, mode: ThemeMode) -> None:
        self._theme = mode
        self.setStyleSheet(get_stylesheet(mode))
        self.canvas.set_theme(mode)
        self.partition_editor_panel.set_theme(mode)
        if self.component_store_panel is not None:
            self.component_store_panel.set_theme(mode)
        self.code_preview_panel.set_theme(mode)

    def generate_code_to_dir(self, output_dir: Path) -> CodeGenResult:
        if self.project is None:
            raise ValueError("尚未打开任何工程。")
        return self.codegen.generate_to_dir(self.project, output_dir)

    def _generate(self):
        if self.project is None:
            return
        self.refresh_all()
        if self._errors:
            choice = QMessageBox.warning(
                self, "仍有 DRC 错误", f"当前有 {self._errors} 项 DRC 错误，仍要生成代码？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if choice != QMessageBox.StandardButton.Yes:
                return
        output = QFileDialog.getExistingDirectory(self, "选择生成目录")
        if not output:
            return
        try:
            result = self.generate_code_to_dir(Path(output))
        except (ValueError, OSError, RuntimeError) as exc:
            QMessageBox.warning(self, "生成失败", str(exc))
            return
        preserved = [
            f"{file.rel_path}: {', '.join(file.preserved_user_blocks)}"
            for file in result.files if file.preserved_user_blocks
        ]
        QMessageBox.information(
            self, "代码已生成",
            f"{output}\n已生成 {len(result.files)} 个文件。\n\n保留的 USER CODE 区块：\n"
            + ("\n".join(preserved) or "无")
            + ("\n\n生成提示：\n" + "\n".join(result.warnings) if result.warnings else ""),
        )

    def _update_status(self):
        if self.project is None:
            self.setWindowTitle("ESP32CubeMX")
            self.statusBar().showMessage("就绪 · 请点击「新建工程」选择目标芯片，或打开已有 .esp32mx 工程")
            return
        count = len(self.project.components.dependencies)
        # Keep the name editable even after saving under a different filename.
        title_name = self.project.meta.project_name or (self._path.name if self._path else "未命名工程")
        dirty = self.project != self._saved
        self.setWindowTitle(f"{title_name}{'*' if dirty else ''} — ESP32CubeMX")
        self.statusBar().showMessage(
            f"{self._target_name} · {self._arch} · ESP-IDF v{self.project.meta.idf_version} · "
            f"{'自定义分区表' if self.project.partitions.use_custom_table else '默认分区表'} · "
            f"已分配 {self._assigned} 个引脚 · DRC：{self._errors} 错误 / {self._warnings} 警告"
            + (f" · 组件: {count}" if count else "")
        )

    def refresh_all(self) -> None:
        if self._refreshing or self.project is None:
            return
        self._refreshing = True
        try:
            hw = self.project.hardware
            chip = self.hw_db.get_chip(hw.chip_id)
            module = self.hw_db.get_module(hw.module_id) if hw.target_type == TargetType.MODULE else None
            self._target_name = (
                f"{module.display_name} ({module.variants[hw.variant_id].display_name})"
                if module else f"{chip.display_name} ({chip.package_name})"
            )
            self._arch = {"riscv32": "RISC-V", "xtensa": "Xtensa"}.get(chip.arch.lower(), chip.arch)
            has_wifi = getattr(chip, "has_wifi", True)
            with QSignalBlocker(self.variant_combo), QSignalBlocker(self.wifi_toggle):
                self.variant_combo.clear()
                if module:
                    for key, spec in module.variants.items():
                        self.variant_combo.addItem(spec.display_name, key)
                    self.variant_combo.setCurrentIndex(self.variant_combo.findData(hw.variant_id))
                self.variant_combo.setEnabled(module is not None)
                self.wifi_toggle.setEnabled(has_wifi)
                self.wifi_toggle.setToolTip("启用或关闭片上 Wi-Fi" if has_wifi else "当前芯片无内置 Wi-Fi")
                self.wifi_toggle.setChecked(has_wifi and self.project.system.wifi_enabled)
            diags = self.drc.run_checks(self.project)
            pin_views = self.router.build_resolved_pin_views(self.project, diags)
            # Third-party/Phase 1 canvases do not take this keyword. Inspect the
            # signature rather than swallowing a TypeError from inside a renderer.
            render = self.canvas.render_hardware
            params = signature(render).parameters
            supports_badge = "preliminary" in params or any(p.kind == Parameter.VAR_KEYWORD for p in params.values())
            render(
                hw.target_type, self._target_name, f"ESP-IDF v{self.project.meta.idf_version}",
                pin_views, lambda gpio: self.router.get_available_signals_for_gpio(self.project, gpio),
                **({"preliminary": getattr(chip, "preliminary", False)} if supports_badge else {}),
            )
            self.peripheral_panel.set_project(self.project, diags)
            self.diagnostics_panel.set_diagnostics(diags)
            self.pin_table_panel.set_pin_views(pin_views)
            self.partition_editor_panel.set_project(self.project)
            if self.component_store_panel is not None:
                self.component_store_panel.set_project(self.project, chip)
            try:
                preview = self.codegen.preview(self.project)
            except (ValueError, RuntimeError) as exc:
                preview = CodeGenResult(warnings=[str(exc)])
            self.code_preview_panel.set_codegen_result(preview)
            self._errors = sum(d.severity == DiagnosticSeverity.ERROR for d in diags)
            self._warnings = sum(d.severity == DiagnosticSeverity.WARNING for d in diags)
            self._assigned = sum(bool(assignment.signal_id) for assignment in self.project.pins.values())
            self.tabs.setTabText(0, f"DRC 诊断 ({self._errors}E / {self._warnings}W)")
            self.tabs.setTabText(self._store_tab, f"组件商店 ({len(self.project.components.dependencies)})")
            self._update_status()
            if self._ai_undo is not None and self.project != self._ai_undo[1]:
                self._ai_undo = None
            self.ai_panel.sync_project()
        finally:
            self._refreshing = False
