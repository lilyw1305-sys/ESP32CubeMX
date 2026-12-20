"""C61 module-level acceptance: silicon capabilities, routing diagnostics and generated source."""

import tempfile
import unittest
from pathlib import Path

from esp32cubemx.codegen.generator import IdfV61CodeGenerator
from esp32cubemx.core.contracts import (
    ConsoleChannel, DiagnosticSeverity, PsramMode, RoutingType, TargetType, TwaiConfig,
)
from esp32cubemx.core.drc import DRCEngine
from esp32cubemx.core.hardware_db import HardwareDB
from esp32cubemx.core.project_model import (
    create_default_project, load_project, peripheral_inventory, save_project, sync_hardware_variant,
)
from esp32cubemx.core.router import SignalRouter


EXAMPLE = Path(__file__).resolve().parents[1] / "examples/esp32c61/c61_sensor_hub.esp32mx"


class C61AcceptanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = HardwareDB()
        cls.router = SignalRouter(cls.db)
        cls.drc = DRCEngine(cls.db, cls.router)
        cls.gen = IdfV61CodeGenerator(cls.db, cls.router)
        cls.chip = cls.db.get_chip("esp32c61")

    def new_module(self, variant="N8R2"):
        return create_default_project(self.db, TargetType.MODULE, "esp32c61", "esp32c61_wroom1",
                                      variant, "c61_check")

    def test_controller_inventory(self):
        inv = peripheral_inventory(self.chip.periph_caps)
        for group, names in {
            "uart": {"UART0", "UART1", "UART2"}, "i2c": {"I2C0"}, "spi": {"SPI2"},
            "i2s": {"I2S0"}, "adc": {"ADC1"}, "ledc": {f"LEDC_CH{i}" for i in range(6)},
            "twai": set(), "rmt": set(), "sdmmc": set(), "usb_otg": set(), "pcnt": set(),
            "mcpwm": set(), "parlio": set(),
        }.items():
            with self.subTest(group=group):
                self.assertEqual(set(inv[group]), names)
        self.assertTrue(self.chip.has_psram_support)
        self.assertEqual(self.chip.max_cpu_freq_mhz, 160)

    def test_wroom_package_pin_numbers_and_variants(self):
        for variant, ram in (("N8R2", 2), ("N8R8", 8)):
            with self.subTest(variant=variant):
                p = self.new_module(variant)
                self.assertEqual((p.system.flash_size_mb, p.system.psram_mode, p.system.psram_size_mb),
                                 (8, PsramMode.QUAD, ram))
                pads = {pad.pin_number: pad.gpio for pad in self.db.get_physical_pins(p.hardware)}
                self.assertEqual({n: pads[n] for n in (1, 8, 12, 13, 14, 15, 22, 24, 25, 29)},
                                 {1: None, 8: 0, 12: None, 13: 12, 14: 13, 15: 9,
                                  22: None, 24: 10, 25: 11, 29: None})
                # N8R2 and N8R8 both use SPICS1. No flash/PSRAM-bus pad is
                # an independent WROOM pin. GPIO14 must not reappear if the
                # project disables software access to PSRAM.
                p.system.psram_mode = PsramMode.NONE
                for gpio in range(14, 22):
                    with self.subTest(gpio=gpio):
                        self.assertFalse(self.db.is_gpio_exposed(p.hardware, gpio))
                        self.router.assign_signal(p, gpio, "GPIO_OUTPUT")
                blocked = {d.gpio for d in self.drc.run_checks(p) if d.severity == DiagnosticSeverity.ERROR}
                self.assertTrue(set(range(14, 22)).issubset(blocked))

    def test_native_pins_matrix_and_adc_rules(self):
        p = self.new_module()
        for gpio, sig in {11: "UART0_TX", 10: "UART0_RX", 6: "SPI2_CLK", 2: "SPI2_MISO",
                          7: "SPI2_MOSI", 8: "SPI2_CS0", 12: "USB_DN", 13: "USB_DP"}.items():
            with self.subTest(gpio=gpio, sig=sig):
                self.assertEqual(self.router.classify_routing(self.chip, gpio, sig), RoutingType.IO_MUX)
        self.assertEqual(self.router.classify_routing(self.chip, 22, "UART2_TX"), RoutingType.GPIO_MATRIX)
        for ch, gpio in enumerate((1, 3, 4, 5)):
            with self.subTest(adc_ch=ch):
                signal = f"ADC1_CH{ch}"
                self.router.assign_signal(p, gpio, signal)
                self.assertFalse(any(d.code == "PIN_ANALOG_MISMATCH" for d in self.drc.run_checks(p)))
                self.router.assign_signal(p, 2, signal)  # GPIO2 has no ADC despite the missing sequence number
                self.assertTrue(any(d.code == "PIN_ANALOG_MISMATCH" and d.gpio == 2
                                    for d in self.drc.run_checks(p)))
                self.router.clear_pin(p, 2)

    def test_straps_and_console_diagnostics(self):
        p = self.new_module()
        p.system.console_channel = ConsoleChannel.USB_SERIAL_JTAG
        for gpio in (3, 4, 7, 8, 9, 12, 13):
            self.router.assign_signal(p, gpio, "GPIO_OUTPUT")
        findings = self.drc.run_checks(p)
        self.assertEqual({d.gpio for d in findings if d.code == "PIN_STRAPPING_WARNING"}, {3, 4, 7, 8, 9})
        self.assertEqual({d.gpio for d in findings if d.code == "USB_JTAG_OVERRIDE"}, {12, 13})
        self.assertFalse(any(d.code == "CONSOLE_UNSUPPORTED" for d in findings))

    def test_unsupported_controller_from_other_chip(self):
        p = self.new_module()
        p.peripherals.twai["TWAI0"] = TwaiConfig(enabled=True)
        self.assertTrue(any(d.severity == DiagnosticSeverity.ERROR and
                            d.code == "PERIPH_INSTANCE_UNSUPPORTED" and d.peripheral == "TWAI0"
                            for d in self.drc.run_checks(p)))

    def test_sample_round_trip_and_export(self):
        p = load_project(EXAMPLE)
        sync_hardware_variant(p, self.db)
        self.assertEqual(p.hardware.chip_id, "esp32c61")
        self.assertEqual(self.drc.run_checks(p), [])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save_project(p, root / "saved.esp32mx")
            reread = load_project(root / "saved.esp32mx")
            self.assertEqual(reread, p)
            res = self.gen.generate_to_dir(reread, root / "out")
            self.assertFalse(res.warnings, res.warnings)
            self.assertTrue({"esp_driver_uart", "esp_driver_i2c", "esp_adc", "esp_driver_ledc"}
                            .issubset(res.required_idf_components))
            code = (root / "out/main/esp32mx_periph.c").read_text(encoding="utf-8")
            for token in ("uart_set_pin(UART_NUM_2, 22, 23,", "adc_oneshot_config_channel",
                          "ADC_CHANNEL_0", "i2c_new_master_bus", ".sda_io_num = 25",
                          ".scl_io_num = 26", "ledc_channel_config", ".gpio_num = 24"):
                self.assertIn(token, code)
            sdk = (root / "out/sdkconfig.defaults").read_text(encoding="utf-8")
            for token in ('CONFIG_IDF_TARGET="esp32c61"', "CONFIG_ESP_CONSOLE_USB_SERIAL_JTAG=y",
                          "CONFIG_SPIRAM=y", "CONFIG_SPIRAM_MODE_QUAD=y", "CONFIG_ESPTOOLPY_FLASHSIZE_8MB=y"):
                self.assertIn(token, sdk)


if __name__ == "__main__":
    unittest.main()
