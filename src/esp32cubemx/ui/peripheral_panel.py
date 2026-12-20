"""Chip-aware editors; presentation text is separate from persistent IDs and values."""
from functools import partial

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QHeaderView, QLabel,
                               QLineEdit, QPushButton, QScrollArea, QSpinBox, QSplitter, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from esp32cubemx.core import project_model
from esp32cubemx.core.contracts import (
    ConsoleChannel, Diagnostic, DiagnosticSeverity, DriveStrength, GpioMode,
    HardwareDBProtocol, ProjectConfig, PsramMode, PullMode, RouterProtocol, RoutingType,
)


LABELS = {
    "project_name": "工程名称",
    "cpu_freq_mhz": "CPU 主频 (MHz)", "flash_size_mb": "Flash 容量 (MB)",
    "psram_mode": "PSRAM 模式", "psram_size_mb": "PSRAM 容量 (MB)",
    "wifi_enabled": "启用 Wi-Fi", "console_channel": "默认控制台",
    "freertos_hz": "FreeRTOS Tick (Hz)", "log_default_level": "默认日志级别",
    "user_label": "用户标签", "gpio_mode": "GPIO 模式", "pull": "上下拉",
    "drive_strength": "驱动能力", "init_level": "初始电平", "locked": "锁定引脚",
    "enabled": "启用外设", "baud_rate": "波特率", "data_bits": "数据位",
    "parity": "校验位", "stop_bits": "停止位", "flow_ctrl": "硬件流控",
    "rx_buffer_size": "接收缓冲区 (字节)", "tx_buffer_size": "发送缓冲区 (字节)",
    "clk_speed_hz": "I2C 时钟 (Hz)", "enable_internal_pullup": "内部上拉",
    "glitch_ignore_cnt": "毛刺滤波周期", "clock_speed_hz": "SPI 时钟 (Hz)",
    "max_transfer_sz": "最大传输字节", "dma_channel": "DMA 通道", "dma_burst_size": "DMA 突发长度",
    "timer_num": "定时器编号", "frequency_hz": "PWM 频率 (Hz)",
    "duty_resolution_bits": "分辨率 (bit)", "duty_percent": "占空比 (%)",
    "clk_cfg": "时钟源", "alarm_count": "报警计数", "auto_reload": "自动重载",
    "atten": "ADC 衰减", "bitwidth": "ADC 位宽",
    "mem_block_symbols": "符号内存块 (符号数)", "trans_queue_depth": "事务队列深度",
    "sample_rate_hz": "采样率 (Hz)", "data_bit_width": "位宽 (bit)", "slot_mode": "声道模式",
    "bitrate": "仲裁段波特率 (Hz)", "tx_queue_depth": "发送队列深度", "enable_self_test": "自测模式",
    "enable_fd": "启用 CAN FD (高速数据段)", "data_bitrate": "数据段波特率 (Hz)",
    "sp_permill": "仲裁段采样点 (‰)", "data_sp_permill": "数据段采样点 (‰)",
    "enable_listen_only": "只听模式", "no_receive_rtr": "忽略 RTR 帧",
    "with_dma": "启用 GDMA 传输 (with_dma)", "dma_desc_num": "DMA 描述符数",
    "dma_frame_num": "单帧采样数", "auto_clear": "空闲自动清零 DMA",
    "sample_freq_hz": "采样频率 (Hz)", "dma_max_store_buf_size": "DMA 缓存上限 (字节)",
    "dma_conv_frame_size": "DMA 帧大小 (字节)", "initial_value": "初始输出值 (0–255)",
    "freq_hz": "输出采样频率 (Hz)", "dma_buf_size": "DMA 缓冲区大小 (字节)",
    "period_ticks": "周期 (计数值)", "duty_ticks": "比较值 (计数值)",
    "bus_width": "数据线宽度 (位)", "max_freq_khz": "最高时钟 (kHz)",
    "dma_enabled": "启用 DMA", "dma_buffer_size": "DMA 缓冲区大小 (字节)",
    "data_width": "并行位宽 (位)", "clk_hz": "传输时钟 (Hz)", "max_transfer_size": "单次最大传输 (字节)",
    "phy_type": "PHY 型号", "phy_addr": "PHY 地址", "speed_mbps": "目标链路速率 (Mbps)",
    "dma_burst_len": "DMA 突发长度", "role": "USB 角色", "speed": "USB 速率",
    "interface": "接口类型", "pclk_hz": "像素时钟 (Hz)", "dma_double_buffer": "双缓冲 DMA",
    "low_limit": "PCNT 计数下限", "high_limit": "PCNT 计数上限", "glitch_filter_ns": "毛刺滤波 (ns)",
    "ssid": "STA SSID", "password": "STA 密码", "ap_ssid": "热点 SSID", "ap_password": "热点密码",
    "max_retry": "最大重试次数",
    "ap_channel": "热点信道", "ap_max_conn": "热点最大连接数", "init_nvs": "初始化 NVS",
}
FAMILY_LABELS = {
    ("gptimer", "resolution_hz"): "计数分辨率 (Hz)", ("gptimer", "direction"): "计数方向",
    ("rmt", "resolution_hz"): "RMT 分辨率 (Hz)", ("rmt", "direction"): "RMT 方向 (TX/RX)",
    ("i2s", "mode"): "I2S 模式", ("wifi", "mode"): "Wi-Fi 模式 (STA/AP/APSTA)",
    ("adc", "mode"): "采样模式", ("dac", "mode"): "输出模式",
    ("mcpwm", "resolution_hz"): "计数分辨率 (Hz)", ("parlio", "direction"): "传输方向",
    ("i3c", "clk_speed_hz"): "I3C 时钟 (Hz)", ("spi", "dma_burst_size"): "DMA 突发长度 (dma_burst_size)",
}
CHOICES = {
    "psram_mode": tuple(PsramMode),
    "console_channel": tuple(ConsoleChannel), "log_default_level": ("NONE", "ERROR", "WARN", "INFO", "DEBUG", "VERBOSE"),
    "gpio_mode": tuple(GpioMode), "pull": tuple(PullMode), "drive_strength": tuple(DriveStrength),
    "init_level": (0, 1), "data_bits": (5, 6, 7, 8), "parity": ("NONE", "EVEN", "ODD"),
    "stop_bits": (1, 2), "flow_ctrl": ("DISABLE", "RTS", "CTS", "CTS_RTS"),
    "atten": ("ADC_ATTEN_DB_0", "ADC_ATTEN_DB_2_5", "ADC_ATTEN_DB_6", "ADC_ATTEN_DB_12"),
    "bitwidth": ("ADC_BITWIDTH_DEFAULT", "ADC_BITWIDTH_12"),
    "dma_channel": ("SPI_DMA_CH_AUTO", "SPI_DMA_DISABLED"),
    "data_bit_width": (8, 16, 24, 32), "slot_mode": ("STEREO", "MONO"),
    "bus_width": (1, 4), "data_width": (1, 2, 4, 8, 16),
    "phy_type": ("LAN8720", "IP101", "RTL8201", "DP83848", "KSZ80XX"),
    "role": ("DEVICE", "HOST"),
}
FAMILY_CHOICES = {
    ("gptimer", "direction"): ("GPTIMER_COUNT_UP", "GPTIMER_COUNT_DOWN"),
    ("rmt", "direction"): ("tx", "rx"),
    ("i2s", "mode"): ("std_master", "std_slave"), ("wifi", "mode"): ("STA", "AP", "APSTA"),
    ("parlio", "direction"): ("tx", "rx"),
}
# These targets have one native bus when PSRAM is on. P4's 16-line bus has no
# enum in the frozen file format: keep a compatible on-value, but display the
# mode actually emitted by the generator, not "Octal".
NATIVE_PSRAM = {
    "esp32": (PsramMode.QUAD, "四线 (Quad)", "QUAD"),
    "esp32c5": (PsramMode.QUAD, "四线 (Quad)", "QUAD"),
    "esp32c61": (PsramMode.QUAD, "四线 (Quad)", "QUAD"),
    "esp32p4": (PsramMode.OCTAL, "十六线 (HEX)", "HEX"),
    "esp32s31": (PsramMode.OCTAL, "八线 (Octal)", "OCT"),
}
# Keep the exact IDF/config value in itemData, even for translated options.
OPTION_TEXT = {
    "tx": "发送 (TX)", "rx": "接收 (RX)", "std_master": "标准主机", "std_slave": "标准从机",
    "MONO": "单声道", "STEREO": "立体声", "STA": "连接热点 (STA)",
    "AP": "创建热点 (AP)", "APSTA": "同时连接并创建热点 (APSTA)",
    "none": "无", "quad": "四线 (Quad)", "octal": "八线 (Octal)",
    "uart0": "UART0", "usb_serial_jtag": "USB Serial/JTAG", "input": "输入", "output": "输出",
    "output_od": "开漏输出", "input_output": "输入 / 输出", "input_output_od": "输入 / 开漏输出",
    "exti_rising": "上升沿中断", "exti_falling": "下降沿中断", "exti_anyedge": "双边沿中断",
    "pull_up": "上拉", "pull_down": "下拉", "EVEN": "偶校验", "ODD": "奇校验", "NONE": "无",
    "DISABLE": "禁用", "GPTIMER_COUNT_UP": "向上计数", "GPTIMER_COUNT_DOWN": "向下计数",
    "SPI_DMA_CH_AUTO": "自动分配", "SPI_DMA_DISABLED": "禁用 DMA",
    "FULL_SPEED": "全速 (FS)", "HIGH_SPEED": "高速 (HS)", "DEVICE": "设备", "HOST": "主机",
    "RGB": "并行 RGB", "I8080": "并行 8080", "DVP": "并行摄像头 (DVP)",
    "MIPI_DSI": "MIPI DSI 显示", "MIPI_CSI": "MIPI CSI 摄像头",
}
MODE_TEXT = {
    "adc": {"oneshot": "单次采样 (Oneshot)", "continuous_dma": "连续 DMA 采样 (Continuous DMA)"},
    "dac": {"oneshot": "单次输出", "continuous_dma": "连续 DMA 输出"},
}
DMA_MODE_FIELDS = {
    "adc": {"sample_freq_hz", "dma_max_store_buf_size", "dma_conv_frame_size"},
    "dac": {"freq_hz", "dma_desc_num", "dma_buf_size"},
}
FD_DATA_FIELDS = {"data_bitrate", "data_sp_permill"}
LIMITS = {
    "timer_num": (0, 3), "glitch_ignore_cnt": (0, 15), "duty_resolution_bits": (1, 14),
    "freertos_hz": (1, 1000), "baud_rate": (1, 5_000_000), "clock_speed_hz": (1, 80_000_000),
    "clk_speed_hz": (1, 400_000), "flash_size_mb": (1, 128),
    "frequency_hz": (1, 40_000_000), "resolution_hz": (1, 80_000_000), "alarm_count": (1, 2147483647),
    "low_limit": (-32768, -1), "high_limit": (1, 32767), "ap_channel": (1, 14),
    "ap_max_conn": (1, 10), "mem_block_symbols": (1, 65535), "trans_queue_depth": (1, 65535),
    "sample_rate_hz": (1, 384000), "bitrate": (1, 1_000_000),
    "sp_permill": (0, 999), "data_sp_permill": (0, 999), "initial_value": (0, 255),
    "tx_queue_depth": (1, 65535), "phy_addr": (-1, 31),
    "dma_desc_num": (2, 65535), "dma_frame_num": (1, 65535), "dma_buffer_size": (1, 2_147_483_647),
    "max_freq_khz": (1, 40_000), "dma_buf_size": (32, 4092), "freq_hz": (648, 2_000_000),
    "dma_conv_frame_size": (4, 2_147_483_644), "dma_max_store_buf_size": (4, 2_147_483_647),
}
CAP_LIMITS = {
    ("twai", "bitrate"): "twai_max_bitrate_hz", ("twai", "data_bitrate"): "twai_max_data_bitrate_hz",
    ("i2c", "clk_speed_hz"): "i2c_max_speed_hz", ("spi", "clock_speed_hz"): "spi_max_clock_hz",
    ("ledc", "duty_resolution_bits"): "ledc_max_duty_resolution_bits",
}
GROUPS = (
    ("通信接口", ("uart", "i2c", "i3c", "spi", "i2s", "twai", "emac")),
    ("定时器与电机", ("ledc", "mcpwm", "gptimer", "rmt", "pcnt")),
    ("模拟外设", ("adc", "dac")), ("存储与并行总线", ("sdmmc", "parlio")),
    ("多媒体与高速接口", ("usb_otg", "display_cam")),
)
FAMILY_HINTS = {
    "i3c": "生成代码提供 I3C 配置骨架，需补充板级初始化。",
    "usb_otg": "生成代码提供 USB 配置骨架，需补充 USB 协议栈和板级初始化。",
    "display_cam": "下列参数写入接口配置骨架；显示屏、摄像头与缓冲区仍需板级初始化。",
    "sdmmc": "SDMMC 主机使用内部 DMA；工程中的 DMA 开关与缓冲区大小是应用层配置意图，不会关闭主机内部 DMA。",
    "emac": "生成 MAC 初始化骨架；实际链路速率还取决于外接 PHY 与板级配置。",
}
ROLE = Qt.ItemDataRole.UserRole


def _password_toggle(edit):
    """Use a real trailing action with a visible glyph even without a desktop icon theme."""
    edit.setEchoMode(QLineEdit.EchoMode.Password)
    eye = QPainterPath()
    eye.moveTo(2, 12)
    eye.cubicTo(8, 3, 16, 3, 22, 12)
    eye.cubicTo(16, 21, 8, 21, 2, 12)
    eye.addEllipse(9, 9, 6, 6)
    icons = []
    for revealed in (False, True):
        path = QPainterPath(eye)
        if revealed:
            path.moveTo(3, 3)
            path.lineTo(21, 21)
        pixmap = QPixmap(48, 48)
        pixmap.fill(Qt.GlobalColor.transparent)
        with QPainter(pixmap) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.scale(2, 2)
            # The thin contrasting edge keeps the eye legible in either app theme.
            for color, width in (("#f6f8fa", 2.8), ("#424e60", 1.6)):
                painter.setPen(QPen(QColor(color), width))
                painter.drawPath(path)
        pixmap.setDevicePixelRatio(2)
        icons.append(QIcon(pixmap))
    action = edit.addAction(icons[0], QLineEdit.ActionPosition.TrailingPosition)
    action.setCheckable(True)

    def update(revealed):
        edit.setEchoMode(QLineEdit.EchoMode.Normal if revealed else QLineEdit.EchoMode.Password)
        action.setText("隐藏" if revealed else "显示")
        action.setToolTip(action.text() + "密码")
        action.setIcon(icons[int(revealed)])

    action.toggled.connect(update)
    update(False)


class PeripheralPanel(QWidget):
    project_modified = Signal()
    gpio_focus_requested = Signal(int)

    def __init__(self, hw_db: HardwareDBProtocol, router: RouterProtocol, parent: QWidget | None = None):
        super().__init__(parent)
        self._hw_db, self._router = hw_db, router
        self._project = None
        self._chip = None
        self._caps = None
        self._inventory = {}
        self._form_key = None
        self._preserve_editor = False
        self._form_revision = 0
        self._diagnostics = []
        self._updating = False
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["外设 / 引脚", "状态"])
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.setIndentation(14)
        self.tree.setMinimumWidth(255)
        self.tree.currentItemChanged.connect(self._show)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.tree)
        split.addWidget(self.scroll)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 1)
        split.setSizes([390, 330])
        layout = QVBoxLayout(self)
        layout.addWidget(split)

    def set_project(self, project: ProjectConfig, diagnostics: list[Diagnostic]) -> None:
        self._project, self._diagnostics = project, list(diagnostics)
        self._chip = self._hw_db.get_chip(project.hardware.chip_id)
        self._caps = getattr(self._chip, "periph_caps", None)
        # Pre-Phase-3 catalogues validate against ChipSpec too: a Pydantic
        # default in that case is not an assertion about the selected silicon.
        if "periph_caps" not in getattr(self._chip, "model_fields_set", {"periph_caps"}):
            self._caps = None
        if self._caps is not None and hasattr(project_model, "peripheral_inventory"):
            self._inventory = project_model.peripheral_inventory(self._caps)
            # The main window already synchronizes on new/open. A stand-alone
            # panel may also be given an older project directly.
            if any(set(keys).difference(getattr(project.peripherals, family))
                   for family, keys in self._inventory.items()):
                project_model.sync_peripherals_for_chip(project, self._chip)
        else:
            # Legacy provider: offer only existing project instances backed by
            # routable signals (GPTIMER is internal). Never infer new features.
            self._inventory = {
                family: tuple(key for key in getattr(project.peripherals, family, {})
                              if family == "gptimer" or self._signals_for(key))
                for _, families in GROUPS for family in families
            }
        self._populate()

    def _populate(self):
        self._form_revision += 1
        current = self.tree.currentItem()
        previous = current.data(0, ROLE) if current else None
        collapsed = {item.text(0) for item in self._items() if item.childCount() and not item.isExpanded()}
        scroll = self.tree.verticalScrollBar().value()
        self._updating = True
        try:
            with QSignalBlocker(self.tree):
                self.tree.clear()
                core = QTreeWidgetItem(self.tree, ["系统核心"])
                system = self._leaf(core, "时钟与存储", ("system", ""), True)
                gpio_group = QTreeWidgetItem(core, ["GPIO"])
                for gpio, assignment in sorted(self._project.pins.items()):
                    label = f"GPIO{gpio}" + (f" · {assignment.user_label}" if assignment.user_label else "")
                    self._leaf(gpio_group, label, ("gpio", gpio), True)
                for name, families in GROUPS:
                    category = QTreeWidgetItem(self.tree, [name])
                    for family in families:
                        for key in self._inventory[family]:
                            config = getattr(self._project.peripherals, family)[key]
                            self._leaf(category, self._node_label(family, key), (family, key), config.enabled)
                    category.setHidden(category.childCount() == 0)
                if getattr(self._chip, "has_wifi", True):
                    wireless = QTreeWidgetItem(self.tree, ["无线网络"])
                    self._leaf(wireless, "Wi-Fi (STA/AP)", ("wifi", "Wi-Fi"),
                               self._project.system.wifi_enabled)
                self.tree.expandAll()
                target = next((item for item in self._items() if item.data(0, ROLE) == previous
                               and previous is not None), system)
                self.tree.setCurrentItem(target)
                for item in self._items():
                    if item.childCount() and item.text(0) in collapsed:
                        item.setExpanded(False)
                self.tree.verticalScrollBar().setValue(scroll)
                key = (id(self._project), self._project.hardware.chip_id, *target.data(0, ROLE))
                # A text commit (Tab/click/focus-out) doesn't change the fields.
                # Replacing them inside the focus event would discard its target.
                if not self._preserve_editor or key != self._form_key:
                    self._show(target)
        finally:
            self._updating = False

    def _items(self):
        def visit(item):
            yield item
            for i in range(item.childCount()):
                yield from visit(item.child(i))
        for i in range(self.tree.topLevelItemCount()):
            yield from visit(self.tree.topLevelItem(i))

    def _signals_for(self, key):
        """UART/I2S/ADC are instances; LEDC and RMT are configured per signal/channel."""
        return [sid for sid, sig in self._chip.signals.items() if sig.peripheral == key or sid == key]

    def _node_label(self, family, key):
        caps = self._caps
        if family == "twai":
            kind = ("CAN FD" if caps.twai_supports_fd else "CAN 2.0") if caps else "CAN"
            return f"{key} ({kind})"
        if family == "emac" and caps:
            rates = "/".join(str(n) for n in (10, 100, 1000) if n <= caps.emac_max_speed_mbps)
            return f"{key} ({rates}M 以太网)"
        if family == "sdmmc":
            return f"{key} (SD/eMMC 主机)"
        if family == "parlio":
            feature = " · BitScrambler" if caps and caps.parlio_bitscrambler else ""
            return f"{key} (并行 IO{feature})"
        if family == "usb_otg" and caps:
            return f"{key} ({'高速 HS' if self._usb_high_speed(key) else '全速 FS'})"
        return key

    def _usb_high_speed(self, instance):
        helper = getattr(project_model, "usb_otg_high_speed_for_instance", None)
        return bool(self._caps and helper and helper(self._caps, instance))

    @staticmethod
    def _note(form, text, name):
        label = QLabel(text)
        label.setObjectName(name)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setWordWrap(True)
        form.addRow(label)
        return label

    def _summary(self):
        arch = getattr(self._chip, "arch", "")
        arch = {"riscv32": "RISC-V", "xtensa": "Xtensa"}.get(arch, arch or "未声明")
        clock = getattr(self._chip, "max_cpu_freq_mhz", None)
        lines = [f"架构：{arch}" + (f" · 主频上限：{clock} MHz" if clock else "")]
        caps = self._caps
        if not caps:
            return "\n".join(lines + ["当前资料未声明 DMA 引擎与通道数。"])
        engine = {"dedicated": "外设专用 DMA", "gdma": "GDMA", "gdma_axi": "AXI GDMA"}.get(
            caps.dma_arch, caps.dma_arch)
        lines.append(f"DMA 引擎：{engine} · GDMA 通道：发送 {caps.gdma_tx_channels} / 接收 {caps.gdma_rx_channels}")
        counts = [f"{family.upper()} ×{len(self._inventory[family])}" for _, families in GROUPS
                  for family in families if self._inventory[family]]
        lines.append("外设数量：" + "、".join(counts))
        return "\n".join(lines)

    def _leaf(self, parent, label, key, enabled):
        item = QTreeWidgetItem(parent, [label])
        item.setData(0, ROLE, key)
        item.setToolTip(0, label)
        family, value = key
        issues = [diag.severity for diag in self._diagnostics if (
            diag.gpio == value if family == "gpio" else
            diag.peripheral == value if family != "system" else
            diag.gpio is None and diag.peripheral is None)]
        if DiagnosticSeverity.ERROR in issues:
            state, color = "错误", "#dd5252"
        elif DiagnosticSeverity.WARNING in issues:
            state, color = "警告", "#bc861d"
        else:
            state, color = ("启用", "#309663") if enabled else ("未启用", "#888888")
        item.setText(1, "● " + state)
        item.setForeground(1, QColor(color))
        return item

    def select_gpio(self, gpio: int) -> None:
        for item in self._items():
            if item.data(0, ROLE) == ("gpio", gpio):
                with QSignalBlocker(self.tree):
                    self.tree.setCurrentItem(item)
                    self.tree.scrollToItem(item)
                    self._show(item)
                return

    def _show(self, item, *_):
        host = QWidget()
        form = QFormLayout(host)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        if self._project is None or item is None or item.data(0, ROLE) is None:
            form.addRow(QLabel("请选择外设或已分配引脚"))
            self._display(host)
            return
        family, key = item.data(0, ROLE)
        if family == "system":
            config = self._project.system
        elif family == "gpio":
            config = self._project.pins[key]
        elif family == "wifi":
            config = self._project.wifi
        else:
            config = getattr(self._project.peripherals, family)[key]
        title = QLabel(item.text(0))
        title.setTextFormat(Qt.TextFormat.PlainText)
        form.addRow(title)
        if family == "system":
            self._add_project_name_field(form)
            self._note(form, self._summary(), "hardwareSummary")
        self._hardware_hint(form, family, key, config)
        if family == "wifi":
            self._add_field(form, "system", self._project.system, "wifi_enabled")
        for name in type(config).model_fields:
            if self._field_visible(family, key, config, name):
                self._add_field(form, family, config, name, key)
                if family == "system" and name == "console_channel":
                    self._console_banner(form)
        no_adc_driver = family == "adc" and not self._sampling_modes(family, key)
        if family not in {"system", "gpio", "wifi"} and not no_adc_driver:
            self._add_routes(form, key)
        self._display(host, (id(self._project), self._project.hardware.chip_id, family, key))
        if family == "gpio" and not self._updating and not self.tree.signalsBlocked():
            self.gpio_focus_requested.emit(key)

    def _display(self, host, form_key=None):
        # A field can emit project_modified synchronously. Let its Qt event finish
        # before deleting its containing form.
        position = self.scroll.verticalScrollBar().value() if form_key == self._form_key else 0
        self._form_key = form_key
        old = self.scroll.takeWidget()
        if old is not None:
            old.hide()
            old.deleteLater()
        self.scroll.setWidget(host)
        self.scroll.verticalScrollBar().setValue(position)

    def _supports(self, feature):
        return bool(getattr(self._caps, feature, False))

    def _sampling_modes(self, family, key):
        oneshot = True
        dma = self._supports(f"{family}_supports_dma")
        if family == "adc" and self._caps:
            # Some ADC2 units physically exist but the stock v6.1 driver
            # disables one or both modes. Use the same policy as core DRC.
            if hasattr(project_model, "adc_oneshot_for_instance"):
                oneshot = project_model.adc_oneshot_for_instance(self._chip, key)
            if hasattr(project_model, "adc_dma_for_instance"):
                dma = project_model.adc_dma_for_instance(self._chip, key)
        return tuple(mode for mode, supported in (("oneshot", oneshot), ("continuous_dma", dma)) if supported)

    def _hardware_hint(self, form, family, key, config):
        hint = FAMILY_HINTS.get(family)
        stale_flag = None
        if family == "twai" and not self._supports("twai_supports_fd"):
            limit = self._caps.twai_max_bitrate_hz / 1_000_000 if self._caps else None
            hint = (f"硬件支持：Classic CAN 2.0（最高 {limit:g} Mbps，不支持 CAN FD）"
                    if limit is not None else "当前资料未声明 CAN FD，仅提供经典 CAN 设置。")
            stale_flag = "enable_fd"
        elif family == "rmt" and not self._supports("rmt_supports_dma"):
            hint = ("硬件提示：当前芯片 RMT 不支持 DMA" if self._caps
                    else "当前资料未声明 RMT DMA 能力。")
            stale_flag = "with_dma"
        elif family == "rmt":
            hint = "GDMA 开关会写入驱动配置。ESP-IDF v6.1 的 RMT 没有可设置的突发长度字段，此值仅作记录。"
        elif family == "adc":
            modes = self._sampling_modes(family, key)
            if not modes:
                hint = f"{key} 在芯片上存在，但受芯片勘误限制，标准 v6.1 驱动不支持此单元采样。请使用 ADC1。"
            elif "continuous_dma" not in modes and self._supports("adc_supports_dma"):
                hint = f"{key} 可单次采样；标准 v6.1 驱动不支持此单元连续 DMA 采样，请使用 ADC1。"
        elif family == "usb_otg":
            summary, gpios = self._usb_pins(key)
            hint = summary + "\n" + hint
        if hint:
            self._note(form, hint, "hardwareHint")
        if family == "usb_otg" and len(gpios) == 2:
            button = QPushButton("绑定默认 USB 引脚 (" + " / ".join(f"GPIO{g}" for g in gpios) + ")")
            button.setObjectName("bindUsbDefaultPins")
            form.addRow(button)
            feedback = self._note(form, "", "usbBindStatus")
            feedback.hide()
            button.clicked.connect(lambda: self._bind_usb(gpios, feedback))
        # Opening a saved project must not silently rewrite it. Let users fix
        # a stale setting without making an unsupported feature selectable.
        if stale_flag and getattr(config, stale_flag):
            fix = QPushButton("清除工程中的不兼容设置")
            fix.clicked.connect(lambda: self._set(config, stale_flag, False))
            form.addRow(fix)

    def _usb_pins(self, instance):
        describe = getattr(project_model, "describe_usb_otg_pins", None)
        if describe is not None:
            info = describe(self._chip, instance)
            return info["summary"], info["shared_gpios"]
        # Older backends: derive from the catalogue instead of treating the
        # separate HS pads on P4/S31 as the GPIOs used by USB Serial/JTAG.
        if self._usb_high_speed(instance):
            pads = {p.name: p.pin_number for p in self._chip.physical_pins if p.gpio is None}
            if {"USB_DM", "USB_DP"} <= pads.keys():
                return (f"专用高速 USB 物理引脚：USB_DM (Pin {pads['USB_DM']}) / "
                        f"USB_DP (Pin {pads['USB_DP']})（不占用通用 GPIO）"), []
        else:
            native = {s: n for n, pin in self._chip.gpios.items() if pin.usb_jtag_pin
                      for s in pin.io_mux_signals if s in {"USB_DN", "USB_DP"}}
            if {"USB_DN", "USB_DP"} <= native.keys():
                dn, dp = native["USB_DN"], native["USB_DP"]
                return (f"默认物理引脚：GPIO{dn} (USB_D-) / GPIO{dp} (USB_D+)"
                        "（与 USB Serial/JTAG 共用 PHY）"), [dn, dp]
        return "当前硬件资料未确认此 USB 实例的默认引脚。", []

    def _bind_usb(self, gpios, feedback):
        # A locked, occupied or unexposed second pad must not leave the first
        # one reassigned. Apply the router to a scratch project, then publish
        # only the completed pair (USB_DN / USB_DP do not enable a driver).
        hw = self._project.hardware
        exposed = {p.gpio for p in self._hw_db.get_physical_pins(hw)}
        reserved = project_model.project_reserved_gpios(self._hw_db, self._project)
        trial = self._project.model_copy(deep=True)
        try:
            for gpio, signal in zip(gpios, ("USB_DN", "USB_DP"), strict=True):
                if gpio not in exposed or gpio in reserved:
                    raise ValueError(f"GPIO{gpio} 未引出或已保留，不能绑定 {signal}。")
                existing = trial.pins.get(gpio)
                if existing and existing.signal_id == signal:
                    continue
                if existing:
                    raise ValueError(f"GPIO{gpio} 已被 {existing.signal_id} 占用，请先解除占用。")
                self._router.assign_signal(trial, gpio, signal)
        except (ValueError, KeyError) as exc:
            feedback.setText(f"未更改引脚：{exc}")
            feedback.show()
            return
        if trial.pins != self._project.pins:
            self._project.pins = trial.pins
            self._notify_modified()
        else:
            feedback.setText("默认 USB 引脚已绑定。")
            feedback.show()

    def _console_banner(self, form):
        inspect = getattr(project_model, "inspect_console_conflicts", None)
        if inspect is not None:
            issues = inspect(self._project, self._chip)
        else:
            # Compatibility with the Phase 3 project model. Prefer the shared
            # DRC policy above whenever it is installed.
            issues = self._fallback_console_conflicts()
        if issues:
            label = self._note(form, "\n".join(f"⚠ {msg}" for msg in issues), "consoleConflictBanner")
            label.setStyleSheet("QLabel { color: #542c00; background: #ffdda0; "
                                "border: 1px solid #b36a14; border-radius: 3px; padding: 5px; }")

    def _fallback_console_conflicts(self):
        channel = self._project.system.console_channel
        if channel == ConsoleChannel.NONE:
            return []
        usb = channel == ConsoleChannel.USB_SERIAL_JTAG
        defaults = {n: p for n, p in self._chip.gpios.items()
                    if (p.usb_jtag_pin if usb else p.uart0_default_pin)}
        issues = []
        if usb and not defaults:
            return ["当前芯片没有内置 USB Serial/JTAG 硬件，请改用 UART0 或禁用控制台。"]
        signals = {"USB_DN", "USB_DP"} if usb else {"UART0_TX", "UART0_RX"}
        console = "USB Serial/JTAG" if usb else "UART0"
        for n, entry in sorted(self._project.pins.items()):
            sid = entry.signal_id
            if n in defaults and sid not in signals.intersection(defaults[n].io_mux_signals):
                issues.append(f"GPIO{n} 已被 {sid} 占用，与 {console} 默认控制台冲突。")
            elif not usb and n not in defaults and sid in signals:
                issues.append(f"{sid} 已重映射到 GPIO{n}，与 UART0 默认控制台引脚不一致。")
        if usb:
            for key, cfg in self._project.peripherals.usb_otg.items():
                if cfg.enabled and key in self._inventory["usb_otg"] and self._usb_pins(key)[1]:
                    issues.append(f"{key} 与 USB Serial/JTAG 共用 PHY，不能同时使用。")
        return issues

    def _field_visible(self, family, key, config, name):
        if name in {"gpio", "signal_id"}:
            return False
        if family == "wifi":
            if name in {"ssid", "password", "max_retry"}:
                return config.mode in {"STA", "APSTA"}
            if name in {"ap_ssid", "ap_password", "ap_channel", "ap_max_conn"}:
                return config.mode in {"AP", "APSTA"}
        if family == "twai" and (name == "enable_fd" or name in FD_DATA_FIELDS):
            return self._supports("twai_supports_fd")
        if family == "rmt" and name in {"with_dma", "dma_burst_size"}:
            return self._supports("rmt_supports_dma")
        if family in DMA_MODE_FIELDS:
            modes = self._sampling_modes(family, key)
            if not modes:
                return name in {"enabled", "mode"}
            continuous = config.mode == "continuous_dma" and "continuous_dma" in modes
            if name in DMA_MODE_FIELDS[family]:
                return continuous
            if family == "dac" and name == "initial_value":
                return not continuous
        return True

    def _add_routes(self, form, key):
        signals = self._signals_for(key)
        if not signals:
            return
        note = QLabel()
        note.setWordWrap(True)
        note.setTextFormat(Qt.TextFormat.PlainText)
        note.hide()
        form.addRow(note)
        hw = self._project.hardware
        reserved = project_model.project_reserved_gpios(self._hw_db, self._project)
        exposed = {pin.gpio for pin in self._hw_db.get_physical_pins(hw) if pin.gpio is not None}
        # Query the router once per available pin, not once per (pin, signal).
        available = {}
        for gpio in sorted(exposed - reserved.keys()):
            groups = self._router.get_available_signals_for_gpio(self._project, gpio)
            available[gpio] = {s.signal_id for group in groups.values() for s in group}
        for sid in signals:
            bound = self._router.get_signal_gpio(self._project, sid)
            combo = QComboBox()
            combo.setObjectName(f"route_{sid}")
            combo.addItem("未分配", None)
            allowed = {gpio for gpio, choices in available.items() if sid in choices}
            if bound is not None:
                allowed.add(bound)  # Keep a diagnosed existing binding visible and removable.
            for gpio in sorted(allowed):
                kind = self._router.classify_routing(self._chip, gpio, sid)
                combo.addItem(f"GPIO{gpio}" + ("  ★ IO_MUX" if kind == RoutingType.IO_MUX else ""), gpio)
            combo.setCurrentIndex(max(0, combo.findData(bound)))
            combo.currentIndexChanged.connect(partial(self._route, combo, sid, bound, note))
            form.addRow(sid, combo)

    def _add_project_name_field(self, form):
        meta = self._project.meta
        control = QLineEdit(str(meta.project_name))
        control.setObjectName("project_name")
        control.setAccessibleName(LABELS["project_name"])
        control.setPlaceholderText("英文字母/数字/_/-，须以字母或 _ 开头")
        banner = QLabel()
        banner.setObjectName("projectNameValidationBanner")
        banner.setTextFormat(Qt.TextFormat.PlainText)
        banner.setWordWrap(True)
        banner.setStyleSheet("color: #e05252; font-size: 11px; font-weight: 600;")
        banner.hide()

        def validate_live(text: str) -> bool:
            ok, reason = project_model.validate_cmake_project_name(text)
            if ok:
                banner.hide()
                banner.setText("")
            else:
                banner.setText(f"✗ {reason}")
                banner.show()
            return ok

        def commit_name():
            text = control.text()
            if validate_live(text):
                self._set(meta, "project_name", text)

        control.textChanged.connect(validate_live)
        control.editingFinished.connect(commit_name)
        form.addRow(LABELS["project_name"], control)
        form.addRow(banner)

    def _add_field(self, form, family, config, name, instance=None):
        key = (family, name)
        label = FAMILY_LABELS[key] if key in FAMILY_LABELS else LABELS.get(name, name)
        control = self._control(family, config, name, instance)
        control.setObjectName(name)
        control.setAccessibleName(label)
        if name == "wifi_enabled" and not getattr(self._chip, "has_wifi", True):
            control.setDisabled(True)
            control.setToolTip("当前芯片无内置 Wi-Fi")
        if name in {"psram_mode", "psram_size_mb"} and not getattr(self._chip, "has_psram_support", True):
            control.setDisabled(True)
            control.setToolTip("当前芯片不支持 PSRAM")
        elif name == "psram_size_mb" and config.psram_mode == PsramMode.NONE:
            control.setDisabled(True)
            control.setToolTip("启用 PSRAM 后可选择容量。")
        if family == "twai" and name in FD_DATA_FIELDS and not config.enable_fd:
            control.setDisabled(True)
            control.setToolTip("启用 CAN FD 后可配置高速数据段。")
        if family == "rmt" and name == "dma_burst_size" and not config.with_dma:
            control.setDisabled(True)
            control.setToolTip("启用 GDMA 后可记录突发长度。")
        if family == "adc" and not self._sampling_modes(family, instance):
            control.setEnabled(name == "enabled" and config.enabled)  # allow disabling an imported setting
        form.addRow(label, control)
        if isinstance(control, (QSpinBox, QDoubleSpinBox)):
            saved = getattr(config, name)
            if not control.minimum() <= saved <= control.maximum():
                # A capped spin box alone would appear to show a valid value
                # even though the project still contains the out-of-range one.
                corrected = control.value()
                fix = QPushButton(f"将工程值 {saved} 改为 {corrected}")
                fix.setObjectName(f"fix_{name}")
                fix.clicked.connect(lambda: self._set(config, name, corrected))
                form.addRow(fix)

    def _control(self, family, config, name, instance=None):
        val = getattr(config, name)
        callback = partial(self._set, config, name)
        choices = FAMILY_CHOICES.get((family, name), CHOICES.get(name))
        constrained = True
        selected = val
        native = NATIVE_PSRAM.get(self._chip.idf_target) if name == "psram_mode" else None
        if name == "cpu_freq_mhz":
            choices = tuple(self._chip.supported_cpu_freqs_mhz)
        elif name == "console_channel":
            if not any(pin.usb_jtag_pin for pin in self._chip.gpios.values()):
                choices = (ConsoleChannel.UART0, ConsoleChannel.NONE)
        elif name == "flash_size_mb":
            choices = (2, 4, 8, 16, 32, 64, 128)
            constrained = False  # Keep nonstandard values from older projects.
        elif name == "psram_size_mb":
            if config.psram_mode == PsramMode.NONE or not self._chip.has_psram_support:
                choices = (0,)
                selected = 0  # A disabled editor never mutates the saved value.
            else:
                choices = (-1, 2, 4, 8, 16, 32)
                constrained = False
        elif native:
            choices = (PsramMode.NONE, native[0])
            selected = PsramMode.NONE if val == PsramMode.NONE else native[0]
        elif family in MODE_TEXT and name == "mode":
            choices = self._sampling_modes(family, instance)
        elif family == "emac" and name == "speed_mbps":
            choices = tuple(n for n in (100, 1000) if n <= getattr(self._caps, "emac_max_speed_mbps", 100))
        elif family == "usb_otg" and name == "speed":
            choices = ("FULL_SPEED", "HIGH_SPEED") if self._usb_high_speed(instance) else ("FULL_SPEED",)
        elif family == "display_cam" and name == "interface":
            choices = {"MIPI_DSI0": ("MIPI_DSI",), "MIPI_CSI0": ("MIPI_CSI",)}.get(
                instance, ("RGB", "I8080", "DVP"))
        elif family == "parlio" and name == "data_width":
            choices = tuple(n for n in (1, 2, 4, 8, 16)
                            if n <= getattr(self._caps, "parlio_max_data_width", 16))
        elif name == "dma_burst_size" and family in {"spi", "parlio", "display_cam"}:
            choices = (0, 4, 8, 16, 32, 64, 128)
        elif family == "emac" and name == "dma_burst_len":
            choices = (1, 2, 4, 8, 16, 32)
        else:
            constrained = False
        if choices is not None:
            control = QComboBox()
            if selected not in choices and not constrained:
                choices = (*choices, selected)
            for choice in choices:
                raw = str(getattr(choice, "value", choice))
                label = OPTION_TEXT.get(raw, raw)
                if name in {"flash_size_mb", "psram_size_mb"}:
                    label = f"{choice} MB"
                    if name == "psram_size_mb":
                        label = {-1: "自动检测 (Auto)", 0: "无 (0 MB)"}.get(choice, label)
                if name == "mode" and family in MODE_TEXT:
                    label = MODE_TEXT[family].get(raw, label)
                if native and choice == native[0]:
                    label = native[1]
                if name == "dma_burst_size" and choice == 0:
                    label = "驱动默认 (0)"
                control.addItem(label, choice)
            if selected not in choices:
                control.setPlaceholderText(f"工程值不适用：{selected}" if choices else "标准驱动无可用模式")
            control.setCurrentIndex(choices.index(selected) if selected in choices else -1)
            if native:
                control.setToolTip(f"启用时生成 CONFIG_SPIRAM_MODE_{native[2]}=y")
            control.currentIndexChanged.connect(lambda i: callback(choices[i]) if i >= 0 else None)
        elif isinstance(val, bool):
            control = QCheckBox()
            control.setChecked(val)
            control.toggled.connect(callback)
        elif isinstance(val, (int, float)):
            control = QSpinBox() if isinstance(val, int) else QDoubleSpinBox()
            minimum, maximum = self._limits(family, config, name, val)
            control.setRange(minimum, maximum)
            control.setKeyboardTracking(False)
            control.setValue(max(minimum, min(maximum, val)))
            if val < minimum or val > maximum:
                control.setToolTip(f"原工程值 {val} 超出范围 {minimum}–{maximum}，请重新设置。")
            if name in {"sp_permill", "data_sp_permill"}:
                control.setSpecialValueText("自动")
            if name in {"dma_conv_frame_size", "dma_buf_size"}:
                control.setSingleStep(4 if name == "dma_conv_frame_size" else 2)
            control.valueChanged.connect(callback)
        else:
            control = QLineEdit(str(val))
            if name in {"password", "ap_password"}:
                _password_toggle(control)
            control.editingFinished.connect(lambda: callback(control.text()))
        return control

    def _limits(self, family, config, name, val):
        limit_attr = CAP_LIMITS.get((family, name))
        if limit_attr and self._caps and hasattr(self._caps, limit_attr):
            maximum = getattr(self._caps, limit_attr)
            minimum = min(maximum, max(1, config.bitrate)) if name == "data_bitrate" else 1
            return minimum, maximum
        if family == "twai" and name == "tx_queue_depth" and config.enable_listen_only:
            return 0, 65535
        if (family, name) == ("i3c", "clk_speed_hz"):
            return 1, 2_147_483_647  # I2C's limit does not apply to I3C.
        return LIMITS.get(name, (0, 100 if isinstance(val, float) else 2_147_483_647))

    def _set(self, config, name, value):
        if self._updating or getattr(config, name) == value:
            return
        if config is self._project.wifi and name == "mode" and value in {"AP", "APSTA"}:
            # A current GUI author selected the shown, independent AP pair.
            # Don't let compatibility handling for old STA-named AP credentials
            # mistake untouched AP defaults for an old AP-only project.
            config.model_fields_set.update(("ap_ssid", "ap_password"))
        if name == "psram_mode":
            if value == PsramMode.NONE:
                config.psram_size_mb = 0
            elif config.psram_size_mb == 0:
                config.psram_size_mb = -1
        setattr(config, name, value)
        self._notify_modified(preserve_editor=(
            (config is self._project.wifi and name in {"ssid", "password", "ap_ssid", "ap_password"})
            or (config is self._project.meta and name == "project_name")
        ))

    def _notify_modified(self, preserve_editor=False):
        revision = self._form_revision
        previous = self._preserve_editor
        self._preserve_editor = preserve_editor
        try:
            self.project_modified.emit()
            if revision == self._form_revision:
                # A MainWindow refreshes synchronously via the signal. Standalone
                # consumers still get up-to-date badges and dependent rows.
                self._populate()
        finally:
            self._preserve_editor = previous

    def _route(self, combo, sid, previous, note, index):
        if self._updating or index < 0:
            return
        gpio = combo.itemData(index)
        if gpio == previous:
            return
        try:
            if gpio is None:
                if previous is not None:
                    self._router.clear_pin(self._project, previous)
            else:
                self._router.assign_signal(self._project, gpio, sid)
        except (ValueError, KeyError) as exc:
            note.setText(str(exc))
            note.show()
            with QSignalBlocker(combo):
                combo.setCurrentIndex(max(0, combo.findData(previous)))
            return
        self.project_modified.emit()
