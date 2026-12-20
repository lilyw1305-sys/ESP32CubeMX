"""Frozen cross-module contracts for ESP32CubeMX (Phase 0).

IMPORTANT FOR W1-W6 WORKERS:
This file is READ-ONLY for all parallel execution workers (W1-W6).
Do NOT modify field names, enum values, or protocol signatures defined here.
"""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, Field


# =============================================================================
# Enums
# =============================================================================


class TargetType(str, Enum):
    CHIP = "chip"
    MODULE = "module"


class PinSide(str, Enum):
    LEFT = "left"
    BOTTOM = "bottom"
    RIGHT = "right"
    TOP = "top"
    CENTER = "center"


class PinType(str, Enum):
    GPIO = "gpio"
    POWER = "power"
    GND = "gnd"
    EN = "en"
    RF = "rf"
    NC = "nc"
    EPAD = "epad"


class RoutingType(str, Enum):
    UNASSIGNED = "unassigned"
    GPIO_DIRECT = "gpio_direct"
    IO_MUX = "io_mux"
    GPIO_MATRIX = "gpio_matrix"
    ANALOG_FIXED = "analog_fixed"
    RESERVED = "reserved"


class SignalDirection(str, Enum):
    INPUT = "input"
    OUTPUT = "output"
    BIDIR = "bidir"
    ANALOG = "analog"


class GpioMode(str, Enum):
    INPUT = "input"
    OUTPUT = "output"
    OUTPUT_OD = "output_od"
    INPUT_OUTPUT = "input_output"
    INPUT_OUTPUT_OD = "input_output_od"
    EXTI_RISING = "exti_rising"
    EXTI_FALLING = "exti_falling"
    EXTI_ANYEDGE = "exti_anyedge"


class PullMode(str, Enum):
    NONE = "none"
    PULL_UP = "pull_up"
    PULL_DOWN = "pull_down"


class DriveStrength(str, Enum):
    CAP_0 = "GPIO_DRIVE_CAP_0"
    CAP_1 = "GPIO_DRIVE_CAP_1"
    CAP_2 = "GPIO_DRIVE_CAP_2"
    CAP_3 = "GPIO_DRIVE_CAP_3"


class PsramMode(str, Enum):
    NONE = "none"
    QUAD = "quad"
    OCTAL = "octal"


class ConsoleChannel(str, Enum):
    UART0 = "uart0"
    USB_SERIAL_JTAG = "usb_serial_jtag"
    NONE = "none"


class DiagnosticSeverity(str, Enum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class ThemeMode(str, Enum):
    DARK = "dark"
    LIGHT = "light"


# =============================================================================
# DRC Diagnostic Model
# =============================================================================


class Diagnostic(BaseModel):
    severity: DiagnosticSeverity
    code: str
    message: str
    suggestion: str = ""
    gpio: int | None = None
    peripheral: str | None = None


# =============================================================================
# Hardware Database Models (Produced by W1, Consumed by W2-W6)
# =============================================================================


class StrappingInfo(BaseModel):
    default_pull: str
    function: str
    warning: str


class GpioCapabilities(BaseModel):
    gpio: int
    name: str
    input_only: bool = False
    rtc_gpio: int | None = None
    adc_unit: int | None = None
    adc_channel: int | None = None
    touch_channel: int | None = None
    strapping: StrappingInfo | None = None
    io_mux_signals: list[str] = Field(default_factory=list)
    reserved_flash: bool = False
    octal_mem_pin: bool = False
    usb_jtag_pin: bool = False
    uart0_default_pin: bool = False
    jtag_pad_pin: bool = False
    notes: str = ""


class PhysicalPin(BaseModel):
    pin_number: int
    name: str
    pin_type: PinType
    side: PinSide
    order_on_side: int
    gpio: int | None = None
    description: str = ""


class PeripheralSignalDef(BaseModel):
    signal_id: str
    peripheral: str
    category: str
    role: str
    direction: SignalDirection
    matrix_routable: bool = True
    idf_component: str


class PeripheralCapabilities(BaseModel):
    """Per-chip hardware peripheral inventory, DMA capabilities, and limits."""

    dma_arch: str = "gdma"  # "dedicated" (ESP32), "gdma", "gdma_axi" (P4)
    gdma_tx_channels: int = 5
    gdma_rx_channels: int = 5
    uart_instances: list[str] = Field(default_factory=lambda: ["UART0", "UART1", "UART2"])
    i2c_instances: list[str] = Field(default_factory=lambda: ["I2C0", "I2C1"])
    i2c_max_speed_hz: int = 400_000
    i3c_instances: list[str] = Field(default_factory=list)
    spi_instances: list[str] = Field(default_factory=lambda: ["SPI2", "SPI3"])
    spi_max_clock_hz: int = 80_000_000
    i2s_instances: list[str] = Field(default_factory=lambda: ["I2S0", "I2S1"])
    twai_instances: list[str] = Field(default_factory=lambda: ["TWAI0"])
    twai_supports_fd: bool = False
    twai_max_bitrate_hz: int = 1_000_000
    twai_max_data_bitrate_hz: int = 5_000_000
    ledc_channels: int = 8
    # Legacy profiles keep the original 14-bit UI/generator limit. New
    # hardware profiles can opt into wider enums defined by the target SDK.
    ledc_max_duty_resolution_bits: int = Field(default=14, ge=1, le=20)
    mcpwm_instances: list[str] = Field(default_factory=list)
    rmt_channels: int = 4
    rmt_supports_dma: bool = False
    gptimer_instances: list[str] = Field(default_factory=lambda: ["GPTIMER0", "GPTIMER1"])
    pcnt_units: list[str] = Field(default_factory=lambda: ["PCNT0"])
    adc_units: list[str] = Field(default_factory=lambda: ["ADC1", "ADC2"])
    adc_supports_dma: bool = True
    dac_channels: list[str] = Field(default_factory=list)
    dac_supports_dma: bool = False
    parlio_instances: list[str] = Field(default_factory=list)
    parlio_max_data_width: int = 16  # Equal TX/RX bus widths on the supported PARLIO targets.
    parlio_bitscrambler: bool = False
    sdmmc_instances: list[str] = Field(default_factory=list)
    emac_instances: list[str] = Field(default_factory=list)
    emac_max_speed_mbps: int = 100
    usb_otg_instances: list[str] = Field(default_factory=list)
    usb_otg_high_speed: bool = False
    lcd_cam_supported: bool = False
    mipi_dsi_supported: bool = False
    mipi_csi_supported: bool = False


class ChipSpec(BaseModel):
    chip_id: str
    display_name: str
    package_name: str
    idf_target: str
    arch: str = "xtensa"
    has_wifi: bool = True
    has_ble: bool = True
    has_ieee802154: bool = False
    has_psram_support: bool = True
    preliminary: bool = False
    max_cpu_freq_mhz: int = 240
    supported_cpu_freqs_mhz: list[int] = Field(default_factory=lambda: [80, 160, 240])
    periph_caps: PeripheralCapabilities = Field(default_factory=PeripheralCapabilities)
    physical_pins: list[PhysicalPin]
    gpios: dict[int, GpioCapabilities]
    signals: dict[str, PeripheralSignalDef]


class ModuleVariantSpec(BaseModel):
    variant_id: str
    display_name: str
    flash_size_mb: int
    flash_mode: str = "qio"
    psram_size_mb: int = 0
    psram_mode: PsramMode = PsramMode.NONE
    vdd_spi_voltage: str = "3.3V"
    reserved_gpios: list[int] = Field(default_factory=list)
    notes: str = ""


class ModuleSpec(BaseModel):
    module_id: str
    display_name: str
    chip_id: str
    package_name: str
    has_pcb_antenna: bool = True
    physical_pins: list[PhysicalPin]
    unexposed_gpios: list[int] = Field(default_factory=list)
    variants: dict[str, ModuleVariantSpec]
    default_variant: str = "N16R8"


class ResolvedPinView(BaseModel):
    pin_number: int
    pad_name: str
    pin_type: PinType
    side: PinSide
    order_on_side: int
    gpio: int | None = None
    capabilities: GpioCapabilities | None = None
    is_reserved: bool = False
    reserved_reason: str = ""
    assigned_signal: str | None = None
    user_label: str = ""
    routing: RoutingType = RoutingType.UNASSIGNED
    locked: bool = False
    severity: DiagnosticSeverity | None = None
    diagnostics: list[Diagnostic] = Field(default_factory=list)


# =============================================================================
# Project Configuration Models (.esp32mx JSON Schema)
# =============================================================================


class ProjectMeta(BaseModel):
    schema_version: str = "1.0"
    project_name: str = "esp32s3_app"
    idf_version: str = "6.1"
    author: str = ""


class HardwareSelection(BaseModel):
    target_type: TargetType = TargetType.MODULE
    chip_id: str = "esp32s3"
    module_id: str | None = "esp32s3_wroom1"
    variant_id: str | None = "N16R8"


class SystemConfig(BaseModel):
    cpu_freq_mhz: int = 240
    flash_size_mb: int = 16
    psram_mode: PsramMode = PsramMode.OCTAL
    psram_size_mb: int = 8  # -1 = auto-detect (CONFIG_SPIRAM_TYPE_AUTO=y), 0 = none
    wifi_enabled: bool = False
    console_channel: ConsoleChannel = ConsoleChannel.UART0
    freertos_hz: int = 1000
    log_default_level: str = "INFO"


class PinAssignment(BaseModel):
    gpio: int
    signal_id: str
    user_label: str = ""
    gpio_mode: GpioMode = GpioMode.OUTPUT
    pull: PullMode = PullMode.NONE
    drive_strength: DriveStrength = DriveStrength.CAP_2
    init_level: int = 0
    locked: bool = False


class UartConfig(BaseModel):
    enabled: bool = False
    baud_rate: int = 115200
    data_bits: int = 8
    parity: str = "NONE"
    stop_bits: int = 1
    flow_ctrl: str = "DISABLE"
    rx_buffer_size: int = 1024
    tx_buffer_size: int = 0


class I2cConfig(BaseModel):
    enabled: bool = False
    clk_speed_hz: int = 400000
    enable_internal_pullup: bool = True
    glitch_ignore_cnt: int = 7


class SpiConfig(BaseModel):
    enabled: bool = False
    clock_speed_hz: int = 10_000_000
    max_transfer_sz: int = 4096
    dma_channel: str = "SPI_DMA_CH_AUTO"
    dma_burst_size: int = 0


class LedcChannelConfig(BaseModel):
    enabled: bool = False
    timer_num: int = 0
    frequency_hz: int = 5000
    duty_resolution_bits: int = 13
    duty_percent: float = 0.0
    clk_cfg: str = "LEDC_AUTO_CLK"


class GpTimerConfig(BaseModel):
    enabled: bool = False
    resolution_hz: int = 1_000_000
    direction: str = "GPTIMER_COUNT_UP"
    alarm_count: int = 1_000_000
    auto_reload: bool = True


class AdcUnitConfig(BaseModel):
    enabled: bool = False
    mode: str = "oneshot"  # "oneshot" | "continuous_dma"
    atten: str = "ADC_ATTEN_DB_12"
    bitwidth: str = "ADC_BITWIDTH_DEFAULT"
    sample_freq_hz: int = 20_000
    dma_max_store_buf_size: int = 1024
    dma_conv_frame_size: int = 256


class RmtChannelConfig(BaseModel):
    enabled: bool = False
    direction: str = "tx"
    resolution_hz: int = 10_000_000
    mem_block_symbols: int = 64
    trans_queue_depth: int = 4
    with_dma: bool = False
    dma_burst_size: int = 0


class I2sConfig(BaseModel):
    enabled: bool = False
    mode: str = "std_master"
    sample_rate_hz: int = 44100
    data_bit_width: int = 16
    slot_mode: str = "STEREO"
    dma_desc_num: int = 6
    dma_frame_num: int = 240
    auto_clear: bool = True


class TwaiConfig(BaseModel):
    enabled: bool = False
    bitrate: int = 500_000
    enable_fd: bool = False
    data_bitrate: int = 2_000_000
    sp_permill: int = 0
    data_sp_permill: int = 0
    tx_queue_depth: int = 5
    enable_self_test: bool = False
    enable_listen_only: bool = False
    no_receive_rtr: bool = False


class PcntUnitConfig(BaseModel):
    enabled: bool = False
    low_limit: int = -1000
    high_limit: int = 1000
    glitch_filter_ns: int = 1000


class McpwmConfig(BaseModel):
    enabled: bool = False
    resolution_hz: int = 1_000_000
    period_ticks: int = 20_000
    duty_ticks: int = 1_500


class SdmmcConfig(BaseModel):
    enabled: bool = False
    bus_width: int = 4  # 1 or 4
    max_freq_khz: int = 40_000
    dma_enabled: bool = True
    dma_buffer_size: int = 4096


class ParlioConfig(BaseModel):
    enabled: bool = False
    direction: str = "tx"  # "tx" | "rx"
    data_width: int = 8  # 1, 2, 4, 8, 16
    clk_hz: int = 10_000_000
    trans_queue_depth: int = 4
    max_transfer_size: int = 4096
    dma_burst_size: int = 32


class DacChannelConfig(BaseModel):
    enabled: bool = False
    mode: str = "oneshot"  # "oneshot" | "continuous_dma"
    initial_value: int = 0
    freq_hz: int = 10_000
    dma_desc_num: int = 4
    dma_buf_size: int = 1024


class EmacConfig(BaseModel):
    enabled: bool = False
    phy_type: str = "LAN8720"  # "LAN8720" | "IP101" | "RTL8201" | "DP83848" | "KSZ80XX"
    phy_addr: int = 1
    speed_mbps: int = 100  # 100 or 1000 (S31)
    dma_burst_len: int = 32


class UsbOtgConfig(BaseModel):
    enabled: bool = False
    role: str = "DEVICE"  # "DEVICE" | "HOST"
    speed: str = "FULL_SPEED"  # "FULL_SPEED" | "HIGH_SPEED"


class I3cConfig(BaseModel):
    enabled: bool = False
    clk_speed_hz: int = 1_000_000
    enable_internal_pullup: bool = True


class DisplayCamConfig(BaseModel):
    enabled: bool = False
    interface: str = "RGB"  # "RGB" | "I8080" | "DVP" | "MIPI_DSI" | "MIPI_CSI"
    pclk_hz: int = 16_000_000
    dma_double_buffer: bool = True
    dma_burst_size: int = 64


class ComponentDependency(BaseModel):
    name: str
    version: str = "*"
    git: str | None = None
    path: str | None = None
    rules: list[str] = Field(default_factory=list)
    require: bool = True
    pre_release: bool = False


class RegistryComponentInfo(BaseModel):
    name: str
    namespace: str
    slug: str
    latest_version: str
    description: str = ""
    category: str = "通用"
    targets: list[str] = Field(default_factory=list)
    url: str = ""
    source: str = "curated"  # "curated" | "online"
    recommended_for: list[str] = Field(default_factory=list)


class ComponentsConfig(BaseModel):
    idf_version_constraint: str = ">=6.1.0"
    dependencies: list[ComponentDependency] = Field(default_factory=list)


class WifiConfig(BaseModel):
    mode: str = "STA"
    ssid: str = "MyWiFi"
    password: str = ""
    ap_ssid: str = "ESP32_AP"
    ap_password: str = ""
    max_retry: int = 5
    ap_channel: int = 1
    ap_max_conn: int = 4
    init_nvs: bool = True


class PartitionEntry(BaseModel):
    name: str
    type: str = "data"
    subtype: str = "nvs"
    offset: int | None = None
    size: int = 0x6000
    encrypted: bool = False


class PartitionLayoutItem(BaseModel):
    name: str
    type: str
    subtype: str
    offset: int
    size: int
    end: int
    encrypted: bool = False
    has_error: bool = False


def _default_partition_entries() -> list[PartitionEntry]:
    return [
        PartitionEntry(name="nvs", type="data", subtype="nvs", offset=0x9000, size=0x6000),
        PartitionEntry(name="phy_init", type="data", subtype="phy", offset=0xF000, size=0x1000),
        PartitionEntry(name="factory", type="app", subtype="factory", offset=0x10000, size=0x100000),
    ]


class PartitionTableConfig(BaseModel):
    use_custom_table: bool = False
    preset: str = "default_single_app"
    offset_base: int = 0x8000
    entries: list[PartitionEntry] = Field(default_factory=_default_partition_entries)


def _default_uart_map() -> dict[str, UartConfig]:
    return {
        "UART0": UartConfig(),
        "UART1": UartConfig(),
        "UART2": UartConfig(),
    }


def _default_i2c_map() -> dict[str, I2cConfig]:
    return {
        "I2C0": I2cConfig(),
        "I2C1": I2cConfig(),
    }


def _default_spi_map() -> dict[str, SpiConfig]:
    return {
        "SPI2": SpiConfig(),
        "SPI3": SpiConfig(),
    }


def _default_ledc_map() -> dict[str, LedcChannelConfig]:
    return {f"LEDC_CH{i}": LedcChannelConfig() for i in range(8)}


def _default_gptimer_map() -> dict[str, GpTimerConfig]:
    return {
        "GPTIMER0": GpTimerConfig(),
        "GPTIMER1": GpTimerConfig(),
    }


def _default_adc_map() -> dict[str, AdcUnitConfig]:
    return {
        "ADC1": AdcUnitConfig(),
        "ADC2": AdcUnitConfig(),
    }


def _default_rmt_map() -> dict[str, RmtChannelConfig]:
    return {f"RMT_CH{i}": RmtChannelConfig() for i in range(4)}


def _default_i2s_map() -> dict[str, I2sConfig]:
    return {
        "I2S0": I2sConfig(),
        "I2S1": I2sConfig(),
    }


def _default_twai_map() -> dict[str, TwaiConfig]:
    return {
        "TWAI0": TwaiConfig(),
    }


def _default_pcnt_map() -> dict[str, PcntUnitConfig]:
    return {
        "PCNT0": PcntUnitConfig(),
    }


class PeripheralsConfig(BaseModel):
    uart: dict[str, UartConfig] = Field(default_factory=_default_uart_map)
    i2c: dict[str, I2cConfig] = Field(default_factory=_default_i2c_map)
    i3c: dict[str, I3cConfig] = Field(default_factory=dict)
    spi: dict[str, SpiConfig] = Field(default_factory=_default_spi_map)
    ledc: dict[str, LedcChannelConfig] = Field(default_factory=_default_ledc_map)
    mcpwm: dict[str, McpwmConfig] = Field(default_factory=dict)
    gptimer: dict[str, GpTimerConfig] = Field(default_factory=_default_gptimer_map)
    adc: dict[str, AdcUnitConfig] = Field(default_factory=_default_adc_map)
    dac: dict[str, DacChannelConfig] = Field(default_factory=dict)
    rmt: dict[str, RmtChannelConfig] = Field(default_factory=_default_rmt_map)
    i2s: dict[str, I2sConfig] = Field(default_factory=_default_i2s_map)
    twai: dict[str, TwaiConfig] = Field(default_factory=_default_twai_map)
    pcnt: dict[str, PcntUnitConfig] = Field(default_factory=_default_pcnt_map)
    parlio: dict[str, ParlioConfig] = Field(default_factory=dict)
    sdmmc: dict[str, SdmmcConfig] = Field(default_factory=dict)
    emac: dict[str, EmacConfig] = Field(default_factory=dict)
    usb_otg: dict[str, UsbOtgConfig] = Field(default_factory=dict)
    display_cam: dict[str, DisplayCamConfig] = Field(default_factory=dict)


class ProjectConfig(BaseModel):
    meta: ProjectMeta = Field(default_factory=ProjectMeta)
    hardware: HardwareSelection = Field(default_factory=HardwareSelection)
    system: SystemConfig = Field(default_factory=SystemConfig)
    pins: dict[int, PinAssignment] = Field(default_factory=dict)
    peripherals: PeripheralsConfig = Field(default_factory=PeripheralsConfig)
    wifi: WifiConfig = Field(default_factory=WifiConfig)
    partitions: PartitionTableConfig = Field(default_factory=PartitionTableConfig)
    components: ComponentsConfig = Field(default_factory=ComponentsConfig)


# =============================================================================
# Code Generation Models (Produced by W3, Consumed by W5 & W6)
# =============================================================================


class GeneratedFile(BaseModel):
    rel_path: str
    content: str
    preserved_user_blocks: list[str] = Field(default_factory=list)


class CodeGenResult(BaseModel):
    files: list[GeneratedFile] = Field(default_factory=list)
    required_idf_components: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


# =============================================================================
# Cross-Module Service Protocols
# =============================================================================


@runtime_checkable
class HardwareDBProtocol(Protocol):
    def list_chips(self) -> list[str]: ...
    def list_modules(self) -> list[str]: ...
    def get_chip(self, chip_id: str) -> ChipSpec: ...
    def get_module(self, module_id: str) -> ModuleSpec: ...
    def get_reserved_gpios(self, hw: HardwareSelection) -> dict[int, str]: ...
    def get_physical_pins(self, hw: HardwareSelection) -> list[PhysicalPin]: ...
    def is_gpio_exposed(self, hw: HardwareSelection, gpio: int) -> bool: ...


@runtime_checkable
class RouterProtocol(Protocol):
    def classify_routing(self, chip: ChipSpec, gpio: int, signal_id: str) -> RoutingType: ...
    def assign_signal(
        self,
        project: ProjectConfig,
        gpio: int,
        signal_id: str,
        user_label: str | None = None,
    ) -> RoutingType: ...
    def clear_pin(self, project: ProjectConfig, gpio: int) -> None: ...
    def set_user_label(self, project: ProjectConfig, gpio: int, label: str) -> None: ...
    def set_pin_locked(self, project: ProjectConfig, gpio: int, locked: bool) -> None: ...
    def get_signal_gpio(self, project: ProjectConfig, signal_id: str) -> int | None: ...
    def get_available_signals_for_gpio(
        self, project: ProjectConfig, gpio: int
    ) -> dict[str, list[PeripheralSignalDef]]: ...
    def build_resolved_pin_views(
        self, project: ProjectConfig, diagnostics: list[Diagnostic] | None = None
    ) -> list[ResolvedPinView]: ...


@runtime_checkable
class DRCProtocol(Protocol):
    def run_checks(self, project: ProjectConfig) -> list[Diagnostic]: ...


@runtime_checkable
class CodeGenProtocol(Protocol):
    def preview(self, project: ProjectConfig) -> CodeGenResult: ...
    def generate_to_dir(self, project: ProjectConfig, output_dir: Path) -> CodeGenResult: ...


@runtime_checkable
class PartitionManagerProtocol(Protocol):
    def list_presets(self) -> list[str]: ...
    def build_preset(self, preset_id: str, flash_size_mb: int) -> PartitionTableConfig: ...
    def resolve_layout(
        self, config: PartitionTableConfig, flash_size_mb: int
    ) -> tuple[list[PartitionLayoutItem], list[Diagnostic]]: ...
    def render_csv(self, config: PartitionTableConfig) -> str: ...
    def parse_csv(self, csv_text: str) -> list[PartitionEntry]: ...


@runtime_checkable
class ComponentRegistryProtocol(Protocol):
    def list_curated(self) -> list[RegistryComponentInfo]: ...
    def list_categories(self) -> list[str]: ...
    def search(
        self,
        query: str = "",
        target: str | None = None,
        category: str | None = None,
        online: bool = False,
    ) -> list[RegistryComponentInfo]: ...
    def recommend_for_project(
        self, project: ProjectConfig, chip: ChipSpec
    ) -> list[RegistryComponentInfo]: ...
    def render_manifest(self, config: ComponentsConfig) -> str: ...
    def parse_manifest(self, yaml_text: str) -> ComponentsConfig: ...
