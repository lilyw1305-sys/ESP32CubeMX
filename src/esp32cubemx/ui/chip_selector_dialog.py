"""Choose catalogue hardware, showing SoC capability separately from the fitted memory."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFrame, QGridLayout,
                               QHBoxLayout, QLabel, QLineEdit, QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from esp32cubemx.core.contracts import (
    HardwareDBProtocol, HardwareSelection, ResolvedPinView, TargetType,
)
from esp32cubemx.core.project_model import validate_cmake_project_name
from .pinout_canvas import PinoutCanvas


def _label(text="", name=""):
    label = QLabel(text)
    label.setObjectName(name)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


class ChipSelectorDialog(QDialog):
    def __init__(self, hw_db: HardwareDBProtocol, current: HardwareSelection | None = None,
                 parent: QWidget | None = None, *, project_name: str | None = None):
        super().__init__(parent)
        self.hw_db = hw_db
        self.setWindowTitle("新建工程 · 选择芯片或模组")
        self.resize(960, 640)
        self._selection = (current or HardwareSelection()).model_copy()
        self._user_edited_name = project_name is not None
        self.project_name_edit = QLineEdit(project_name if project_name is not None else f"{self._selection.chip_id}_app")
        self.project_name_edit.setObjectName("projectNameInput")
        self.project_name_edit.setAccessibleName("工程名称 (CMake)")
        self.project_name_edit.setPlaceholderText("例如：my_esp32_app（英文字母/数字/_/-，须以字母或 _ 开头）")
        self.project_name_hint = _label("", "projectNameHint")
        self.kind = QComboBox()
        self.kind.addItem("模组 (Module)", TargetType.MODULE.value)
        self.kind.addItem("裸片 (SoC)", TargetType.CHIP.value)
        self.device = QComboBox()
        self.variant = QComboBox()
        self.preview = PinoutCanvas(self)
        self.preview.setMinimumSize(270, 200)
        if isinstance(getattr(parent, "canvas", None), PinoutCanvas):
            self.preview.set_theme(parent.canvas.mode)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                        QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("创建工程")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        self.buttons.accepted.connect(self._try_accept)
        self.buttons.rejected.connect(self.reject)
        name_box = QVBoxLayout()
        name_row = QHBoxLayout()
        name_row.addWidget(_label("工程名称 (CMake)", "specCaption"))
        name_row.addWidget(self.project_name_edit, 1)
        name_box.addLayout(name_row)
        name_box.addWidget(self.project_name_hint)
        form = QGridLayout()
        for column, (caption, combo) in enumerate((("目标类型", self.kind), ("芯片或模组", self.device),
                                                  ("模组变体", self.variant))):
            combo.setAccessibleName(caption)
            form.addWidget(_label(caption, "specCaption"), 0, column)
            form.addWidget(combo, 1, column)
            form.setColumnStretch(column, 1 if column == 0 else 2)
        card = QFrame()
        card.setObjectName("hardwareSpecCard")
        side = QVBoxLayout(card)
        side.setContentsMargins(14, 12, 14, 12)
        side.setSpacing(7)
        self.spec_title = _label(name="specTitle")
        self.package = _label(name="specCaption")
        self.notice = _label(name="previewNotice")
        self.details = _label()
        self.details.setObjectName("chipCapabilities")
        self.memory = _label()
        self.reserved = _label(name="specCaption")
        self.radio_caption = _label("无线协议", "specCaption")
        for label in (self.spec_title, self.package, self.notice, self.details, self.radio_caption):
            side.addWidget(label)
        badges = QGridLayout()
        badges.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.radio_badges = []
        for i in range(3):
            badge = _label(name="wirelessBadge")
            badge.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
            self.radio_badges.append(badge)
            badges.addWidget(badge, i // 2, i % 2)
        side.addLayout(badges)
        side.addWidget(self.memory)
        side.addWidget(self.reserved)
        side.addStretch()
        sidebar = QScrollArea()
        sidebar.setFrameShape(QFrame.Shape.NoFrame)
        sidebar.setMinimumWidth(235)
        sidebar.setWidgetResizable(True)
        sidebar.setWidget(card)
        content = QHBoxLayout()
        drawing = QVBoxLayout()
        drawing.addWidget(self.preview, 1)
        drawing.addWidget(_label("滚轮缩放 · 拖动画布平移 · 引脚为俯视示意，非机械尺寸图", "specCaption"))
        content.addLayout(drawing, 3)
        content.addWidget(sidebar, 2)
        layout = QVBoxLayout(self)
        layout.addLayout(name_box)
        layout.addLayout(form)
        layout.addLayout(content, 1)
        layout.addWidget(self.buttons)
        self.project_name_edit.textEdited.connect(self._on_name_edited)
        self.project_name_edit.textChanged.connect(lambda _: self._update_ok_state())
        self.kind.setCurrentIndex(self.kind.findData(self._selection.target_type.value))
        self._reload_devices(self._selection)
        self.kind.currentIndexChanged.connect(lambda _: self._reload_devices())
        self.device.currentIndexChanged.connect(lambda _: self._reload_variants())
        self.variant.currentIndexChanged.connect(lambda _: self._refresh())

    def _on_name_edited(self, _text: str):
        self._user_edited_name = True

    def _hardware_valid(self) -> bool:
        module_mode = self.kind.currentData() == TargetType.MODULE.value
        device, variant = self.device.currentData(), self.variant.currentData()
        return bool(device and (not module_mode or variant))

    def _update_ok_state(self) -> bool:
        name = self.project_name_edit.text()
        name_ok, reason = validate_cmake_project_name(name)
        if name_ok:
            self.project_name_hint.setText(f"✓ 符合 CMake 命名规则：将生成 project({name})")
            self.project_name_hint.setStyleSheet("color: #309663; font-size: 11px;")
        else:
            self.project_name_hint.setText(f"✗ {reason}")
            self.project_name_hint.setStyleSheet("color: #e05252; font-size: 11px; font-weight: 600;")
        can_accept = self._hardware_valid() and name_ok
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(can_accept)
        return can_accept

    def _try_accept(self):
        if self._update_ok_state():
            self.accept()

    def _reload_devices(self, preferred=None):
        module = self.kind.currentData() == TargetType.MODULE.value
        self.device.blockSignals(True)
        self.device.clear()
        if module:
            for id_ in self.hw_db.list_modules():
                self.device.addItem(self.hw_db.get_module(id_).display_name, id_)
        else:
            for id_ in self.hw_db.list_chips():
                self.device.addItem(self.hw_db.get_chip(id_).display_name, id_)
        if preferred:
            index = self.device.findData(preferred.module_id if module else preferred.chip_id)
            if index != -1:
                self.device.setCurrentIndex(index)
        self.device.blockSignals(False)
        self._reload_variants(preferred.variant_id if preferred else None)

    def _reload_variants(self, preferred=None):
        is_module = self.kind.currentData() == TargetType.MODULE.value
        self.variant.blockSignals(True)
        self.variant.clear()
        if is_module and self.device.currentData():
            module = self.hw_db.get_module(self.device.currentData())
            for key, spec in module.variants.items():
                self.variant.addItem(spec.display_name, key)
            index = self.variant.findData(preferred or module.default_variant)
            if index != -1:
                self.variant.setCurrentIndex(index)
        self.variant.setEnabled(is_module and self.variant.count() > 0)
        self.variant.blockSignals(False)
        self._refresh()

    def _refresh(self):
        module_mode = self.kind.currentData() == TargetType.MODULE.value
        device, variant = self.device.currentData(), self.variant.currentData()
        valid = self._hardware_valid()
        if not valid:
            self._update_ok_state()
            self.details.setText("没有可用的目标或变体。")
            for label in (self.spec_title, self.package, self.notice, self.radio_caption, self.memory,
                          self.reserved, *self.radio_badges):
                label.hide()
            self.preview.render_hardware(TargetType(self.kind.currentData()), "无可用目标", "", [])
            return
        if module_mode:
            module = self.hw_db.get_module(device)
            chip = self.hw_db.get_chip(module.chip_id)
            spec = module.variants[variant]
            self._selection = HardwareSelection(target_type=TargetType.MODULE, chip_id=module.chip_id,
                                                 module_id=device, variant_id=variant)
            title = module.display_name
            subtitle = f"{module.package_name} · {spec.display_name}"
            ram = (f"{spec.psram_size_mb} MB · {spec.psram_mode.value.upper()}"
                   if spec.psram_size_mb else "未配置")
            storage = [f"此变体 Flash：{spec.flash_size_mb} MB · {spec.flash_mode.upper()}",
                       f"此变体 PSRAM：{ram}", f"VDD_SPI：{spec.vdd_spi_voltage}", spec.notes]
        else:
            chip = self.hw_db.get_chip(device)
            self._selection = HardwareSelection(target_type=TargetType.CHIP, chip_id=device,
                                                 module_id=None, variant_id=None)
            title, subtitle = chip.display_name, chip.package_name
            storage = ["裸片视图不指定 Flash 容量。"]
        pins = self.hw_db.get_physical_pins(self._selection)
        if not self._user_edited_name:
            self.project_name_edit.blockSignals(True)
            self.project_name_edit.setText(f"{chip.chip_id}_app")
            self.project_name_edit.blockSignals(False)
        self._update_ok_state()
        reserved = self.hw_db.get_reserved_gpios(self._selection)
        arch = {"xtensa": "Xtensa", "riscv32": "RISC-V (32 位)"}.get(chip.arch, chip.arch)
        exposed = len({pin.gpio for pin in pins if pin.gpio is not None})
        gpio_line = f"GPIO 总数：{len(chip.gpios)}"
        if module_mode:
            gpio_line += f"（模组引出 {exposed}）"
        self.spec_title.setText(title)
        self.package.setText(subtitle)
        self.details.setText("\n".join((f"芯片架构：{arch}", f"最高主频：{chip.max_cpu_freq_mhz} MHz",
                                      gpio_line, f"PSRAM 支持：{'是' if chip.has_psram_support else '否'}")))
        # The frozen schema exposes radio presence, not the Wi-Fi generation. Only label
        # known 802.11ax parts as Wi-Fi 6 (Espressif series datasheets).
        radios = []
        if chip.has_wifi:
            radios.append({
                "esp32c5": "双频 Wi-Fi 6",
                "esp32c6": "Wi-Fi 6",
                "esp32c61": "Wi-Fi 6",
                "esp32s31": "Wi-Fi 6",
            }.get(chip.chip_id, "Wi-Fi"))
        if chip.has_ble:
            radios.append("BLE")
        if chip.has_ieee802154:
            radios.append("IEEE 802.15.4")
        radios = radios or ["无内置无线"]
        for i, badge in enumerate(self.radio_badges):
            badge.setVisible(i < len(radios))
            if i < len(radios):
                badge.setText(radios[i])
        self.notice.setText("预览型号 · 基于公开预览规格，量产参数和引脚请以最新版数据手册为准。")
        self.notice.setVisible(chip.preliminary)
        self.memory.setText("\n".join(s for s in storage if s))
        self.reserved.setText("芯片或变体保留：" + "、".join(f"GPIO{n}" for n in sorted(reserved)))
        self.reserved.setVisible(bool(reserved))
        for label in (self.spec_title, self.package, self.radio_caption, self.memory):
            label.show()
        self.preview.render_hardware(self._selection.target_type, title, subtitle, [
            ResolvedPinView(pin_number=p.pin_number, pad_name=p.name, pin_type=p.pin_type,
                            side=p.side, order_on_side=p.order_on_side, gpio=p.gpio,
                            capabilities=chip.gpios.get(p.gpio), is_reserved=p.gpio in reserved,
                            reserved_reason=reserved.get(p.gpio, ""))
            for p in pins
        ], preliminary=chip.preliminary)

    def selected_hardware(self) -> HardwareSelection:
        return self._selection.model_copy()

    def selected_project_name(self) -> str:
        return self.project_name_edit.text().strip()
