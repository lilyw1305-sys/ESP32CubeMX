"""Creation, hardware defaults and JSON persistence for projects."""
from pathlib import Path
import re
from typing import NamedTuple

from .contracts import (
    AdcUnitConfig, ChipSpec, ConsoleChannel, DacChannelConfig, Diagnostic, DiagnosticSeverity,
    DisplayCamConfig, EmacConfig, GpTimerConfig,
    HardwareDBProtocol, HardwareSelection, I2cConfig, I2sConfig, I3cConfig, LedcChannelConfig,
    McpwmConfig, ParlioConfig, PcntUnitConfig, PeripheralCapabilities, ProjectConfig, ProjectMeta,
    PsramMode, RmtChannelConfig, SdmmcConfig, SpiConfig, TargetType, TwaiConfig, UartConfig,
    UsbOtgConfig, WifiConfig,
)


# A family is a PeripheralsConfig map, not a number inferred from its signals:
# GPTIMER, USB and display instances need not have any assignable GPIO signal.
_FAMILIES = {
    "uart": (UartConfig, "uart_instances"), "i2c": (I2cConfig, "i2c_instances"),
    "i3c": (I3cConfig, "i3c_instances"), "spi": (SpiConfig, "spi_instances"),
    "i2s": (I2sConfig, "i2s_instances"), "twai": (TwaiConfig, "twai_instances"),
    "mcpwm": (McpwmConfig, "mcpwm_instances"), "gptimer": (GpTimerConfig, "gptimer_instances"),
    "pcnt": (PcntUnitConfig, "pcnt_units"), "adc": (AdcUnitConfig, "adc_units"),
    "dac": (DacChannelConfig, "dac_channels"), "parlio": (ParlioConfig, "parlio_instances"),
    "sdmmc": (SdmmcConfig, "sdmmc_instances"), "emac": (EmacConfig, "emac_instances"),
    "usb_otg": (UsbOtgConfig, "usb_otg_instances"),
    "ledc": (LedcChannelConfig, None), "rmt": (RmtChannelConfig, None),
    "display_cam": (DisplayCamConfig, None),
}


def peripheral_inventory(caps: PeripheralCapabilities) -> dict[str, tuple[str, ...]]:
    """Supported project dictionary keys, in catalogue order; no project state is consulted."""
    result = {group: tuple(getattr(caps, attr)) for group, (_, attr) in _FAMILIES.items() if attr}
    result["ledc"] = tuple(f"LEDC_CH{i}" for i in range(caps.ledc_channels))
    result["rmt"] = tuple(f"RMT_CH{i}" for i in range(caps.rmt_channels))
    result["display_cam"] = tuple(name for name, available in (
        ("LCD_CAM0", caps.lcd_cam_supported), ("MIPI_DSI0", caps.mipi_dsi_supported),
        ("MIPI_CSI0", caps.mipi_csi_supported),
    ) if available)
    return result


def usb_otg_high_speed_for_instance(caps: PeripheralCapabilities, instance: str) -> bool:
    """The chip-level HS flag applies to OTG0, not to the independent FS OTG1 on P4."""
    return caps.usb_otg_high_speed and instance == "USB_OTG0" and instance in caps.usb_otg_instances


_UART_ROLES = {"UART0_TX", "UART0_RX"}
_USB_ROLES = {"USB_DN", "USB_DP"}


def _console_pads(chip: ChipSpec, flag: str, roles: set[str]) -> dict[int, set[str]]:
    """Flagged native pads only; allow old profiles that omit the flag entirely."""
    gpios = [gpio for gpio, caps in chip.gpios.items() if getattr(caps, flag, False)]
    if not gpios and not any(flag in getattr(caps, "model_fields_set", ()) for caps in chip.gpios.values()):
        gpios = [gpio for gpio, caps in chip.gpios.items() if roles.intersection(caps.io_mux_signals)]
    return {gpio: roles.intersection(chip.gpios[gpio].io_mux_signals) or roles for gpio in sorted(gpios)}


class _UsbPinout(NamedTuple):
    summary: str
    shared: tuple[int, ...] = ()  # D- then D+, never package pin numbers
    dedicated: tuple[str, ...] = ()


def _usb_pinout(chip: ChipSpec, instance: str) -> _UsbPinout:
    caps = getattr(chip, "periph_caps", None)
    if caps is None or instance not in caps.usb_otg_instances:
        # A Serial/JTAG controller alone (e.g. C3/C6) is not an OTG controller.
        return _UsbPinout(f"当前芯片未列出 {instance}，没有可绑定的默认 USB OTG 引脚。")
    target = chip.idf_target
    if (target, instance) == ("esp32s3", "USB_OTG0"):
        return _UsbPinout("默认物理引脚：GPIO19 (USB_D-) / GPIO20 (USB_D+)（与原生 USB Serial/JTAG 共用 PHY）", (19, 20))
    if (target, instance) == ("esp32p4", "USB_OTG1"):
        return _UsbPinout("默认全速引脚：GPIO24 (USB_D-) / GPIO25 (USB_D+)（与 USB Serial/JTAG 共用 PHY）", (24, 25))

    # A package pin number is NOT an assignable GPIO. Keep the hardware DB's
    # D-/D+ order even on S31 where Pin 45 precedes Pin 44 in signal order.
    pads = {p.name: p.pin_number for p in chip.physical_pins if p.gpio is None}
    if "USB_DM" in pads and "USB_DP" in pads:
        dedicated = tuple(f"{name} (Pin {pads[name]})" for name in ("USB_DM", "USB_DP"))
        speed = "高速 " if usb_otg_high_speed_for_instance(caps, instance) else ""
        suffix = "独立 PHY，不与 GPIO33/34 USB-JTAG 冲突" if target == "esp32s31" else "不占用通用 GPIO"
        return _UsbPinout(f"专用{speed}USB 物理引脚：{' / '.join(dedicated)}（{suffix}）", dedicated=dedicated)

    # For additional profiles infer the pair only if its polarity is known.
    flags = _console_pads(chip, "usb_jtag_pin", _USB_ROLES)
    pair = [gpio for role in ("USB_DN", "USB_DP") for gpio, supported in flags.items() if supported == {role}]
    if len(pair) == 2 and flags[pair[0]] != flags[pair[1]]:
        return _UsbPinout(f"默认物理引脚：GPIO{pair[0]} (USB_D-) / GPIO{pair[1]} (USB_D+)"
                          "（与 USB Serial/JTAG 共用 PHY）", tuple(pair))
    return _UsbPinout(f"硬件资料未标明 {instance} 的完整 D-/D+ 引脚对，请核对芯片手册。")


def describe_usb_otg_pins(chip: ChipSpec, instance: str = "USB_OTG0") -> dict[str, object]:
    """Return a fresh, UI-safe description of the selected controller's internal PHY."""
    pinout = _usb_pinout(chip, instance)
    return {"summary": pinout.summary, "shared_gpios": list(pinout.shared),
            "dedicated_pads": list(pinout.dedicated), "shares_usb_jtag_phy": bool(pinout.shared)}


def console_and_otg_diagnostics(
    project: ProjectConfig, chip: ChipSpec, *, console_only: bool = False
) -> list[Diagnostic]:
    """Single source for both the live banner and full DRC (including OTG with no console)."""
    channel = project.system.console_channel
    findings: list[Diagnostic] = []
    if console_only and channel == ConsoleChannel.NONE:
        return findings

    def warn(code: str, message: str, suggestion: str, peripheral: str | None, gpio: int | None = None) -> None:
        findings.append(Diagnostic(code=code, severity=DiagnosticSeverity.WARNING, message=message,
                                   suggestion=suggestion, peripheral=peripheral, gpio=gpio))

    usb_console = channel == ConsoleChannel.USB_SERIAL_JTAG
    if usb_console or channel == ConsoleChannel.UART0:
        roles = _USB_ROLES if usb_console else _UART_ROLES
        pads = _console_pads(chip, "usb_jtag_pin" if usb_console else "uart0_default_pin", roles)
        if usb_console and not pads:
            findings.append(Diagnostic(code="CONSOLE_UNSUPPORTED", severity=DiagnosticSeverity.ERROR,
                peripheral="USB", message="当前芯片没有内置 USB Serial/JTAG 硬件，请改用 UART0 或禁用控制台。",
                suggestion="请在系统设置中将默认控制台改为 UART0 或无。"))
        for gpio, pin in sorted(project.pins.items()):
            signal = pin.signal_id
            if gpio in pads and signal not in pads[gpio]:
                name = "USB Serial/JTAG" if usb_console else "UART0"
                definition = chip.signals.get(signal)
                warn("USB_JTAG_OVERRIDE" if usb_console else "UART0_CONSOLE_CONFLICT",
                     f"GPIO{gpio} 已被 {signal} 占用，与 {name} 默认控制台冲突。",
                     "请保留默认控制台的原生引脚，或切换控制台通道。",
                     definition.peripheral if definition else None, gpio)
            elif not usb_console and gpio not in pads and signal in roles:
                defaults = " / ".join(f"GPIO{n}" for n, native in pads.items() if signal in native)
                if defaults:
                    warn("UART0_CONSOLE_CONFLICT",
                         f"{signal} 已重映射到 GPIO{gpio}，但 UART0 默认控制台（UART_DEFAULT）仍使用 {defaults}。",
                         "请将此信号恢复到默认引脚，或切换控制台通道。", "UART0", gpio)

    if not console_only or usb_console:
        for name, cfg in sorted(project.peripherals.usb_otg.items()):
            if not cfg.enabled:
                continue
            shared = _usb_pinout(chip, name).shared
            if not shared:
                continue
            reasons = []
            if usb_console:
                gpios = "/".join(map(str, shared))
                reasons.append(f"{name} 与 USB Serial/JTAG 共用 GPIO{gpios} PHY，同时启用会产生冲突")
            for gpio in shared:
                pin = project.pins.get(gpio)
                if pin and pin.signal_id not in _USB_ROLES:
                    reasons.append(f"GPIO{gpio} 已被 {pin.signal_id} 占用，与 {name} 的默认 USB 引脚冲突")
            if reasons:
                suggestion = "请保留 USB OTG 的 D-/D+ 引脚。"
                if usb_console:
                    suggestion += "如需同时使用 OTG 和控制台，请将控制台切换到 UART0。"
                warn("USB_OTG_CONSOLE_CONFLICT", "；".join(reasons) + "。", suggestion, name)
    return findings


def inspect_console_conflicts(project: ProjectConfig, chip: ChipSpec) -> list[str]:
    """Current console warnings for immediate, side-effect-free display in the UI."""
    return [item.message for item in console_and_otg_diagnostics(project, chip, console_only=True)]


def _legacy_ap_only(wifi: WifiConfig) -> bool:
    fields = wifi.model_fields_set
    return (wifi.mode == "AP" and {"ap_ssid", "ap_password"}.isdisjoint(fields)
            and bool({"ssid", "password"} & fields))


def effective_ap_credentials(wifi: WifiConfig) -> tuple[str, str]:
    """Legacy AP-only inputs may use SSID/password; APSTA must never share them."""
    if _legacy_ap_only(wifi) or (wifi.mode == "AP" and not wifi.ap_ssid):
        return wifi.ssid, wifi.ap_password or wifi.password
    return wifi.ap_ssid, wifi.ap_password


def adc_dma_for_instance(chip: ChipSpec, instance: str) -> bool:
    """Normal IDF v6.1 continuous driver: SOC_ADC_DIG_SUPPORTED_UNIT, no force-use errata bypass."""
    caps = getattr(chip, "periph_caps", None)
    target = getattr(chip, "idf_target", None)
    return bool(caps and caps.adc_supports_dma and instance in caps.adc_units
                and not (instance == "ADC2" and target in ("esp32", "esp32s3", "esp32c3")))


def adc_oneshot_for_instance(chip: ChipSpec, instance: str) -> bool:
    """IDF v6.1 adc_oneshot.c rejects C3 ADC2 unless its errata guard is explicitly disabled."""
    caps = getattr(chip, "periph_caps", None)
    return bool((caps is None or instance in caps.adc_units)
                and not (instance == "ADC2" and getattr(chip, "idf_target", None) == "esp32c3"))


def _new_config(group: str, name: str, caps: PeripheralCapabilities | None):
    model = _FAMILIES[group][0]
    defaults = {}
    if group == "display_cam" and name in ("MIPI_DSI0", "MIPI_CSI0"):
        defaults["interface"] = name[:-1]
    elif group == "usb_otg" and caps is not None and usb_otg_high_speed_for_instance(caps, name):
        defaults["speed"] = "HIGH_SPEED"
    elif group == "emac" and caps is not None and name == "EMAC0" and caps.emac_max_speed_mbps == 1000:
        defaults["speed_mbps"] = 1000
    # These are hardware defaults, not user edits. Assignments later made on an
    # instance enter model_fields_set normally (including edits while disabled).
    return model.model_construct(_fields_set=set(), **defaults)


def enable_routed_peripheral(project: ProjectConfig, chip: ChipSpec, signal_id: str) -> None:
    """Enable the instance owning a canonical, already validated pin signal."""
    prefix, _, suffix = signal_id.partition("_")
    if prefix in ("LEDC", "RMT", "DAC") and suffix.startswith("CH") and suffix[2:].isdigit():
        group, instance = prefix.lower(), signal_id
    else:
        family = prefix.rstrip("0123456789")
        if family == prefix or family.lower() not in _FAMILIES:
            return  # e.g. GPIO_INPUT, USB_DP, JTAG_MTCK or TOUCH2
        group, instance = family.lower(), prefix
    configs = getattr(project.peripherals, group)
    if instance not in configs:
        configs[instance] = _new_config(group, instance, getattr(chip, "periph_caps", None))
    configs[instance].enabled = True


def sync_peripherals_for_chip(project: ProjectConfig, chip: ChipSpec) -> None:
    """Reconcile defaults; never discard an enabled instance or edited parameters."""
    caps = getattr(chip, "periph_caps", None)
    if caps is None:
        return  # Older third-party hardware profiles have no Phase 3 inventory.
    for group, supported in peripheral_inventory(caps).items():
        configs = getattr(project.peripherals, group)
        for name in set(configs).difference(supported):
            config = configs[name]
            # Full JSON saves also materialise untouched defaults. Static family
            # defaults can safely be recreated. For USB/EMAC the same value may
            # instead be a user override of another chip's default: keep it if
            # provenance is ambiguous. The UI filters on the inventory, not here.
            static_default = group not in ("usb_otg", "emac") and config == _new_config(group, name, None)
            if not config.enabled and (not config.model_fields_set or static_default):
                del configs[name]
        for name in supported:
            if name not in configs:
                configs[name] = _new_config(group, name, caps)


CMAKE_PROJECT_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$")
_RESERVED_CMAKE_NAMES = frozenset({"all", "clean", "install", "test", "idf", "main"})


def validate_cmake_project_name(name: str) -> tuple[bool, str]:
    """Validate an ESP-IDF / CMake top-level project(...) identifier."""
    if not name or not name.strip():
        return False, "工程名不能为空。"
    if any(ch.isspace() for ch in name):
        return False, "CMake 工程名不能包含空格或空白字符。"
    if len(name) > 64:
        return False, "CMake 工程名长度不能超过 64 个字符。"
    if not (name[0].isascii() and (name[0].isalpha() or name[0] == "_")):
        return False, "CMake 工程名必须以英文字母或下划线 (_) 开头。"
    if not CMAKE_PROJECT_NAME_RE.fullmatch(name):
        return False, "CMake 工程名只能包含英文字母、数字、下划线 (_) 和连字符 (-)。"
    if name.casefold() in _RESERVED_CMAKE_NAMES:
        return False, f"「{name}」是 CMake / ESP-IDF 保留名称，请换一个工程名。"
    return True, ""


# IDF v6.1 esp_hal_gpspi/{esp32c5,esp32c61}/include/soc/spi_pins.h,
# MSPI_IOMUX_PIN_NUM_CS1. On a PSRAM-fitted package/module the hardware
# catalogue still reserves its wired pad even when software disables PSRAM.
_QUAD_PSRAM_CS = {"esp32c5": 15, "esp32c61": 14}


def quad_psram_cs_gpio(chip_id: str) -> int | None:
    return _QUAD_PSRAM_CS.get(chip_id)


def project_reserved_gpios(hw_db: HardwareDBProtocol, project: ProjectConfig) -> dict[int, str]:
    reserved = dict(hw_db.get_reserved_gpios(project.hardware))
    cs = quad_psram_cs_gpio(project.hardware.chip_id)
    # Physical package/variant reservations survive PSRAM being disabled;
    # an explicitly enabled external PSRAM also needs this chip-select.
    uses_psram = project.system.psram_mode != PsramMode.NONE and project.system.psram_size_mb != 0
    if cs is not None and (cs in reserved or uses_psram):
        reserved[cs] = "Reserved for Quad PSRAM (SPICS1)"
    return reserved


def create_default_project(hw_db: HardwareDBProtocol, target_type: TargetType = TargetType.MODULE,
                           chip_id: str = "esp32s3", module_id: str | None = "esp32s3_wroom1",
                           variant_id: str | None = "N16R8", project_name: str = "esp32s3_app",
                           *, validate_name: bool = False) -> ProjectConfig:
    if validate_name:
        ok, reason = validate_cmake_project_name(project_name)
        if not ok:
            raise ValueError(reason)
    project = ProjectConfig(
        meta=ProjectMeta(project_name=project_name),
        hardware=HardwareSelection(target_type=target_type, chip_id=chip_id,
                                   module_id=module_id if target_type == TargetType.MODULE else None,
                                   variant_id=variant_id if target_type == TargetType.MODULE else None),
    )
    if target_type == TargetType.CHIP and chip_id in _QUAD_PSRAM_CS:
        # A new bare-chip project has no selected module/Flash capacity.
        # Match IDF's safe defaults; don't inherit the legacy S3 N16R8 template.
        # This applies only to creation: reopening retains explicit settings.
        project.system.flash_size_mb = 2
        project.system.psram_mode = PsramMode.NONE
        project.system.psram_size_mb = 0
    sync_hardware_variant(project, hw_db)
    return project


def sync_hardware_variant(project: ProjectConfig, hw_db: HardwareDBProtocol) -> None:
    hw = project.hardware
    system = project.system
    chip = hw_db.get_chip(hw.chip_id)
    sync_peripherals_for_chip(project, chip)
    if hw.target_type == TargetType.MODULE and hw.module_id:
        try:
            module = hw_db.get_module(hw.module_id)
        except (KeyError, ValueError, FileNotFoundError):
            module = None
        if module is not None and module.chip_id == hw.chip_id:
            variant = module.variants.get(hw.variant_id or module.default_variant)
            if variant is not None:
                system.flash_size_mb = variant.flash_size_mb
                system.psram_mode = variant.psram_mode
                if system.psram_size_mb != -1 or variant.psram_mode == PsramMode.NONE:
                    system.psram_size_mb = variant.psram_size_mb

    # Silicon limits also apply to bare chips, and take precedence over stale
    # module settings when moving an existing project to a different target.
    if not getattr(chip, "has_wifi", True):
        system.wifi_enabled = False
    if not getattr(chip, "has_psram_support", True):
        system.psram_mode = PsramMode.NONE
        system.psram_size_mb = 0
    frequencies = getattr(chip, "supported_cpu_freqs_mhz", ())
    if frequencies and system.cpu_freq_mhz not in frequencies:
        system.cpu_freq_mhz = max(frequencies)


def save_project(project: ProjectConfig, path: Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if _legacy_ap_only(project.wifi):
        # A full dump materialises defaults; pin legacy intent before writing
        # so first save/reopen cannot silently change a protected hotspot.
        project = project.model_copy(deep=True)
        project.wifi.ap_ssid, project.wifi.ap_password = effective_ap_credentials(project.wifi)
    path.write_text(project.model_dump_json(indent=2) + "\n", encoding="utf-8")


def load_project(path: Path) -> ProjectConfig:
    project = ProjectConfig.model_validate_json(Path(path).read_text(encoding="utf-8"))
    wifi = project.wifi
    fields = wifi.model_fields_set
    old_shared_apsta = (wifi.mode == "APSTA" and {"ssid", "password"} <= fields
                        and {"ap_ssid", "ap_password"}.isdisjoint(fields))
    if _legacy_ap_only(wifi) or old_shared_apsta:
        # One-time file migration only: the pre-P4 template actually emitted
        # these two fields for the AP. Keep that AP (including WPA2), rather
        # than silently opening it. From this point AP and STA are independent.
        wifi.ap_ssid, wifi.ap_password = wifi.ssid, wifi.password
    return project
