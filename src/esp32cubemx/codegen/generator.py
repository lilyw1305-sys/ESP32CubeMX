"""Render single-target projects using the ESP-IDF v6.1 split drivers."""
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from jinja2 import Environment, FileSystemLoader, StrictUndefined, nodes
from esp32cubemx.core import project_model
from esp32cubemx.core.contracts import CodeGenResult, GeneratedFile, ProjectConfig
from .merger import UserCodeMerger

SUPPORTED_TARGETS = ("esp32", "esp32s3", "esp32c3", "esp32c5", "esp32c6", "esp32c61",
                     "esp32p4", "esp32s31")

_FILES = {
    "CMakeLists.txt": "root_CMakeLists.txt",
    "sdkconfig.defaults": "sdkconfig.defaults",
    "main/CMakeLists.txt": "main_CMakeLists.txt",
    **{f"main/{name}": name for name in
       ("esp32mx_pins.h", "esp32mx_periph.h", "esp32mx_periph.c", "main.c")},
}

_DRIVERS = {
    "gpio": ("esp_driver_gpio", "driver/gpio.h"),
    "uart": ("esp_driver_uart", "driver/uart.h"),
    "i2c": ("esp_driver_i2c", "driver/i2c_master.h"),
    "spi": ("esp_driver_spi", "driver/spi_master.h"),
    "ledc": ("esp_driver_ledc", "driver/ledc.h"),
    "gptimer": ("esp_driver_gptimer", "driver/gptimer.h"),
    "adc": ("esp_adc", "esp_adc/adc_oneshot.h"),
    "adc_dma": ("esp_adc", "esp_adc/adc_continuous.h"),
    "mcpwm": ("esp_driver_mcpwm", "driver/mcpwm_prelude.h"),
    "sdmmc": ("esp_driver_sdmmc", "driver/sdmmc_host.h"),
    "parlio_tx": ("esp_driver_parlio", "driver/parlio_tx.h"),
    "parlio_rx": ("esp_driver_parlio", "driver/parlio_rx.h"),
    "dac_oneshot": ("esp_driver_dac", "driver/dac_oneshot.h"),
    "dac_continuous": ("esp_driver_dac", "driver/dac_continuous.h"),
    "emac": ("esp_eth", "esp_eth_mac_esp.h", "esp_eth_phy.h"),
    "rmt_tx": ("esp_driver_rmt", "driver/rmt_tx.h"),
    "rmt_rx": ("esp_driver_rmt", "driver/rmt_rx.h"),
    "i2s": ("esp_driver_i2s", "driver/i2s_std.h"),
    "twai": ("esp_driver_twai", "esp_twai.h", "esp_twai_onchip.h"),
    "pcnt": ("esp_driver_pcnt", "driver/pulse_cnt.h"),
    "wifi": ("esp_wifi", "esp_wifi.h"),
    "event": ("esp_event", "esp_event.h"),
    "netif": ("esp_netif", "esp_netif.h"),
    "nvs": ("nvs_flash", "nvs_flash.h"),
}


def _token(value, valid):
    if value not in valid:
        raise ValueError(f"Unsupported configuration value: {value!r}")
    return value


def _between(value, low, high, field):
    if not low <= value <= high:
        raise ValueError(f"{field} must be in {low}..{high}.")
    return value


def _burst(size, name):
    if size not in (0, 4, 8, 16, 32, 64, 128):
        raise ValueError(f"{name}: DMA burst 应为 0（默认）或 4..128 的二次幂。")


def _manifest(config):
    try:
        from esp32cubemx.core.component_registry import ComponentRegistry
    except ModuleNotFoundError as e:
        if e.name != "esp32cubemx.core.component_registry":
            raise
    else:
        # The store preview and generated project must use the same serializer.
        return ComponentRegistry.render_manifest(config)
    # Standalone codegen branch (the companion store worker is not merged).
    # JSON-quoted scalars are valid YAML, even for quotes, control chars and '#'.
    def quote(s):
        if not s.strip() or re.search(r"[\ud800-\udfff]", s):
            raise ValueError("组件清单字段不能为空或含非法 Unicode。")
        return re.sub(r"[\x7f-\x9f\u2028\u2029\ufffe\uffff]", lambda m: f"\\u{ord(m[0]):04x}",
                      json.dumps(s, ensure_ascii=False))
    rows = ["dependencies:", f"  idf: {quote(config.idf_version_constraint)}"]
    seen = set()
    for d in config.dependencies:
        short = d.name.casefold()
        identity = short if "/" in short else f"espressif/{short}"
        part = r"[A-Za-z0-9_][A-Za-z0-9_-]*"
        if not re.fullmatch(rf"(?:{part}/)?{part}", d.name) or short == "idf" or identity in seen:
            raise ValueError(f"无效或重复的组件名：{d.name!r}")
        seen.add(identity)
        key = quote(d.name) if "/" not in d.name and (d.name[0].isdigit() or short in (
            "yes", "no", "true", "false", "on", "off", "null")) else d.name
        if not (d.git or d.path or d.rules or not d.require or d.pre_release):
            rows.append(f"  {key}: {quote(d.version)}")
            continue
        rows.append(f"  {key}:")
        if d.version != "*" or not (d.git or d.path):
            rows.append(f"    version: {quote(d.version)}")
        for key in ("git", "path"):
            value = getattr(d, key)
            if value is not None:
                rows.append(f"    {key}: {quote(value)}")
        if d.rules:
            rows.append("    rules:")
            rows.extend(f"      - if: {quote(rule)}" for rule in d.rules)
        if not d.require:
            rows.append("    require: no")
        if d.pre_release:
            rows.append("    pre_release: true")
    return "\n".join(rows + ["", "# USER CODE BEGIN COMPONENTS", "# USER CODE END COMPONENTS", ""])


def _c_string(data: bytes) -> str:
    """Portable byte-exact literal; fixed-width octal avoids greedy hex escapes."""
    escapes = {34: '\\"', 92: '\\\\', 63: '\\?'}
    return '"' + ''.join(escapes.get(n, chr(n) if 32 <= n < 127 else f"\\{n:03o}")
                         for n in data) + '"'


def _wifi_field(data, capacity):
    # A maximum-length SSID/hex PSK occupies the whole IDF uint8_t array,
    # with no trailing NUL. Avoid GCC's unterminated-string warnings.
    if len(data) == capacity:
        return "{" + ", ".join(f"0x{b:02x}" for b in data) + "}"
    return _c_string(data)


def _wifi_profile(ssid, password, role):
    try:
        ssid, password = ssid.encode("utf-8"), password.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"Wi-Fi {role} 凭据包含无效 Unicode。") from None
    if not 1 <= len(ssid) <= 32 or 0 in ssid:
        raise ValueError(f"Wi-Fi {role} SSID 必须为 1–32 个 UTF-8 字节，不能含 NUL。")
    if 0 in password or (password and not
            (8 <= len(password) <= 63 or re.fullmatch(rb"[0-9A-Fa-f]{64}", password))):
        raise ValueError(f"Wi-Fi {role} 密码必须为空、8–63 个 UTF-8 字节或 64 位十六进制 PSK。")
    return dict(ssid=_wifi_field(ssid, 32), ssid_len=len(ssid),
                password=_wifi_field(password, 64), secured=bool(password))


def _ap_credentials(config):
    # W20 is an independently reviewable companion branch. Prefer its shared
    # resolver once integrated; standalone W21 also supports legacy AP files.
    resolver = getattr(project_model, "effective_ap_credentials", None)
    if resolver is not None:
        return resolver(config)
    supplied = config.model_fields_set
    legacy = (not supplied.intersection(("ap_ssid", "ap_password"))
              and bool(supplied.intersection(("ssid", "password"))))
    if config.mode == "AP" and config.ssid and (legacy or not config.ap_ssid):
        return config.ssid, config.ap_password or config.password
    return config.ap_ssid, config.ap_password


def _wifi_context(project, chip, drivers, warnings):
    if not project.system.wifi_enabled:
        return None
    if not getattr(chip, "has_wifi", True):
        warnings.append(f"{chip.idf_target} 没有内置 Wi-Fi，已省略 Wi-Fi 初始化和相关组件。")
        return None
    c = project.wifi
    mode = _token(c.mode, ("STA", "AP", "APSTA"))
    station = access_point = None
    if mode in ("STA", "APSTA"):
        station = _wifi_profile(c.ssid, c.password, "STA")
        _between(c.max_retry, 0, 255, "Wi-Fi STA maximum retries")
    if mode in ("AP", "APSTA"):
        access_point = _wifi_profile(*_ap_credentials(c), "AP")
        _between(c.ap_channel, 1, 13, "Wi-Fi AP channel")
        _between(c.ap_max_conn, 1, 10, "Wi-Fi AP maximum connections")
        if not access_point["secured"]:
            warnings.append("AP 未设置密码，生成的是开放热点。")
    drivers.update(("wifi", "event", "netif"))
    if c.init_nvs:
        drivers.add("nvs")
    return dict(mode=mode, ap=access_point, sta=station, config=c)


def _peripheral_template(env):
    """Bind credentials in the shared C template to their lexical interface.

    Each credential access belongs to an existing {% if wifi.sta/ap %} block.
    Scope those four fields at template compilation, never by searching or
    substituting rendered C (which could itself contain arbitrary credentials).
    The template text and its initialization sequence stay unchanged.
    """
    name = "esp32mx_periph.c.j2"
    source, filename, _ = env.loader.get_source(env, name)
    tree = env.parse(source, name=name, filename=filename)
    for branch in tree.find_all(nodes.If):
        flag = branch.test
        if not (isinstance(flag, nodes.Getattr) and flag.attr in ("sta", "ap")
                and isinstance(flag.node, nodes.Name) and flag.node.name == "wifi"):
            continue
        for value in branch.find_all(nodes.Getattr):
            if (value.attr in ("ssid", "password", "ssid_len", "secured")
                    and isinstance(value.node, nodes.Name) and value.node.name == "wifi"):
                value.node = nodes.Getattr(value.node, flag.attr, "load").set_lineno(value.lineno)
    return env.from_string(tree)


_CAPS = {
    "UART": "uart_instances", "I2C": "i2c_instances", "I3C": "i3c_instances",
    "SPI": "spi_instances", "I2S": "i2s_instances", "TWAI": "twai_instances",
    "MCPWM": "mcpwm_instances", "PCNT": "pcnt_units", "LEDC_CH": "ledc_channels",
    "RMT_CH": "rmt_channels", "ADC": "adc_units", "DAC_CH": "dac_channels",
    "SDMMC": "sdmmc_instances", "PARLIO": "parlio_instances", "EMAC": "emac_instances",
    "GPTIMER": "gptimer_instances", "USB_OTG": "usb_otg_instances",
}


def _enabled(items, prefix, chip, warnings):
    """Only valid catalog IDs may enter C identifiers. Old stubs have no caps."""
    caps = getattr(chip, "periph_caps", None)
    allowed = getattr(caps, _CAPS[prefix], None)
    signals = getattr(chip, "signals", None)
    for name, cfg in sorted(items.items()):
        if not cfg.enabled:
            continue
        match = re.fullmatch(re.escape(prefix) + r"(0|[1-9][0-9]*)", name)
        if not match:
            raise ValueError(f"Invalid {prefix} instance: {name!r}")
        n = int(match[1])
        if isinstance(allowed, int):
            supported = n < allowed
        elif allowed is not None:
            supported = name in allowed
        else:
            supported = (signals is None or prefix in ("GPTIMER", "USB_OTG") or name in signals
                         or any(key.startswith(name + "_") for key in signals))
        if supported:
            yield n, name, cfg
        else:
            warnings.append(f"{chip.idf_target} 不支持 {name}，已省略该外设。")


def _advanced(project, chip, pins, drivers, declarations, warnings):
    per = project.peripherals
    caps = getattr(chip, "periph_caps", None)
    rmt, i2s, twai, pcnt = [], [], [], []
    # IDF v6.1 non-DMA RMT allocates contiguous peripheral memory blocks,
    # not fixed channel numbers. The classic ESP32 shares all 8 TX/RX slots.
    target = chip.idf_target
    classic = target == "esp32"
    block_size = 64 if classic else 48
    half = 2 if target in ("esp32c3", "esp32c5", "esp32c6") else 4
    occupied = set()
    for n, name, c in _enabled(per.rmt, "RMT_CH", chip, warnings):
        direction = _token(c.direction.lower(), ("tx", "rx"))
        gpio = pins.get(name)
        if gpio is None:
            warnings.append(f"{name} 未分配引脚，已省略。")
            continue
        if direction == "tx" and chip.gpios[gpio].input_only:
            warnings.append(f"{name} TX 不能使用仅输入的 GPIO{gpio}，已省略。")
            continue
        _between(c.resolution_hz, 1, 0xffffffff, f"{name} resolution")
        if direction == "tx":
            _between(c.trans_queue_depth, 1, 0xffff, f"{name} TX queue depth")
        size = c.mem_block_symbols
        if size < block_size or size % 2:
            raise ValueError(f"{name}: RMT 符号数必须为偶数且至少为 {block_size}。")
        dma = c.with_dma
        if dma and not getattr(caps, "rmt_supports_dma", False):
            raise ValueError(f"{name}: {target} 不支持 RMT DMA。")
        if dma and direction == "tx" and size > 2046:
            raise ValueError(f"{name}: TX DMA 符号数超出双描述符容量（2046）。")
        _between(c.dma_burst_size, 0, 0xffffffff, f"{name} DMA burst")
        if c.dma_burst_size:
            warnings.append(f"{name}: IDF 6.1 RMT 没有公开的 DMA burst 设置，{c.dma_burst_size} 未应用。")
        count = 1 if dma else (size + block_size - 1) // block_size
        starts = ([half - 1 if direction == "tx" else 2 * half - 1] if dma else
                  range(8) if classic else range(half) if direction == "tx"
                  else range(half, 2 * half))
        for start in starts:
            if start + count <= 2 * half and occupied.isdisjoint(range(start, start + count)):
                occupied.update(range(start, start + count))
                break
        else:
            raise ValueError(f"{name}: {target} RMT 可用通道或符号内存不足；"
                             f"减少启用通道或将每通道符号数降至 {block_size}。")
        drivers.add("rmt_" + direction)
        declarations.append(f"rmt_channel_handle_t g_rmt_ch{n}")
        rmt.append(dict(n=n, direction=direction, gpio=gpio, config=c))

    for n, name, c in _enabled(per.i2s, "I2S", chip, warnings):
        role = _token(c.mode, ("std_master", "std_slave")).split("_")[1].upper()
        slots = _token(c.slot_mode.upper(), ("MONO", "STEREO"))
        bits = _token(c.data_bit_width, (8, 16, 24, 32))
        _between(c.sample_rate_hz, 1, 384000, f"{name} sample rate")
        bclk, ws, dout, din, mclk = (pins.get(f"{name}_{s}", -1)
                                     for s in ("BCLK", "WS", "DOUT", "DIN", "MCLK"))
        if min(bclk, ws) < 0 or max(dout, din) < 0:
            warnings.append(f"{name} 需要 BCLK、WS，并至少分配 DOUT 或 DIN，已省略。")
            continue
        # Both roles use the internal MCLK source; slave BCLK and WS are inputs.
        outputs = [dout, mclk] + ([bclk, ws] if role == "MASTER" else [])
        if any(g >= 0 and chip.gpios[g].input_only for g in outputs):
            warnings.append(f"{name} 输出不能使用仅输入的 GPIO，已省略。")
            continue
        if classic and mclk not in (-1, 0, 1, 3):
            warnings.append(f"{name}: ESP32 的 MCLK 仅支持 GPIO0、1 或 3，已省略。")
            continue
        directions = []
        for direction, gpio in (("tx", dout), ("rx", din)):
            if gpio >= 0:
                declarations.append(f"i2s_chan_handle_t g_i2s{n}_{direction}")
                directions.append(direction)
        drivers.add("i2s")
        _between(c.dma_desc_num, 2, 65535, f"{name} DMA descriptors")
        _between(c.dma_frame_num, 1, 0xffff, f"{name} DMA frames")
        if bits == 24 and c.dma_frame_num % 3:
            raise ValueError(f"{name}: 24 位 I2S 的 DMA 帧数必须为 3 的倍数。")
        i2s.append(dict(n=n, role=role, slots=slots, bits=bits, rate=c.sample_rate_hz,
                        bclk=bclk, ws=ws, dout=dout, din=din, mclk=mclk, directions=directions, config=c))

    for n, name, c in _enabled(per.twai, "TWAI", chip, warnings):
        tx, rx = pins.get(name + "_TX", -1), pins.get(name + "_RX", -1)
        if rx < 0 or (tx < 0 and not c.enable_listen_only) or (tx >= 0 and chip.gpios[tx].input_only):
            warnings.append(f"{name} 需要可输出的 TX 和一个 RX 引脚，已省略。")
            continue
        _between(c.bitrate, 1, getattr(caps, "twai_max_bitrate_hz", 1_000_000), f"{name} bitrate")
        _between(c.sp_permill, 0, 999, f"{name} sample point")
        _between(c.tx_queue_depth, 0 if c.enable_listen_only else 1, 0xffff, f"{name} TX queue depth")
        if c.enable_fd:
            if not getattr(caps, "twai_supports_fd", False):
                raise ValueError(f"{name}: {target} 不支持 CAN FD。")
            _between(c.data_bitrate, c.bitrate, caps.twai_max_data_bitrate_hz, f"{name} FD bitrate")
            _between(c.data_sp_permill, 0, 999, f"{name} FD sample point")
        drivers.add("twai")
        declarations.append(f"twai_node_handle_t g_twai{n}_node")
        twai.append(dict(n=n, tx=tx, rx=rx, config=c))

    for n, name, c in _enabled(per.pcnt, "PCNT", chip, warnings):
        a, b = pins.get(name + "_A", -1), pins.get(name + "_B", -1)
        if a < 0:
            warnings.append(f"{name} 需要 A 脉冲输入，已省略。")
            continue
        _between(c.low_limit, -32768, -1, f"{name} low limit")
        _between(c.high_limit, 1, 32767, f"{name} high limit")
        _between(c.glitch_filter_ns, 0, 0xffffffff, f"{name} glitch filter")
        drivers.add("pcnt")
        declarations.extend((f"pcnt_unit_handle_t g_pcnt{n}_unit", f"pcnt_channel_handle_t g_pcnt{n}_a"))
        if b >= 0:
            declarations.append(f"pcnt_channel_handle_t g_pcnt{n}_b")
        pcnt.append(dict(n=n, a=a, b=b, config=c))
    return dict(rmt=rmt, i2s=i2s, twai=twai, pcnt=pcnt,
                wifi=_wifi_context(project, chip, drivers, warnings))


def _phase3(project, chip, pins, drivers, declarations, warnings):
    """Prepare only usable, routed peripherals; skeletons explicitly say what is missing."""
    per, target = project.peripherals, chip.idf_target
    caps = getattr(chip, "periph_caps", None)
    pwm, sdmmc, parlio, dac, dac_dma, emac, skeletons = [], [], [], [], [], [], []

    def routed(name, suffixes, outputs):
        values = {s: pins.get(f"{name}_{s}", -1) for s in suffixes}
        missing = [s for s, g in values.items() if g < 0]
        bad = [s for s in outputs if values[s] >= 0 and chip.gpios[values[s]].input_only]
        if missing or bad:
            why = ("缺少 " + "/".join(missing)) if missing else ("/".join(bad) + " 不能使用仅输入引脚")
            warnings.append(f"{name}: {why}，已省略。")
            return None
        return values

    for n, name, c in _enabled(per.mcpwm, "MCPWM", chip, warnings):
        outputs = [(s.lower(), pins[name + "_OUT" + s]) for s in ("A", "B") if name + "_OUT" + s in pins]
        if not outputs or any(chip.gpios[g].input_only for _, g in outputs):
            warnings.append(f"{name} 须至少路由一个可输出的 OUTA/OUTB 引脚，已省略。")
            continue
        _between(c.resolution_hz, 1, 0xffffffff, f"{name} resolution")
        _between(c.period_ticks, 1, 65535, f"{name} period")
        _between(c.duty_ticks, 0, c.period_ticks, f"{name} duty")
        drivers.add("mcpwm")
        declarations.extend((f"mcpwm_timer_handle_t g_mcpwm{n}_timer", f"mcpwm_oper_handle_t g_mcpwm{n}_operator",
                             f"mcpwm_cmpr_handle_t g_mcpwm{n}_compare"))
        for role, _ in outputs:
            declarations.append(f"mcpwm_gen_handle_t g_mcpwm{n}_{role}")
        pwm.append(dict(n=n, config=c, outputs=outputs))

    for n, name, c in _enabled(per.sdmmc, "SDMMC", chip, warnings):
        width = _token(c.bus_width, (1, 4))
        _between(c.max_freq_khz, 1, 40_000, f"{name} 3.3V clock kHz")
        _between(c.dma_buffer_size, 1, 0x7fffffff, f"{name} DMA transfer buffer bytes")
        signals = ["CLK", "CMD", *(f"D{i}" for i in range(width))]
        io = routed(name, signals, signals)
        if io is None:
            continue
        # W15 exports the same official slot-1 pin map used in routing/DRC.
        from esp32cubemx.core import router
        fixed_sdmmc_slot1_pins = getattr(router, "fixed_sdmmc_slot1_pins", None)
        if fixed_sdmmc_slot1_pins is None:
            fixed = dict(zip(("CLK", "CMD", "D0", "D1", "D2", "D3"),
                             {"esp32": (14, 15, 2, 4, 12, 13), "esp32s31": (39, 40, 35, 36, 37, 38)}.get(target, ())))
        else:
            fixed = fixed_sdmmc_slot1_pins(target)
        if fixed and any(fixed[s] != g for s, g in io.items()):
            raise ValueError(f"{name}: {target} 的 SDMMC 插槽 1 引脚固定：{fixed}。")
        if not c.dma_enabled:
            warnings.append(f"{name} 主机使用硬件 DMA，不能禁用；缓冲区大小仅作应用分配提示。")
        drivers.add("sdmmc")
        sdmmc.append(dict(n=n, config=c, io=io))

    for n, name, c in _enabled(per.parlio, "PARLIO", chip, warnings):
        direction = _token(c.direction.lower(), ("tx", "rx"))
        width = _token(c.data_width, (1, 2, 4, 8, 16))
        max_width = getattr(caps, "parlio_max_data_width", 16)
        if width > max_width:
            raise ValueError(f"{name}: {target} 的 PARLIO 数据位宽上限为 {max_width} 位。")
        signals = ["CLK", *(f"D{i}" for i in range(width))]
        io = routed(name, signals, signals if direction == "tx" else ())
        if io is None:
            continue
        _between(c.clk_hz, 1, 0xffffffff, f"{name} clock")
        _between(c.trans_queue_depth, 1, 0xffff, f"{name} queue")
        _between(c.max_transfer_size, 1, 0x7fffffff, f"{name} transfer size")
        _burst(c.dma_burst_size, name)
        drivers.add("parlio_" + direction)
        declarations.append(f"parlio_{direction}_unit_handle_t g_parlio{n}_{direction}")
        parlio.append(dict(n=n, config=c, direction=direction, clk=io["CLK"], data=[io[s] for s in signals[1:]]))

    for n, name, c in _enabled(per.dac, "DAC_CH", chip, warnings):
        if target != "esp32" or n not in (0, 1):
            raise ValueError(f"{name}: 此工程仅支持经典 ESP32 的两个固定 DAC 输出。")
        mode = _token(c.mode, ("oneshot", "continuous_dma"))
        # Selecting a DAC channel implicitly selects its single physical pad.
        if pins.get(name, 25 + n) != 25 + n or (
                25 + n in project.pins and project.pins[25 + n].signal_id != name):
            raise ValueError(f"{name} 固定使用 GPIO{25 + n}，不能映射或复用。")
        if mode == "oneshot":
            _between(c.initial_value, 0, 255, f"{name} initial value")
            drivers.add("dac_oneshot")
            declarations.append(f"dac_oneshot_handle_t g_dac{n}_handle")
            dac.append(dict(n=n, config=c))
        else:
            if not getattr(caps, "dac_supports_dma", target == "esp32"):
                raise ValueError(f"{name}: 不支持连续 DAC DMA。")
            _between(c.dma_desc_num, 2, 65535, f"{name} DMA descriptors")
            _between(c.dma_buf_size, 32, 4092, f"{name} DMA buffer")
            if c.dma_buf_size % 2:
                raise ValueError(f"{name}: DAC DMA 缓冲大小必须是偶数。")
            _between(c.freq_hz, 648, 2_000_000, f"{name} DAC sample rate")
            drivers.add("dac_continuous")
            dac_dma.append(dict(n=n, config=c))
    if dac_dma:
        if len({(d["config"].freq_hz, d["config"].dma_desc_num, d["config"].dma_buf_size) for d in dac_dma}) > 1:
            raise ValueError("两个连续 DAC 通道须共享同一组 DMA 和时钟配置。")
        declarations.append("dac_continuous_handle_t g_dac_dma_handle")

    for n, name, c in _enabled(per.emac, "EMAC", chip, warnings):
        io = routed(name, ("MDC", "MDIO"), ("MDC", "MDIO"))
        if io is None:
            continue
        _token(c.phy_type, ("LAN8720", "IP101", "RTL8201", "DP83848", "KSZ80XX"))
        _between(c.phy_addr, -1, 31, f"{name} PHY address")
        _token(c.speed_mbps, (100, 1000) if getattr(caps, "emac_max_speed_mbps", 100) == 1000 else (100,))
        _token(c.dma_burst_len, (1, 2, 4, 8, 16, 32))
        drivers.add("emac")
        declarations.append(f"esp_eth_mac_t *g_emac{n}_mac")
        emac.append(dict(n=n, config=c, io=io))
        warnings.append(f"{name} 生成 MAC 骨架；需核对板级数据脚/参考时钟、PHY 能力并安装、启动以太网驱动。")

    for n, name, c in _enabled(per.i3c, "I3C", chip, warnings):
        _between(c.clk_speed_hz, 1, 0xffffffff, f"{name} clock")
        skeletons.append(f"{name}: esp_driver_i3c, SCL={pins.get(name + '_SCL', -1)}, SDA={pins.get(name + '_SDA', -1)}, "
                         f"{c.clk_speed_hz} Hz, internal pull-up={int(c.enable_internal_pullup)}. Add bus/device setup.")
    for n, name, c in _enabled(per.usb_otg, "USB_OTG", chip, warnings):
        role = _token(c.role, ("DEVICE", "HOST"))
        check_hs = getattr(project_model, "usb_otg_high_speed_for_instance", None)
        high_speed = (check_hs(caps, name) if check_hs and caps else
                      getattr(caps, "usb_otg_high_speed", False) and n == 0)
        speed = _token(c.speed, ("FULL_SPEED", "HIGH_SPEED") if high_speed else ("FULL_SPEED",))
        provider = "espressif/esp_tinyusb" if role == "DEVICE" else "espressif/usb"
        describe = getattr(project_model, "describe_usb_otg_pins", None)
        if describe is not None:
            pin_summary = describe(chip, name)["summary"]
        else:
            # Standalone W21 before the shared W20 hardware descriptor is merged.
            pin_summary = {
                ("esp32s3", "USB_OTG0"): "GPIO19 (USB_D-) / GPIO20 (USB_D+)",
                ("esp32p4", "USB_OTG0"): "USB_DM (Pin 49) / USB_DP (Pin 50)",
                ("esp32p4", "USB_OTG1"): "GPIO24 (USB_D-) / GPIO25 (USB_D+)",
                ("esp32s31", "USB_OTG0"): "USB_DM (Pin 45) / USB_DP (Pin 44)",
            }.get((target, name), "Consult the chip and board pinout.")
        skeletons.append(f"{name}: {role}, {speed}. {pin_summary}. "
                         f"Configure board PHY/power and add {provider} for the USB stack.")
    for name, c in sorted(per.display_cam.items()):
        if not c.enabled:
            continue
        cap = {"LCD_CAM0": "lcd_cam_supported", "MIPI_DSI0": "mipi_dsi_supported", "MIPI_CSI0": "mipi_csi_supported"}.get(name)
        if cap is None or not getattr(caps, cap, False):
            warnings.append(f"{target} 不支持显示/摄像头实例 {name}，已省略。")
            continue
        interface = _token(c.interface, ("RGB", "I8080", "DVP", "MIPI_DSI", "MIPI_CSI"))
        _between(c.pclk_hz, 1, 0xffffffff, f"{name} pixel clock")
        _burst(c.dma_burst_size, name)
        provider = "esp_driver_cam" if interface in ("DVP", "MIPI_CSI") else "esp_lcd"
        skeletons.append(f"{name}: {interface}, {c.pclk_hz} Hz, DMA double buffer={int(c.dma_double_buffer)}, "
                         f"burst={c.dma_burst_size}. Add {provider} and a board-specific panel/sensor driver.")
    warnings.extend(f"{x.split(':', 1)[0]} 仅生成配置提示，未初始化该设备。" for x in skeletons)
    return dict(pwm=pwm, sdmmc=sdmmc, parlio=parlio, dac=dac, dac_dma=dac_dma, emac=emac, skeletons=skeletons)


def _partitions_csv(config):
    for p in config.entries:
        for value in (p.name, p.type, p.subtype):
            if not value or value != value.strip() or re.search(r"[,#$\x00-\x1f\x7f]", value):
                raise ValueError("分区名称、类型和子类型不能含分隔符、环境变量或控制字符。")
        if p.size <= 0 or (p.offset is not None and p.offset < 0):
            raise ValueError(f"{p.name}: 分区大小必须为正，偏移量不能为负。")
    # Once integrated, use precisely the same serializer as the partition editor.
    try:
        from esp32cubemx.core.partitions import PartitionManager
    except ModuleNotFoundError as exc:
        if exc.name != "esp32cubemx.core.partitions":
            raise
        # Allow the isolated codegen worker to run on its frozen base without W9.
        rows = []
        for p in config.entries:
            is_data = p.type.lower() in ("data", "1", "0x01", "0x1")
            subtype = "ota" if is_data and p.subtype.lower() == "otadata" else p.subtype
            rows.append(",".join((p.name, p.type, subtype, "" if p.offset is None else hex(p.offset),
                                  hex(p.size), "encrypted" if p.encrypted else "")))
        return rows
    return [line for line in PartitionManager().render_csv(config).splitlines()
            if line and not line.startswith("#")]


class IdfV61CodeGenerator:
    def __init__(self, hw_db, router):
        self.hw_db = hw_db
        self.router = router
        self.templates = Environment(
            loader=FileSystemLoader(Path(__file__).with_name("templates")),
            undefined=StrictUndefined, keep_trailing_newline=True,
            trim_blocks=True, lstrip_blocks=True,
        )
        self._periph_template = _peripheral_template(self.templates)
        self.merger = UserCodeMerger()

    def preview(self, project: ProjectConfig) -> CodeGenResult:
        chip = self.hw_db.get_chip(project.hardware.chip_id)
        target = _token(chip.idf_target, SUPPORTED_TARGETS)
        if project.meta.idf_version != "6.1":
            raise ValueError("This generator requires ESP-IDF 6.1.")
        sys = project.system
        _token(sys.cpu_freq_mhz, getattr(chip, "supported_cpu_freqs_mhz", [80, 160, 240]))
        _token(sys.flash_size_mb, (1, 2, 4, 8, 16, 32, 64, 128))
        _token(sys.log_default_level, ("NONE", "ERROR", "WARN", "INFO", "DEBUG", "VERBOSE"))
        if not 1 <= sys.freertos_hz <= 1000:
            raise ValueError("FreeRTOS frequency must be 1..1000 Hz.")
        pins, blocks, decl, warnings = [], [], [], []
        raw_name = project.meta.project_name
        validator = getattr(project_model, "validate_cmake_project_name", None)
        if validator is not None and validator(raw_name)[0]:
            pname = raw_name
        else:
            pname = re.sub(r"[^A-Za-z0-9_-]", "_", raw_name)
            if not pname or not (pname[0].isascii() and (pname[0].isalpha() or pname[0] == "_")):
                pname = "esp32mx_" + pname
            if pname != raw_name:
                warnings.append(f"工程名 {raw_name!r} 不符合 CMake 命名规范，生成 CMakeLists.txt 时已规范为 {pname!r}。")
        psram_bus = None
        if sys.psram_mode.value != "none" and sys.psram_size_mb != 0:
            if getattr(chip, "has_psram_support", True):
                requested = "OCT" if sys.psram_mode.value == "octal" else "QUAD"
                # IDF v6.1 target-specific esp_psram/Kconfig.spiram choices.
                psram_bus = {"esp32": "QUAD", "esp32c5": "QUAD", "esp32c61": "QUAD",
                             "esp32p4": "HEX", "esp32s31": "OCT"}.get(target, requested)
                if psram_bus != requested:
                    warnings.append(f"{target} 的 PSRAM 仅支持 {psram_bus} 模式，已使用芯片原生模式。")
            else:
                warnings.append(f"{target} 不支持 PSRAM，已省略相关配置。")
        if target == "esp32" and sys.console_channel.value == "usb_serial_jtag":
            raise ValueError("ESP32 无 USB Serial/JTAG 控制台，请选择 UART0 或禁用控制台。")
        drivers = {"gpio"}  # Generated pin header uses the GPIO enum.
        pinmap = {}
        names = set()
        for gpio, p in sorted(project.pins.items()):
            if gpio != p.gpio or gpio not in chip.gpios:
                raise ValueError(f"Invalid GPIO assignment: {gpio}")
            route = self.router.classify_routing(chip, gpio, p.signal_id).value
            key = f"ESP32MX_GPIO{gpio}"
            names.add(key)
            pins.append((key, gpio, route))
            if p.user_label:
                name = re.sub(r"[^A-Z0-9_]", "_", p.user_label.upper()).strip("_")
                if not name or name[0].isdigit():
                    name = f"PIN_{name}"
                name += "_GPIO"
                if name in names:
                    warnings.append(f"Duplicate pin label {name}; GPIO{gpio} retains its numbered macro.")
                else:
                    names.add(name)
                    pins.append((name, gpio, route))
            if not p.signal_id.startswith("GPIO_"):
                if p.signal_id in pinmap:
                    raise ValueError(f"Duplicate assignment: {p.signal_id}")
                pinmap[p.signal_id] = gpio
                continue
            interrupt = {"exti_rising": "POSEDGE", "exti_falling": "NEGEDGE", "exti_anyedge": "ANYEDGE"}
            mode = p.gpio_mode.value
            out = mode in ("output", "output_od", "input_output", "input_output_od")
            setup = []
            if out:
                _token(p.init_level, (0, 1))
                setup.extend([f"TRY(gpio_set_level(GPIO_NUM_{gpio}, {p.init_level}));",
                              f"TRY(gpio_set_drive_capability(GPIO_NUM_{gpio}, {p.drive_strength.value}));"])
            blocks.append(f"""gpio_config_t cfg = {{
    .pin_bit_mask = 1ULL << {gpio}, .mode = GPIO_MODE_{'INPUT' if mode in interrupt else mode.upper()},
    .pull_up_en = GPIO_PULLUP_{'ENABLE' if p.pull.value == 'pull_up' else 'DISABLE'},
    .pull_down_en = GPIO_PULLDOWN_{'ENABLE' if p.pull.value == 'pull_down' else 'DISABLE'},
}};
TRY(gpio_config(&cfg));
TRY(gpio_set_intr_type(GPIO_NUM_{gpio}, GPIO_INTR_{interrupt.get(mode, 'DISABLE')}));
""" + "\n".join(setup))
        per = project.peripherals
        def pin(signal, default=-1):
            return pinmap.get(signal, default)

        caps = getattr(chip, "periph_caps", None)
        for n, name, c in _enabled(per.uart, "UART", chip, warnings):
            parity = _token(c.parity, ("NONE","DISABLE","EVEN","ODD"))
            flow = _token(c.flow_ctrl, ("DISABLE","RTS","CTS","CTS_RTS"))
            bits = _token(c.data_bits, (5,6,7,8))
            stop = _token(c.stop_bits, (1,2))
            v = [str(pin(f"{name}_{s}","UART_PIN_NO_CHANGE")) for s in ("TX","RX","RTS","CTS")]
            if c.baud_rate < 1 or c.rx_buffer_size <= 128 or 0 < c.tx_buffer_size <= 128 or c.tx_buffer_size < 0:
                raise ValueError(f"{name}: invalid baud or driver buffer size")
            if (("CTS" in flow and v[3] == "UART_PIN_NO_CHANGE") or
                    ("RTS" in flow and v[2] == "UART_PIN_NO_CHANGE")):
                warnings.append(f"{name}: flow-control pins are not assigned; omitted.")
                continue
            drivers.add("uart")
            blocks.append(f"""uart_config_t cfg = {{
    .baud_rate = {c.baud_rate}, .data_bits = UART_DATA_{bits}_BITS,
    .parity = UART_PARITY_{'DISABLE' if parity == 'NONE' else parity},
    .stop_bits = UART_STOP_BITS_{stop}, .flow_ctrl = UART_HW_FLOWCTRL_{flow},
    .rx_flow_ctrl_thresh = {'122' if 'RTS' in flow else '0'}, .source_clk = UART_SCLK_DEFAULT,
}};
TRY(uart_param_config(UART_NUM_{n}, &cfg));
TRY(uart_set_pin(UART_NUM_{n}, {', '.join(v)}, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE));
TRY(uart_driver_install(UART_NUM_{n}, {c.rx_buffer_size}, {c.tx_buffer_size}, 0, NULL, 0));""")

        for n, name, c in _enabled(per.i2c, "I2C", chip, warnings):
            scl, sda = pin(name+"_SCL"), pin(name+"_SDA")
            if min(scl, sda) < 0:
                warnings.append(f"{name}: both SDA and SCL are required; omitted.")
                continue
            drivers.add("i2c")
            handle = f"g_i2c{n}_bus"
            decl.append(f"i2c_master_bus_handle_t {handle}")
            if not 0 <= c.glitch_ignore_cnt <= 255 or not 1 <= c.clk_speed_hz <= getattr(caps, "i2c_max_speed_hz", 400000):
                raise ValueError(f"{name}: invalid glitch filter or bus speed")
            blocks.append(f"""/* Device clock: {c.clk_speed_hz} Hz; set scl_speed_hz when adding a device. */
i2c_master_bus_config_t cfg = {{
    .clk_source = I2C_CLK_SRC_DEFAULT, .i2c_port = I2C_NUM_{n},
    .scl_io_num = {scl}, .sda_io_num = {sda},
    .glitch_ignore_cnt = {c.glitch_ignore_cnt},
    .flags.enable_internal_pullup = {int(c.enable_internal_pullup)},
}};
TRY(i2c_new_master_bus(&cfg, &{handle}));""")

        for n, name, c in _enabled(per.spi, "SPI", chip, warnings):
            clk, mosi, miso, wp, hd, cs = [pin(f"{name}_{s}") for s in ("CLK","MOSI","MISO","WP","HD","CS0")]
            if clk < 0 or (mosi < 0 and miso < 0):
                warnings.append(f"{name}: CLK and at least one data pin are required; omitted.")
                continue
            dma = _token(c.dma_channel, ("SPI_DMA_CH_AUTO", "SPI_DMA_DISABLED"))
            if c.max_transfer_sz < 0 or not 1 <= c.clock_speed_hz <= getattr(caps, "spi_max_clock_hz", 80_000_000):
                raise ValueError(f"{name}: invalid SPI clock or maximum transfer size")
            _burst(c.dma_burst_size, name)
            if c.dma_burst_size and (target in ("esp32", "esp32c3") or dma == "SPI_DMA_DISABLED"):
                warnings.append(f"{name}: 当前芯片或禁用 DMA 的总线不应用 burst 设置。")
            drivers.add("spi")
            blocks.append(f"""/* Device setup: clock_speed_hz = {c.clock_speed_hz}, spics_io_num = {cs}. */
spi_bus_config_t cfg = {{
    .sclk_io_num = {clk}, .mosi_io_num = {mosi}, .miso_io_num = {miso},
    .quadwp_io_num = {wp}, .quadhd_io_num = {hd},
    .data4_io_num = -1, .data5_io_num = -1, .data6_io_num = -1, .data7_io_num = -1,
    .max_transfer_sz = {c.max_transfer_sz}, .dma_burst_size = {c.dma_burst_size},
}};
TRY(spi_bus_initialize(SPI{n}_HOST, &cfg, {dma}));""")

        timers = {}
        for n, name, c in _enabled(per.ledc, "LEDC_CH", chip, warnings):
            gpio = pin(name)
            if gpio < 0:
                warnings.append(f"{name}: no output pin assigned; omitted.")
                continue
            t = _token(c.timer_num, tuple(range(4)))
            clocks = {"LEDC_AUTO_CLK", "LEDC_USE_RC_FAST_CLK"}
            clocks.add("LEDC_USE_APB_CLK" if target in ("esp32", "esp32s3", "esp32c3")
                       else "LEDC_USE_PLL_DIV_CLK")
            if target != "esp32":
                clocks.add("LEDC_USE_XTAL_CLK")
            if c.clk_cfg not in clocks:
                raise ValueError(f"{target} 不支持 LEDC 时钟源 {c.clk_cfg!r}；可选 {', '.join(sorted(clocks))}。")
            clock = c.clk_cfg
            bits = _between(c.duty_resolution_bits, 1, getattr(caps, "ledc_max_duty_resolution_bits", 14),
                            f"{name} duty resolution")
            if not 0 <= c.duty_percent <= 100 or c.frequency_hz < 1:
                raise ValueError(f"{name}: invalid frequency or duty")
            drivers.add("ledc")
            cfg = (clock, bits, c.frequency_hz)
            if t in timers and timers[t] != cfg:
                raise ValueError(f"Inconsistent settings on LEDC timer {t}.")
            if t not in timers:
                timers[t] = cfg
                blocks.append(f"""ledc_timer_config_t cfg = {{
    .speed_mode = LEDC_LOW_SPEED_MODE, .timer_num = LEDC_TIMER_{t},
    .duty_resolution = LEDC_TIMER_{bits}_BIT, .freq_hz = {c.frequency_hz},
    .clk_cfg = {clock},
}};
TRY(ledc_timer_config(&cfg));""")
            duty = round(c.duty_percent * ((1 << bits) - 1) / 100)
            blocks.append(f"""ledc_channel_config_t cfg = {{
    .gpio_num = {gpio}, .speed_mode = LEDC_LOW_SPEED_MODE,
    .channel = LEDC_CHANNEL_{n}, .timer_sel = LEDC_TIMER_{t}, .duty = {duty}, .hpoint = 0,
}};
TRY(ledc_channel_config(&cfg));""")

        for n, name, c in _enabled(per.gptimer, "GPTIMER", chip, warnings):
            d = _token(c.direction, ("GPTIMER_COUNT_UP","GPTIMER_COUNT_DOWN"))
            if not 1 <= c.resolution_hz <= 0xFFFFFFFF or not 0 <= c.alarm_count < (1 << 54):
                raise ValueError(f"{name}: invalid timer resolution/alarm")
            if c.auto_reload and c.alarm_count == 0:
                raise ValueError(f"{name}: auto-reload requires a nonzero alarm count.")
            if d == "GPTIMER_COUNT_DOWN" and c.alarm_count == (1 << 54) - 1:
                raise ValueError(f"{name}: no greater valid reload count for down counter.")
            reload = 0 if d == "GPTIMER_COUNT_UP" else c.alarm_count + 1
            handle = f"g_gptimer{n}"
            drivers.add("gptimer")
            decl.append(f"gptimer_handle_t {handle}")
            blocks.append(f"""gptimer_config_t cfg = {{
    .clk_src = GPTIMER_CLK_SRC_DEFAULT, .direction = {d}, .resolution_hz = {c.resolution_hz},
}};
gptimer_alarm_config_t alarm = {{
    .alarm_count = {c.alarm_count}ULL, .reload_count = {reload}ULL,
    .flags.auto_reload_on_alarm = {int(c.auto_reload)},
}};
TRY(gptimer_new_timer(&cfg, &{handle}));
TRY(gptimer_set_alarm_action({handle}, &alarm));
TRY(gptimer_set_raw_count({handle}, {reload}ULL));
TRY(gptimer_enable({handle}));""")

        adc_dma = []
        for n, name, c in _enabled(per.adc, "ADC", chip, warnings):
            mode = _token(c.mode, ("oneshot", "continuous_dma"))
            check_oneshot = getattr(project_model, "adc_oneshot_for_instance", None)
            oneshot_ok = (check_oneshot(chip, name) if check_oneshot and caps else
                          not (target == "esp32c3" and n == 2))
            if mode == "oneshot" and not oneshot_ok:
                warnings.append("ESP32-C3 的 ADC2 单次采样受芯片勘误限制，已省略；请使用 ADC1。")
                continue
            if target == "esp32s31":
                atten, width = "ADC_ATTEN_DB_0", "ADC_BITWIDTH_DEFAULT"
                if c.atten != atten or c.bitwidth not in (width, "ADC_BITWIDTH_17"):
                    warnings.append(f"{name}: ESP32-S31 使用原生 17 位宽和 0 dB 衰减。")
            else:
                atten = _token(c.atten, ("ADC_ATTEN_DB_0","ADC_ATTEN_DB_2_5","ADC_ATTEN_DB_6","ADC_ATTEN_DB_12"))
                width = _token(c.bitwidth, ("ADC_BITWIDTH_DEFAULT","ADC_BITWIDTH_12"))
            indices = []
            for sig, g in pinmap.items():
                m = re.fullmatch(name + r"_CH(0|[1-9][0-9]*)", sig)
                if not m:
                    continue
                i = int(m[1])
                if (chip.gpios[g].adc_unit, chip.gpios[g].adc_channel) != (int(n), i):
                    warnings.append(f"{name}_CH{i}: invalid fixed mapping; channel omitted.")
                    continue
                indices.append(i)
            if mode == "continuous_dma":
                check_dma = getattr(project_model, "adc_dma_for_instance", None)
                dma_ok = (check_dma(chip, name) if check_dma and caps else
                          getattr(caps, "adc_supports_dma", True) and not (n == 2 and target in ("esp32", "esp32c3", "esp32s3")))
                if not dma_ok:
                    raise ValueError(f"{name}: {target} 的该 ADC 单元不支持连续 DMA。")
                if not indices:
                    warnings.append(f"{name} 连续 DMA 至少需要一个已路由的固定模拟通道，已省略。")
                    continue
                _between(c.sample_freq_hz, 20000 if target == "esp32" else 611,
                         2000000 if target == "esp32" else 83333, f"{name} DMA sample rate")
                _between(c.dma_max_store_buf_size, c.dma_conv_frame_size, 0xffffffff, f"{name} DMA store bytes")
                if c.dma_conv_frame_size < 4 or c.dma_conv_frame_size % 4:
                    raise ValueError(f"{name}: ADC DMA 帧大小须为 4 字节的正整数倍。")
                adc_dma.append(dict(n=n, indices=sorted(indices), atten=atten, config=c))
                drivers.add("adc_dma")
                decl.append(f"adc_continuous_handle_t g_adc{n}_dma_handle")
                continue
            handle = f"g_adc{n}_handle"
            drivers.add("adc")
            decl.append(f"adc_oneshot_unit_handle_t {handle}")
            channels = [f"TRY(adc_oneshot_config_channel({handle}, ADC_CHANNEL_{i}, &channel));" for i in sorted(indices)]
            blocks.append(f"""adc_oneshot_unit_init_cfg_t cfg = {{.unit_id = ADC_UNIT_{n}}};
TRY(adc_oneshot_new_unit(&cfg, &{handle}));""" + (
                f"\nadc_oneshot_chan_cfg_t channel = {{.atten = {atten}, .bitwidth = {width}}};\n" +
                "\n".join(channels) if channels else ""))
        advanced = _advanced(project, chip, pinmap, drivers, decl, warnings)
        if len({(x["config"].sample_freq_hz, x["config"].dma_max_store_buf_size, x["config"].dma_conv_frame_size)
                for x in adc_dma}) > 1:
            raise ValueError("两个 ADC 单元共享一个 DMA 引擎，采样频率和缓冲配置必须一致。")
        advanced.update(_phase3(project, chip, pinmap, drivers, decl, warnings), adc_dma=adc_dma)
        if target == "esp32" and sum((bool(adc_dma), bool(advanced["dac_dma"]),
                                       any(s["n"] == 0 for s in advanced["i2s"]))) > 1:
            raise ValueError("经典 ESP32 的 ADC DMA、DAC DMA 和 I2S0 共用 I2S0 硬件，不能同时初始化。")
        components = sorted({_DRIVERS[d][0] for d in drivers})
        headers = sorted({h for d in drivers for h in _DRIVERS[d][1:]})
        templates = _FILES.copy()
        manifest = ""
        if project.components.dependencies:
            templates["main/idf_component.yml"] = "idf_component.yml"
            manifest = _manifest(project.components)
        partition_rows = []
        if project.partitions.use_custom_table:
            if (project.partitions.offset_base < 0x8000 or project.partitions.offset_base % 0x1000 or
                    project.partitions.offset_base + 0x1000 >= sys.flash_size_mb * 0x100000):
                raise ValueError("分区表基址应不小于 0x8000、按 4 KiB 对齐，且在 Flash 范围内。")
            partition_rows = _partitions_csv(project.partitions)
            templates["partitions.csv"] = "partitions.csv"
            if advanced["wifi"] and project.wifi.init_nvs and not any(
                    p.name == "nvs" and p.type == "data" and p.subtype == "nvs"
                    for p in project.partitions.entries):
                warnings.append("Wi-Fi 启用了 NVS，但自定义分区表无默认 nvs 分区；启动前请补上。")
        context = dict(project_name=pname, sys=sys, idf_target=target, psram_bus=psram_bus,
                       components=components, headers=headers, declarations=decl, pins=pins, blocks=blocks,
                       partitions=project.partitions, partition_rows=partition_rows, manifest=manifest, **advanced)
        files = []
        for path, name in templates.items():
            template = (self._periph_template if name == "esp32mx_periph.c"
                        else self.templates.get_template(name + ".j2"))
            files.append(GeneratedFile(rel_path=path, content=template.render(context)))
        return CodeGenResult(files=files, required_idf_components=components, warnings=warnings)

    def generate_to_dir(self, project: ProjectConfig, output_dir: Path) -> CodeGenResult:
        result = self.preview(project)
        root = Path(output_dir).resolve()
        if (root / "sdkconfig").is_file():
            result.warnings.append("未修改已有 sdkconfig；ESP-IDF 会优先使用其中已保存的设置，"
                                   "请在构建前核对或备份后重新生成 sdkconfig。")
        if not project.partitions.use_custom_table and (root / "partitions.csv").is_file():
            result.warnings.append("已切回默认分区表；旧 partitions.csv 保留在磁盘上，本次生成不引用它。")
        # IDF automatically reads a manifest, unlike an inactive partitions.csv.
        # Deselecting the last dependency must not leave a stale build dependency.
        manifest = root / "main/idf_component.yml"
        if manifest.resolve() != manifest:
            raise ValueError("Refusing symlinked output: main/idf_component.yml")
        base = manifest.name + ".esp32mx-disabled"
        archives = {}
        if manifest.parent.is_dir():
            for sibling in manifest.parent.iterdir():
                if m := re.fullmatch(re.escape(base) + r"\.([1-9][0-9]*)", sibling.name):
                    archives[int(m[1])] = sibling
        archive = None
        if not project.components.dependencies and manifest.is_file():
            if "COMPONENTS" not in self.merger.extract_blocks(manifest.read_bytes().decode("utf-8")):
                raise ValueError("main/idf_component.yml 未由工具管理。请先移走它，以免 IDF 继续解析旧依赖。")
            archive = manifest.with_name(f"{base}.{max(archives, default=0) + 1}")
            result.warnings.append(f"已取消组件依赖，原清单（含用户区）移至 main/{archive.name}。")
        planned = []
        for file in result.files:
            dst = root / file.rel_path
            if dst.resolve() != dst:
                raise ValueError(f"Refusing symlinked output: {file.rel_path}")
            existing = dst.read_bytes().decode("utf-8") if dst.exists() else None
            if existing is None and dst == manifest and archives:
                old = archives[max(archives)]
                if old.resolve() != old or not old.is_file():
                    raise ValueError(f"Refusing invalid manifest backup: {old.name}")
                existing = old.read_bytes().decode("utf-8")
            if existing is not None and existing.strip() and not self.merger.extract_blocks(existing):
                raise ValueError(f"Refusing to overwrite unmarked file: {file.rel_path}")
            file.content, file.preserved_user_blocks = self.merger.merge(file.content, existing)
            planned.append((dst, file.content.encode("utf-8")))
        for dst, content in planned:
            dst.parent.mkdir(parents=True, exist_ok=True)
            temporary = None
            try:
                with NamedTemporaryFile(dir=dst.parent, delete=False) as handle:
                    temporary = Path(handle.name)
                    handle.write(content)
                temporary.replace(dst)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        if archive is not None:
            manifest.rename(archive)
        return result
