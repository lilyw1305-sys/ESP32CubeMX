"""Validated ESP32 hardware catalogue.

Sources: Espressif ESP32-S3 Series datasheet, pin and IO MUX tables;
ESP32-S3-WROOM-1/WROOM-1U datasheet Tables 1-1, 3-1 and Section 9.
GPIO9 is FSPIHD, GPIO14 FSPIWP. The brief's N16R8V is a legacy
catalogue ID, not a real SKU; it maps to the official N16R16VA.
"""
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from .contracts import ChipSpec, ModuleSpec, PhysicalPin, HardwareSelection, TargetType

_Spec = TypeVar("_Spec", bound=BaseModel)


def _read_specs(directory: Path, model: type[_Spec], key: str) -> dict[str, _Spec]:
    records: dict[str, _Spec] = {}
    for path in sorted(directory.glob("*.json")):
        try:
            item = model.model_validate_json(path.read_text(encoding="utf-8"))
            ident = getattr(item, key)
            if ident in records:
                raise ValueError(f"duplicate ID {ident!r}")
        except ValueError as exc:
            raise ValueError(f"Invalid hardware database file {path}: {exc}") from exc
        records[ident] = item
    return records


class HardwareDB:
    def __init__(self, data_dir: Path | None = None):
        root = Path(data_dir) if data_dir is not None else Path(__file__).resolve().parents[1] / "data"
        self._chips = _read_specs(root / "chips", ChipSpec, "chip_id")
        self._modules = _read_specs(root / "modules", ModuleSpec, "module_id")
        for module in self._modules.values():
            if module.chip_id not in self._chips:
                raise ValueError(f"Module {module.module_id!r} references unknown chip {module.chip_id!r}")
            if module.default_variant not in module.variants:
                raise ValueError(f"Module {module.module_id!r} has unknown default variant")

    def list_chips(self) -> list[str]:
        return sorted(self._chips)

    def list_modules(self) -> list[str]:
        return sorted(self._modules)

    def get_chip(self, chip_id: str) -> ChipSpec:
        if chip_id not in self._chips:
            raise KeyError(f"Unknown chip {chip_id!r}; available: {', '.join(self.list_chips())}")
        return self._chips[chip_id].model_copy(deep=True)

    def get_module(self, module_id: str) -> ModuleSpec:
        if module_id not in self._modules:
            raise KeyError(f"Unknown module {module_id!r}; available: {', '.join(self.list_modules())}")
        return self._modules[module_id].model_copy(deep=True)

    def _selected_module(self, hw: HardwareSelection) -> ModuleSpec:
        if not hw.module_id:
            raise KeyError("Module target requires a module ID")
        module = self.get_module(hw.module_id)
        if module.chip_id != hw.chip_id:
            raise KeyError(f"Module {module.module_id!r} does not use chip {hw.chip_id!r}")
        return module

    def get_reserved_gpios(self, hw: HardwareSelection) -> dict[int, str]:
        reserved = {
            g: "Reserved for SPI0/1 flash or PSRAM"
            for g, caps in self.get_chip(hw.chip_id).gpios.items()
            if caps.reserved_flash
        }
        # The bare C5 catalogue depicts the HR2/HR8 package, whose PSRAM
        # is wired to GPIO15 independently of the software configuration.
        # The separate WROOM-1-N4 module profile leaves GPIO15 available.
        if hw.target_type is TargetType.CHIP and hw.chip_id == "esp32c5":
            reserved.setdefault(15, "Reserved for integrated Quad PSRAM on ESP32-C5HR2/HR8")
        if hw.target_type is TargetType.MODULE:
            module = self._selected_module(hw)
            variant_id = hw.variant_id or module.default_variant
            if variant_id not in module.variants:
                raise KeyError(f"Unknown variant {variant_id!r} for {module.module_id!r}")
            variant = module.variants[variant_id]
            memory = {"quad": "Quad PSRAM", "octal": "Octal PSRAM"}.get(
                variant.psram_mode.value, "module memory"
            )
            for g in variant.reserved_gpios:
                reserved.setdefault(g, f"Reserved for {memory} on {variant_id}")
        return reserved

    def get_physical_pins(self, hw: HardwareSelection) -> list[PhysicalPin]:
        if hw.target_type is TargetType.CHIP:
            return self.get_chip(hw.chip_id).physical_pins
        return self._selected_module(hw).physical_pins

    def is_gpio_exposed(self, hw: HardwareSelection, gpio: int) -> bool:
        return any(pin.gpio == gpio for pin in self.get_physical_pins(hw))
