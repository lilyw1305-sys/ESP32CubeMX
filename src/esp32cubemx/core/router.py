"""ESP32 pin routing and view projection against frozen W1/W2 contracts."""
from .contracts import (ChipSpec, Diagnostic, DiagnosticSeverity, GpioCapabilities, GpioMode,
                        HardwareDBProtocol, PeripheralSignalDef, PinAssignment, ProjectConfig,
                        PsramMode, ResolvedPinView, RoutingType, SignalDirection)
from .project_model import enable_routed_peripheral, project_reserved_gpios

_GPIO_MODES = {"GPIO_OUTPUT": GpioMode.OUTPUT, "GPIO_INPUT": GpioMode.INPUT,
               "GPIO_EXTI": GpioMode.EXTI_FALLING}
_SORT_SEVERITY = {DiagnosticSeverity.ERROR: 0, DiagnosticSeverity.WARNING: 1, DiagnosticSeverity.INFO: 2}

# The schema exposes one SDMMC host, not a slot selector. The generator uses
# SLOT_1 for this 1/4-bit bus. These slot pins are fixed on these two targets.
# Source: ESP-IDF v6.1, components/esp_hal_sd/<target>/include/soc/sdmmc_pins.h.
_SDMMC_SLOT1 = {
    "esp32": {"CLK": 14, "CMD": 15, "D0": 2, "D1": 4, "D2": 12, "D3": 13},
    "esp32s31": {"CLK": 39, "CMD": 40, "D0": 35, "D1": 36, "D2": 37, "D3": 38},
}


def fixed_sdmmc_slot1_pins(idf_target: str) -> dict[str, int]:
    """Fixed role→GPIO map for the generated slot; empty on matrix-routable targets."""
    return _SDMMC_SLOT1.get(idf_target, {}).copy()


def _native_signals(chip: ChipSpec, caps: GpioCapabilities) -> list[str]:
    pins = _SDMMC_SLOT1.get(getattr(chip, "idf_target", ""), {})
    return [*caps.io_mux_signals, *(f"SDMMC0_{role}" for role, gpio in pins.items() if gpio == caps.gpio)]


def _analog_signals(caps: GpioCapabilities) -> set[str]:
    signals = set()
    if caps.adc_unit is not None and caps.adc_channel is not None:
        signals.add(f"ADC{caps.adc_unit}_CH{caps.adc_channel}")
    if caps.touch_channel is not None:
        signals.add(f"TOUCH{caps.touch_channel}")
    # GpioCapabilities has no separate DAC field. Its pin-specific IO_MUX
    # list records the fixed channel just as the ADC fields record ADC pads.
    signals.update(name for name in caps.io_mux_signals if name.startswith("DAC_CH"))
    return signals


def _fixed_signal_matches(chip: ChipSpec, caps: GpioCapabilities | None, signal: str) -> bool:
    if caps is None:
        return False
    if signal.startswith(("ADC", "TOUCH", "DAC_CH")):
        return signal in _analog_signals(caps)
    return signal in _native_signals(chip, caps)


class SignalRouter:
    def __init__(self, hw_db: HardwareDBProtocol):
        self.hw_db = hw_db

    def classify_routing(self, chip: ChipSpec, gpio: int, signal_id: str) -> RoutingType:
        if signal_id.startswith("GPIO_"):
            return RoutingType.GPIO_DIRECT
        if signal_id.startswith("DAC_CH"):
            return RoutingType.ANALOG_FIXED
        caps = chip.gpios.get(gpio)
        if caps is not None and signal_id in _native_signals(chip, caps):
            return RoutingType.IO_MUX
        definition = chip.signals.get(signal_id)
        if signal_id.startswith("SDMMC0_") and definition is not None and not definition.matrix_routable:
            return RoutingType.UNASSIGNED  # Invalid fixed digital pad, not an analog or matrix route.
        if signal_id.startswith(("ADC", "TOUCH")) or (definition is not None and not definition.matrix_routable):
            return RoutingType.ANALOG_FIXED
        return RoutingType.GPIO_MATRIX

    def assign_signal(self, project: ProjectConfig, gpio: int, signal_id: str,
                      user_label: str | None = None) -> RoutingType:
        chip = self.hw_db.get_chip(project.hardware.chip_id)
        if signal_id not in chip.signals:
            raise ValueError(f"Unknown signal: {signal_id}")
        if gpio not in chip.gpios:
            raise ValueError(f"Unknown GPIO: {gpio}")
        existing = project.pins.get(gpio)
        if existing is not None and existing.locked:
            raise ValueError("Pin is locked")
        old_gpios = [] if signal_id.startswith("GPIO_") else [
            pin for pin, assignment in project.pins.items() if pin != gpio and assignment.signal_id == signal_id
        ]
        if any(project.pins[pin].locked for pin in old_gpios):
            raise ValueError(f"Signal {signal_id} is assigned to a locked pin")
        replacement = PinAssignment(gpio=gpio, signal_id=signal_id) if existing is None else existing.model_copy()
        replacement.signal_id = signal_id
        if user_label is not None:
            replacement.user_label = user_label
        if signal_id in _GPIO_MODES:
            replacement.gpio_mode = _GPIO_MODES[signal_id]
        for old in old_gpios:
            del project.pins[old]
        project.pins[gpio] = replacement
        enable_routed_peripheral(project, chip, signal_id)
        return self.classify_routing(chip, gpio, signal_id)

    def clear_pin(self, project: ProjectConfig, gpio: int) -> None:
        project.pins.pop(gpio, None)

    def set_user_label(self, project: ProjectConfig, gpio: int, label: str) -> None:
        if gpio in project.pins:
            project.pins[gpio].user_label = label

    def set_pin_locked(self, project: ProjectConfig, gpio: int, locked: bool) -> None:
        if gpio in project.pins:
            project.pins[gpio].locked = locked

    def get_signal_gpio(self, project: ProjectConfig, signal_id: str) -> int | None:
        return next((gpio for gpio, item in project.pins.items() if item.signal_id == signal_id), None)

    def get_available_signals_for_gpio(self, project: ProjectConfig,
                                       gpio: int) -> dict[str, list[PeripheralSignalDef]]:
        chip = self.hw_db.get_chip(project.hardware.chip_id)
        caps = chip.gpios.get(gpio)
        result: dict[str, list[PeripheralSignalDef]] = {key: [] for key in ("gpio", "io_mux", "analog", "matrix")}
        if caps is None:
            return result
        for signal in _GPIO_MODES:
            if signal in chip.signals and not (caps.input_only and signal == "GPIO_OUTPUT"):
                result["gpio"].append(chip.signals[signal])
        mux = _native_signals(chip, caps)
        result["io_mux"] = [chip.signals[key] for key in mux if key in chip.signals and not key.startswith("DAC_CH")
                            and not (caps.input_only and chip.signals[key].direction in
                                     (SignalDirection.OUTPUT, SignalDirection.BIDIR))]
        result["analog"] = [chip.signals[key] for key in sorted(_analog_signals(caps)) if key in chip.signals]
        result["matrix"] = sorted(
            (item for key, item in chip.signals.items()
             if item.matrix_routable and key not in mux and not key.startswith(("GPIO_", "ADC", "TOUCH", "DAC_CH"))
             and (not caps.input_only or item.direction == SignalDirection.INPUT)),
            key=lambda item: (item.peripheral, item.signal_id))
        return result

    def build_resolved_pin_views(self, project: ProjectConfig,
                                 diagnostics: list[Diagnostic] | None = None) -> list[ResolvedPinView]:
        chip = self.hw_db.get_chip(project.hardware.chip_id)
        reserved = project_reserved_gpios(self.hw_db, project)
        if project.system.psram_mode == PsramMode.OCTAL:
            for gpio, caps in chip.gpios.items():
                if caps.octal_mem_pin:
                    reserved.setdefault(gpio, "Octal PSRAM")
        by_gpio: dict[int, list[Diagnostic]] = {}
        for diagnostic in diagnostics or ():
            if diagnostic.gpio is not None:
                by_gpio.setdefault(diagnostic.gpio, []).append(diagnostic)
        views = []
        for pin in self.hw_db.get_physical_pins(project.hardware):
            gpio = pin.gpio
            assignment = project.pins.get(gpio)
            messages = by_gpio.get(gpio, [])
            routing = RoutingType.UNASSIGNED
            if gpio in reserved:
                routing = RoutingType.RESERVED
            elif assignment is not None:
                routing = self.classify_routing(chip, assignment.gpio, assignment.signal_id)
            views.append(ResolvedPinView(pin_number=pin.pin_number, pad_name=pin.name, pin_type=pin.pin_type,
                            side=pin.side, order_on_side=pin.order_on_side, gpio=gpio,
                            capabilities=chip.gpios.get(gpio), is_reserved=gpio in reserved,
                            reserved_reason=reserved.get(gpio, ""), routing=routing,
                            assigned_signal=assignment.signal_id if assignment else None,
                            user_label=assignment.user_label if assignment else "",
                            locked=assignment.locked if assignment else False, diagnostics=messages,
                            severity=min((m.severity for m in messages), key=_SORT_SEVERITY.get, default=None)))
        return views
