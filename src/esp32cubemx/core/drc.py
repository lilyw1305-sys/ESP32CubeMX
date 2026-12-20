"""Deterministic, non-mutating hardware diagnostics."""
from collections import defaultdict

from .contracts import (ChipSpec, Diagnostic, DiagnosticSeverity, HardwareDBProtocol,
                        PeripheralCapabilities, ProjectConfig, PsramMode, RouterProtocol, RoutingType,
                        SignalDirection, TargetType)
from .partitions import PartitionManager
from .project_model import (adc_dma_for_instance, adc_oneshot_for_instance, console_and_otg_diagnostics,
                            effective_ap_credentials, peripheral_inventory, project_reserved_gpios,
                            quad_psram_cs_gpio, usb_otg_high_speed_for_instance)
from .router import _fixed_signal_matches

_ERROR = DiagnosticSeverity.ERROR
_WARN = DiagnosticSeverity.WARNING
# The original S3 catalogue predates the Chinese-language hardware profiles.
_S3_STRAP_TEXT = {
    "Keep high at reset for SPI boot.": "从 SPI Flash 启动时，复位期间应保持高电平。",
    "Set the intended level externally at reset if the strap is used.":
        "若使用这个配置脚选择 JTAG 信号源，请在复位时由外部电路提供确定的电平。",
    "When controlled by the strap, low selects 3.3 V and high selects 1.8 V; verify flash voltage.":
        "用此脚选择存储器电压时，低电平选择 3.3 V，高电平选择 1.8 V；请核对 Flash 的额定电压。",
    "Keep low for joint download boot.": "进入联合下载模式时，此脚应保持低电平。",
}


def _strap_suggestion(pull: str) -> str:
    pull = pull.casefold()
    if "up" in pull or pull == "pu" or "上拉" in pull:
        reset_bias = "芯片默认上拉。"
    elif "down" in pull or pull == "pd" or "下拉" in pull:
        reset_bias = "芯片默认下拉。"
    elif "float" in pull or "浮空" in pull:
        reset_bias = "该引脚默认浮空。"
    else:
        reset_bias = ""
    return f"{reset_bias}请核对芯片手册及板上的上下拉电阻，确保复位采样时的电平符合预期。"


def _peripheral_checks(project: ProjectConfig, chip: ChipSpec, caps: PeripheralCapabilities) -> list[Diagnostic]:
    diagnostics = []
    inventory = peripheral_inventory(caps)
    p = project.peripherals

    def emit(code, level, peripheral, message, suggestion):
        diagnostics.append(Diagnostic(code=code, severity=level, peripheral=peripheral,
                                      message=message, suggestion=suggestion))

    for group, supported in inventory.items():
        for name, cfg in sorted(getattr(p, group).items()):
            if cfg.enabled and name not in supported:
                choices = "、".join(supported) or "无"
                emit("PERIPH_INSTANCE_UNSUPPORTED", _ERROR, name,
                     f"{chip.display_name} 没有已启用的 {name}；此系列可用实例：{choices}。",
                     "请改选列出的实例并重新分配引脚，或禁用此配置、切回原芯片。")

    for name, cfg in sorted(p.twai.items()):
        # The instance diagnostic above already explains targets with no TWAI,
        # such as C61. Calling such a target "classic CAN only" is misleading.
        if not cfg.enabled or not caps.twai_instances:
            continue
        if cfg.enable_fd and not caps.twai_supports_fd:
            emit("TWAI_FD_NOT_SUPPORTED", _ERROR, name,
                 f"{name} 启用了 CAN FD，但 {chip.display_name} 的片上控制器只支持经典 CAN。",
                 "请关闭 CAN FD，或选择支持 CAN FD 的目标。")
        reasons = []
        if cfg.bitrate > caps.twai_max_bitrate_hz:
            reasons.append(f"仲裁段 {cfg.bitrate} bit/s 超过上限 {caps.twai_max_bitrate_hz} bit/s")
        # A zero data-phase limit denotes an absent data phase (classic CAN),
        # not a configurable 0 bit/s bus. The unsupported-mode diagnostic above
        # explains that error; the nominal bitrate is checked independently.
        if cfg.enable_fd and caps.twai_max_data_bitrate_hz > 0 and cfg.data_bitrate > caps.twai_max_data_bitrate_hz:
            reasons.append(f"数据段 {cfg.data_bitrate} bit/s 超过上限 {caps.twai_max_data_bitrate_hz} bit/s")
        if cfg.enable_fd and cfg.data_bitrate < cfg.bitrate:
            reasons.append(f"数据段 {cfg.data_bitrate} bit/s 低于仲裁段 {cfg.bitrate} bit/s")
        if reasons:
            emit("TWAI_BITRATE_EXCEEDED", _ERROR, name, f"{name}：{'；'.join(reasons)}。",
                 "请按目标上限设置仲裁段速率；使用 CAN FD 时，数据段速率也须在上限内且不低于仲裁段。")

    for name in inventory["parlio"]:
        cfg = p.parlio.get(name)
        if cfg and cfg.enabled and cfg.data_width > caps.parlio_max_data_width:
            emit("PARLIO_WIDTH_NOT_SUPPORTED", _ERROR, name,
                 f"{chip.display_name} 的 {name} 最多支持 {caps.parlio_max_data_width} 位，"
                 f"当前配置为 {cfg.data_width} 位。",
                 "请降低并行位宽并重新分配数据引脚。")

    for name, cfg in sorted(p.rmt.items()):
        if caps.rmt_channels and cfg.enabled and cfg.with_dma and not caps.rmt_supports_dma:
            emit("RMT_DMA_NOT_SUPPORTED", _ERROR, name,
                 f"{name} 请求了 DMA，但 {chip.display_name} 的 RMT 不支持 DMA。",
                 "请关闭该通道的 DMA 选项并使用 RMT 内部存储，或更换目标芯片。")

    target = getattr(chip, "idf_target", None)
    if caps.rmt_supports_dma and target in ("esp32s3", "esp32p4", "esp32s31"):
        # ESP-IDF v6.1 esp_hal_rmt/<target>/include/hal/rmt_ll.h: only the
        # last hardware TX/RX channel has DMA. RMT_CHn IDs are logical handles;
        # a single DMA user with any project index can claim that channel.
        for direction, label in (("tx", "发送"), ("rx", "接收")):
            demand = [name for name in inventory["rmt"] if (cfg := p.rmt.get(name)) is not None
                      and cfg.enabled and cfg.with_dma and cfg.direction.lower() == direction]
            if len(demand) > 1:
                emit("RMT_DMA_DIRECTION_LIMIT", _ERROR, "RMT",
                     f"{'、'.join(demand)} 都启用了{label} DMA，但 {chip.display_name} 的 RMT "
                     f"同时只有一个{label}通道可接入 DMA。",
                     "请仅保留一个同方向的 DMA 通道，其余改用 RMT 内部存储；或分时创建并释放通道。")

    for name in inventory["usb_otg"]:
        cfg = p.usb_otg.get(name)
        if cfg and cfg.enabled and cfg.speed == "HIGH_SPEED" and not usb_otg_high_speed_for_instance(caps, name):
            emit("USB_OTG_SPEED_NOT_SUPPORTED", _ERROR, name,
                 f"{chip.display_name} 的 {name} 是全速控制器，不能使用高速 USB。",
                 "请将此实例设为全速（Full Speed），或改用支持高速的控制器。")

    for name in inventory["adc"]:
        cfg = p.adc.get(name)
        if not cfg or not cfg.enabled:
            continue
        if cfg.mode == "continuous_dma" and not adc_dma_for_instance(chip, name):
            emit("ADC_MODE_NOT_SUPPORTED", _ERROR, name,
                 f"ESP-IDF v6.1 在 {chip.display_name} 上不支持用 {name} 进行可靠的连续 DMA 采样。",
                 "请改用支持连续采样的 ADC 单元并重选对应引脚，或选择该单元支持的采样模式。")
        elif cfg.mode == "oneshot" and not adc_oneshot_for_instance(chip, name):
            emit("ADC_MODE_NOT_SUPPORTED", _ERROR, name,
                 f"{chip.display_name} 的 {name} 有硬件勘误，ESP-IDF v6.1 默认禁止单次采样。",
                 "请将模拟信号改接 ADC1 的输入引脚，不要强制绕过驱动的勘误保护。")

    if caps.dma_arch.startswith("gdma"):
        # Budget heuristic, not a claimed hardware allocation: count configured
        # clients once, irrespective of buffers, descriptor count or duplex mode.
        # SDMMC/EMAC/MIPI have separate engines and do not consume this budget.
        consumers = []
        for group in ("spi", "i2s", "rmt", "adc", "parlio", "display_cam"):
            for name in inventory[group]:
                cfg = getattr(p, group).get(name)
                if cfg is None or not cfg.enabled:
                    continue
                if ((group == "spi" and cfg.dma_channel == "SPI_DMA_DISABLED")
                        or (group == "rmt" and not (caps.rmt_supports_dma and cfg.with_dma))
                        # S31's continuous ADC uses a *separate* LP DMA pool:
                        # esp_hal_dma/esp32s31/include/hal/gdma_channel.h.
                        or (group == "adc" and (target == "esp32s31" or not adc_dma_for_instance(chip, name)
                                                or cfg.mode != "continuous_dma"))
                        or (group == "display_cam" and name != "LCD_CAM0")):
                    continue
                consumers.append(name)
        budget = max(caps.gdma_tx_channels, caps.gdma_rx_channels)
        if len(consumers) > budget:
            emit("GDMA_CHANNEL_BUDGET_WARN", _WARN, "GDMA",
                 f"{len(consumers)} 个外设配置需要 GDMA（{'、'.join(consumers)}），超过单方向通道预算 {budget} "
                 f"（发送 {caps.gdma_tx_channels}、接收 {caps.gdma_rx_channels}）；并发时可能争用通道。",
                 "该预算未区分 DMA 总线和实际收发方向。请核对并发数量，错开使用并释放空闲通道，或关闭非必要的 DMA。")
    return diagnostics


def _curated_targets() -> dict[str, tuple[str, ...]]:
    # Registry integration is optional for installations with only the core.
    try:
        from .component_registry import ComponentRegistry
    except ModuleNotFoundError as exc:
        if exc.name != f"{__package__}.component_registry":
            raise
        return {}
    return {item.name: tuple(item.targets) for item in ComponentRegistry().list_curated()}


class DRCEngine:
    def __init__(self, hw_db: HardwareDBProtocol, router: RouterProtocol):
        self.hw_db = hw_db
        self.router = router
        self._component_targets: dict[str, tuple[str, ...]] | None = None

    def run_checks(self, project: ProjectConfig) -> list[Diagnostic]:
        hardware = project.hardware
        system = project.system
        chip = self.hw_db.get_chip(hardware.chip_id)
        reserved = project_reserved_gpios(self.hw_db, project)
        quad_cs = quad_psram_cs_gpio(hardware.chip_id)
        diagnostics: list[Diagnostic] = []
        assigned: dict[str, list[int]] = defaultdict(list)

        def emit(code: str, severity: DiagnosticSeverity, gpio: int, message: str, suggestion: str) -> None:
            signal = chip.signals.get(project.pins[gpio].signal_id)
            diagnostics.append(Diagnostic(code=code, severity=severity, gpio=gpio,
                                          message=f"GPIO{gpio}：{message}", suggestion=suggestion,
                                          peripheral=signal.peripheral if signal else None))

        spi2 = project.peripherals.spi.get("SPI2")
        for gpio, pin in sorted(project.pins.items()):
            signal = pin.signal_id
            caps = chip.gpios.get(gpio)
            definition = chip.signals.get(signal)
            if not signal.startswith("GPIO_"):
                assigned[signal].append(gpio)

            if gpio == quad_cs and gpio in reserved:
                emit("PIN_QUAD_PSRAM_RESERVED", _ERROR, gpio, "此引脚已用作四线 PSRAM 的片选 SPICS1。",
                     "请将外设信号移到存储总线以外的 GPIO。")
            elif caps and caps.reserved_flash:
                emit("PIN_FLASH_RESERVED", _ERROR, gpio, "此引脚已分配给 Flash 存储总线。",
                     "请将信号移到不连接 Flash 的引脚。")
            elif gpio in reserved or (caps and caps.octal_mem_pin and system.psram_mode == PsramMode.OCTAL):
                emit("PIN_OCTAL_PSRAM_RESERVED", _ERROR, gpio, "当前存储器配置已占用此引脚。",
                     "请查看所选模组的 Flash 和 PSRAM 引脚，改用存储总线以外的引脚。")
            if not self.hw_db.is_gpio_exposed(hardware, gpio):
                emit("PIN_NOT_EXPOSED", _ERROR, gpio, "所选芯片封装或模组未引出此引脚。",
                     "请在当前引脚图中选择已引出的焊盘。")
            if caps and caps.input_only and (signal == "GPIO_OUTPUT" or
                    (definition is not None and definition.direction in (SignalDirection.OUTPUT, SignalDirection.BIDIR))):
                emit("PIN_INPUT_ONLY_OUTPUT", _ERROR, gpio, f"此引脚只能输入，不能驱动 {signal}。",
                     "请改用支持输出的引脚，或为此引脚分配输入信号。")
            if (signal.startswith(("ADC", "TOUCH", "DAC_CH")) or
                    (not signal.startswith("GPIO_") and definition is not None and not definition.matrix_routable)):
                if not _fixed_signal_matches(chip, caps, signal):
                    emit("PIN_ANALOG_MISMATCH", _ERROR, gpio, f"{signal} 有固定引脚，无法路由到这里。",
                         "请从此芯片的模拟通道或原生复用引脚列表中选择匹配的引脚。")
            if caps and caps.strapping is not None:
                warning = caps.strapping.warning.strip()
                detail = _S3_STRAP_TEXT.get(warning, warning if any(0x4E00 <= ord(c) <= 0x9FFF for c in warning)
                                            else "其电平在复位时被采样，可能改变芯片的启动配置。")
                emit("PIN_STRAPPING_WARNING", _WARN, gpio, f"这是启动配置引脚。{detail}",
                     _strap_suggestion(caps.strapping.default_pull))
            if system.wifi_enabled and signal.startswith("ADC2_CH"):
                emit("ADC2_WIFI_CONFLICT", _WARN, gpio, "启用 Wi-Fi 时，ADC2 可能无法采样。",
                     "请改用此芯片的 ADC1 通道，或在不使用无线功能时关闭 Wi-Fi。")
            if (spi2 and spi2.enabled and spi2.clock_speed_hz > 40_000_000 and
                    signal in {"SPI2_CLK", "SPI2_MOSI", "SPI2_MISO", "SPI2_CS0"} and
                    self.router.classify_routing(chip, gpio, signal) == RoutingType.GPIO_MATRIX):
                emit("SPI2_MATRIX_SPEED_WARN", _WARN, gpio, "SPI2 经 GPIO 矩阵路由，时钟高于 40 MHz。",
                     "请使用原生 IO_MUX 引脚，或将 SPI2 时钟降至 40 MHz 及以下。")

        for signal, gpios in assigned.items():
            if len(gpios) > 1:
                for gpio in gpios:
                    others = "、".join(f"GPIO{item}" for item in gpios if item != gpio)
                    emit("PIN_SIGNAL_CONFLICT", _ERROR, gpio, f"{signal} 也被分配给了 {others}。",
                         "一个独占外设信号只能绑定一个引脚，请解除多余的绑定。")

        diagnostics.extend(console_and_otg_diagnostics(project, chip))
        if system.wifi_enabled and not getattr(chip, "has_wifi", True):
            diagnostics.append(Diagnostic(code="WIFI_NOT_SUPPORTED", severity=_ERROR, peripheral="Wi-Fi",
                message=f"{chip.display_name} 没有内置 Wi-Fi，无法启用片上无线功能。",
                suggestion="请关闭 Wi-Fi 或改选内置 Wi-Fi 的芯片。"))
        elif system.wifi_enabled and project.wifi.mode in ("AP", "APSTA"):
            _, password = effective_ap_credentials(project.wifi)
            if 0 < len(password) < 8:
                diagnostics.append(Diagnostic(code="WIFI_AP_PASSWORD_TOO_SHORT", severity=_ERROR,
                    peripheral="Wi-Fi", message="热点密码不足 8 个字符，无法用于 WPA2-PSK 认证。",
                    suggestion="请设置至少 8 个字符的热点密码；如明确需要开放热点，可将热点密码留空。"))
        if system.psram_mode != PsramMode.NONE and not getattr(chip, "has_psram_support", True):
            diagnostics.append(Diagnostic(code="PSRAM_NOT_SUPPORTED", severity=_ERROR, peripheral="PSRAM",
                message=f"{chip.display_name} 不支持当前启用的外部 PSRAM。",
                suggestion="请关闭 PSRAM 并将容量设为 0，或选择支持 PSRAM 的芯片。"))
        if (quad_cs is not None and hardware.target_type == TargetType.MODULE and hardware.module_id
                and system.psram_mode != PsramMode.NONE and system.psram_size_mb != 0):
            module = self.hw_db.get_module(hardware.module_id)
            variant = module.variants.get(hardware.variant_id or module.default_variant)
            if variant is not None and not variant.psram_size_mb:
                diagnostics.append(Diagnostic(code="PSRAM_VARIANT_NOT_FITTED", severity=_ERROR, peripheral="PSRAM",
                    message=f"{variant.display_name} 没有板载 PSRAM，不能在此模组配置中启用。",
                    suggestion="请关闭 PSRAM，或切换到实际带 PSRAM 的模组变体。"))
        if project.partitions.use_custom_table:
            _, partition_diagnostics = PartitionManager().resolve_layout(project.partitions, system.flash_size_mb)
            diagnostics.extend(partition_diagnostics)
        caps = getattr(chip, "periph_caps", None)
        if caps is not None:
            diagnostics.extend(_peripheral_checks(project, chip, caps))

        # Consult the immutable, offline curated index once per engine, not the
        # online search endpoint on each UI edit. Unknown components are not errors.
        target = getattr(chip, "idf_target", None)
        if target and project.components.dependencies:
            if self._component_targets is None:
                self._component_targets = _curated_targets()
            for name in sorted({d.name if '/' in d.name else f'espressif/{d.name}'
                                for d in project.components.dependencies}):
                targets = self._component_targets.get(name)
                if targets and target not in targets:
                    diagnostics.append(Diagnostic(code="COMPONENT_TARGET_INCOMPATIBLE", severity=_WARN,
                        peripheral=name, message=f"组件 {name} 的精选清单未列出当前目标 {target}；"
                        f"所列目标：{'、'.join(targets)}。",
                        suggestion="请核对所选组件版本的支持目标与依赖条件，或移除该依赖、选择兼容组件。"))
        return diagnostics
