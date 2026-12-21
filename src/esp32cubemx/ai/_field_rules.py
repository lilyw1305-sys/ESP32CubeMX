"""Validation boundary for untrusted AI input. Core models also load older projects
and intentionally accept a broader set of values; don't narrow that file format.
"""
from __future__ import annotations

import math
from enum import Enum

from pydantic import BaseModel, ValidationError

from esp32cubemx.core.contracts import ChipSpec
from esp32cubemx.core.project_model import (
    adc_dma_for_instance, adc_oneshot_for_instance, usb_otg_high_speed_for_instance,
)
from .context import SYSTEM_FIELDS


class ToolError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


I32 = 2**31 - 1
U32 = 2**32 - 1

# Bounds reflect the generator and desktop editors, further restricted by chip below.
_LIMITS = {
    "freertos_hz": (1, 1000), "baud_rate": (1, 5_000_000),
    "rx_buffer_size": (129, I32), "tx_buffer_size": (0, I32),
    "glitch_ignore_cnt": (0, 15), "clk_speed_hz": (1, U32), "clock_speed_hz": (1, U32),
    "max_transfer_sz": (0, I32), "dma_burst_size": (0, U32), "timer_num": (0, 3),
    "frequency_hz": (1, 40_000_000), "duty_resolution_bits": (1, 20), "duty_percent": (0, 100),
    "resolution_hz": (1, U32), "alarm_count": (0, 2**54 - 1),
    "sample_freq_hz": (611, 2_000_000), "dma_max_store_buf_size": (4, U32),
    "dma_conv_frame_size": (4, I32), "mem_block_symbols": (48, 65535),
    "trans_queue_depth": (1, 65535), "sample_rate_hz": (1, 384_000),
    "dma_desc_num": (2, 65535), "dma_frame_num": (1, 65535),
    "bitrate": (1, 1_000_000), "data_bitrate": (1, U32),
    "sp_permill": (0, 999), "data_sp_permill": (0, 999), "tx_queue_depth": (0, 65535),
    "low_limit": (-32768, -1), "high_limit": (1, 32767), "glitch_filter_ns": (0, U32),
    "period_ticks": (1, 65535), "duty_ticks": (0, 65535), "max_freq_khz": (1, 40_000),
    "dma_buffer_size": (1, I32), "clk_hz": (1, U32), "max_transfer_size": (1, I32),
    "initial_value": (0, 255), "freq_hz": (648, 2_000_000), "dma_buf_size": (32, 4092),
    "phy_addr": (-1, 31), "pclk_hz": (1, U32),
}
_CHOICES = {
    "psram_mode": ("none", "quad", "octal"), "psram_size_mb": (-1, 0, 2, 4, 8, 16, 32),
    "flash_size_mb": (1, 2, 4, 8, 16, 32, 64, 128),
    "console_channel": ("none", "uart0", "usb_serial_jtag"),
    "log_default_level": ("NONE", "ERROR", "WARN", "INFO", "DEBUG", "VERBOSE"),
    "data_bits": (5, 6, 7, 8), "parity": ("NONE", "DISABLE", "EVEN", "ODD"), "stop_bits": (1, 2),
    "flow_ctrl": ("DISABLE", "RTS", "CTS", "CTS_RTS"), "dma_channel": ("SPI_DMA_CH_AUTO", "SPI_DMA_DISABLED"),
    "atten": ("ADC_ATTEN_DB_0", "ADC_ATTEN_DB_2_5", "ADC_ATTEN_DB_6", "ADC_ATTEN_DB_12"),
    "bitwidth": ("ADC_BITWIDTH_DEFAULT", "ADC_BITWIDTH_12"),
    "data_bit_width": (8, 16, 24, 32), "slot_mode": ("STEREO", "MONO"), "bus_width": (1, 4),
    "data_width": (1, 2, 4, 8, 16), "phy_type": ("LAN8720", "IP101", "RTL8201", "DP83848", "KSZ80XX"),
    "speed_mbps": (100, 1000), "dma_burst_len": (1, 2, 4, 8, 16, 32), "role": ("DEVICE", "HOST"),
    "speed": ("FULL_SPEED", "HIGH_SPEED"), "interface": ("RGB", "I8080", "DVP", "MIPI_DSI", "MIPI_CSI"),
}
_GROUP_CHOICES = {
    ("gptimer", "direction"): ("GPTIMER_COUNT_UP", "GPTIMER_COUNT_DOWN"),
    ("rmt", "direction"): ("tx", "rx"), ("parlio", "direction"): ("tx", "rx"),
    ("i2s", "mode"): ("std_master", "std_slave"),
    ("adc", "mode"): ("oneshot", "continuous_dma"), ("dac", "mode"): ("oneshot", "continuous_dma"),
}


def _rule(chip: ChipSpec, group: str, instance: str, field: str):
    caps, target = chip.periph_caps, chip.idf_target
    choices = _GROUP_CHOICES.get((group, field), _CHOICES.get(field))
    bounds = _LIMITS.get(field)
    if field == "cpu_freq_mhz":
        choices = tuple(chip.supported_cpu_freqs_mhz)
    elif field == "psram_mode":
        native = {"esp32": "quad", "esp32c5": "quad", "esp32c61": "quad",
                  "esp32p4": "octal", "esp32s31": "octal"}.get(target)
        if not chip.has_psram_support:
            choices = ("none",)
        elif native:
            choices = ("none", native)
    elif field == "console_channel" and not any(c.usb_jtag_pin for c in chip.gpios.values()):
        choices = ("none", "uart0")
    elif field == "clk_cfg":
        source = "LEDC_USE_APB_CLK" if target in ("esp32", "esp32c3", "esp32s3") else "LEDC_USE_PLL_DIV_CLK"
        choices = ("LEDC_AUTO_CLK", "LEDC_USE_RC_FAST_CLK", source) + (
            ("LEDC_USE_XTAL_CLK",) if target != "esp32" else ())
    elif group == "i2c" and field == "clk_speed_hz":
        bounds = (1, caps.i2c_max_speed_hz)
    elif group == "spi" and field == "clock_speed_hz":
        bounds = (1, caps.spi_max_clock_hz)
    elif field == "duty_resolution_bits":
        bounds = (1, caps.ledc_max_duty_resolution_bits)
    elif field == "bitrate":
        bounds = (1, caps.twai_max_bitrate_hz)
    elif field == "data_bitrate":
        bounds = (1, caps.twai_max_data_bitrate_hz)
    elif field == "enable_fd" and not caps.twai_supports_fd:
        choices = (False,)
    elif field == "with_dma" and not caps.rmt_supports_dma:
        choices = (False,)
    elif field == "wifi_enabled" and not chip.has_wifi:
        choices = (False,)
    elif group == "adc" and field == "mode":
        choices = tuple(mode for mode, ok in (("oneshot", adc_oneshot_for_instance(chip, instance)),
                            ("continuous_dma", adc_dma_for_instance(chip, instance))) if ok)
    elif group == "dac" and field == "mode" and not caps.dac_supports_dma:
        choices = ("oneshot",)
    elif field == "bitwidth" and target == "esp32s31":
        choices = ("ADC_BITWIDTH_DEFAULT", "ADC_BITWIDTH_17")
    elif field == "sample_freq_hz":
        bounds = (20_000, 2_000_000) if target == "esp32" else (611, 83333)
    elif group == "rmt" and field == "mem_block_symbols" and target == "esp32":
        bounds = (64, 65535)
    elif group in ("spi", "parlio", "display_cam") and field == "dma_burst_size":
        choices = (0, 4, 8, 16, 32, 64, 128)
    elif field == "data_width":
        choices = tuple(n for n in choices if n <= caps.parlio_max_data_width)
    elif field == "speed_mbps":
        choices = tuple(n for n in choices if n <= caps.emac_max_speed_mbps)
    elif field == "speed" and not usb_otg_high_speed_for_instance(caps, instance):
        choices = ("FULL_SPEED",)
    elif field == "interface":
        choices = {"MIPI_DSI0": ("MIPI_DSI",), "MIPI_CSI0": ("MIPI_CSI",)}.get(
            instance, ("RGB", "I8080", "DVP"))
    return bounds, choices


def _cross_checks(group: str, obj, touched: set[str], chip: ChipSpec):
    """Only check the related field set so a pre-existing issue does not block other fixes."""
    def require(fields, test, message):
        if touched.intersection(fields.split()) and not test:
            raise ToolError("out_of_range", message)

    if group == "system":
        require("psram_mode psram_size_mb", (obj.psram_mode == "none") == (obj.psram_size_mb == 0),
                "PSRAM 关闭时容量须为 0；启用时选正数或 -1（自动检测）。")
        require("psram_size_mb", chip.has_psram_support or obj.psram_size_mb == 0, "该芯片不支持 PSRAM。")
    elif group == "uart":
        require("tx_buffer_size", obj.tx_buffer_size == 0 or obj.tx_buffer_size > 128, "TX 缓冲须为 0 或大于 128。")
    elif group == "twai":
        require("tx_queue_depth enable_listen_only", obj.tx_queue_depth > 0 or obj.enable_listen_only,
                "发送队列为 0 时须启用只听模式。")
        require("bitrate data_bitrate enable_fd", not obj.enable_fd or
                obj.bitrate <= obj.data_bitrate <= chip.periph_caps.twai_max_data_bitrate_hz,
                "CAN FD 数据速率须在仲裁速率与该芯片数据速率上限之间。")
    elif group == "mcpwm":
        require("period_ticks duty_ticks", obj.duty_ticks <= obj.period_ticks, "duty_ticks 不能超过 period_ticks。")
    elif group == "gptimer":
        require("alarm_count auto_reload", not obj.auto_reload or obj.alarm_count > 0, "自动重载时报警值不能为 0。")
        require("alarm_count direction", obj.direction != "GPTIMER_COUNT_DOWN" or obj.alarm_count < 2**54-1,
                "向下计数时须预留一个更大的重载值。")
    elif group == "adc":
        require("dma_conv_frame_size", obj.dma_conv_frame_size % 4 == 0, "ADC DMA 帧须按 4 字节对齐。")
        require("dma_max_store_buf_size dma_conv_frame_size", obj.dma_conv_frame_size <= obj.dma_max_store_buf_size,
                "ADC DMA 帧不能超过缓存。")
    elif group == "dac":
        require("dma_buf_size", obj.dma_buf_size % 2 == 0, "DAC DMA 缓冲须为偶数。")
    elif group == "rmt":
        require("mem_block_symbols", obj.mem_block_symbols % 2 == 0, "RMT 符号数须为偶数。")
        require("mem_block_symbols with_dma direction", not (obj.with_dma and obj.direction == "tx"
                and obj.mem_block_symbols > 2046), "RMT 发送 DMA 符号数最多 2046。")
    elif group == "i2s":
        require("data_bit_width dma_frame_num", obj.data_bit_width != 24 or obj.dma_frame_num % 3 == 0,
                "24 位 I²S 的 DMA 帧数须为 3 的倍数。")


def field_schema(chip: ChipSpec, group: str, instance: str, current: BaseModel) -> dict:
    """Discover the same simple types/limits enforced by validate_fields; no model guesswork."""
    result = {}
    types = {bool: "boolean", int: "integer", float: "number", str: "string"}
    for name, field in type(current).model_fields.items():
        if group == "system" and name not in SYSTEM_FIELDS:
            continue
        bounds, choices = _rule(chip, group, instance, name)
        entry = {"type": types.get(field.annotation, "string")}
        if bounds is not None:
            if bounds[1] < bounds[0]:
                entry["readOnly"] = True
            else:
                entry.update(minimum=bounds[0], maximum=bounds[1])
        if choices is not None:
            if choices:
                entry["enum"] = list(choices)
            else:
                entry["readOnly"] = True
        result[name] = entry
    return result


def validate_fields(chip: ChipSpec, group: str, instance: str, current: BaseModel, fields: dict) -> BaseModel:
    cls = type(current)
    allowed = set(SYSTEM_FIELDS if group == "system" else cls.model_fields)
    if not fields or not all(isinstance(k, str) and k in allowed for k in fields):
        raise ToolError("invalid_fields", "字段为空或含不可修改的字段；允许：" + ", ".join(sorted(allowed)))
    for key, value in fields.items():
        primitive = cls.model_fields[key].annotation
        if isinstance(primitive, type) and issubclass(primitive, Enum):
            primitive = str
        if primitive is float:
            valid_type = type(value) in (int, float) and -I32 <= value <= I32 and math.isfinite(value)
        else:
            valid_type = type(value) is primitive
        if not valid_type:
            raise ToolError("invalid_type", f"{key} 的 JSON 类型不正确。")
        bounds, choices = _rule(chip, group, instance, key)
        if choices == () or (bounds is not None and bounds[1] < bounds[0]):
            raise ToolError("unsupported_field", f"当前实例不支持修改 {key}。")
        if choices is not None and value not in choices:
            raise ToolError("invalid_choice", f"{key} 可选值：" + ", ".join(map(str, choices)))
        if bounds is not None and not bounds[0] <= value <= bounds[1]:
            raise ToolError("out_of_range", f"{key} 的范围为 {bounds[0]}..{bounds[1]}。")
        if choices is None and bounds is None and primitive is not bool:
            raise ToolError("unsupported_field", f"{key} 尚无安全编辑规则。")
    try:
        candidate = cls.model_validate({**current.model_dump(), **fields})
    except ValidationError:
        # ValidationError contains its rejected input; never echo arbitrary content.
        raise ToolError("invalid_fields", "字段没有通过工程模型校验。") from None
    # A full merged model_validate would otherwise mark every old default as edited.
    candidate.model_fields_set.intersection_update(current.model_fields_set | fields.keys())
    _cross_checks(group, candidate, set(fields), chip)
    return candidate
