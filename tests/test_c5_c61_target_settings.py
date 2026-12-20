"""Checks through the same create/router/DRC/export path the GUI calls."""

import tempfile
import unittest
from pathlib import Path

from esp32cubemx.codegen.generator import IdfV61CodeGenerator
from esp32cubemx.core.contracts import PsramMode, RmtChannelConfig, TargetType, TwaiConfig
from esp32cubemx.core.drc import DRCEngine
from esp32cubemx.core.hardware_db import HardwareDB
from esp32cubemx.core.project_model import create_default_project, load_project, save_project, sync_hardware_variant
from esp32cubemx.core.router import SignalRouter


class TargetSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = HardwareDB()
        cls.router = SignalRouter(cls.db)
        cls.drc = DRCEngine(cls.db, cls.router)
        cls.codegen = IdfV61CodeGenerator(cls.db, cls.router)

    def bare(self, target):
        return create_default_project(self.db, TargetType.CHIP, target, None, None, "board_test")

    def test_bare_package_defaults_do_not_inherit_s3_memory(self):
        for target in ("esp32c5", "esp32c61"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as temp:
                p = self.bare(target)
                self.assertEqual((p.system.flash_size_mb, p.system.psram_mode, p.system.psram_size_mb),
                                 (2, PsramMode.NONE, 0))
                sdk = next(f.content for f in self.codegen.preview(p).files if f.rel_path == "sdkconfig.defaults")
                self.assertIn("CONFIG_ESPTOOLPY_FLASHSIZE_2MB=y", sdk)
                self.assertNotIn("CONFIG_SPIRAM=y", sdk)
                p.system.flash_size_mb, p.system.psram_mode, p.system.psram_size_mb = 8, PsramMode.QUAD, -1
                path = Path(temp) / "board.esp32mx"
                save_project(p, path)
                reopened = load_project(path)
                sync_hardware_variant(reopened, self.db)
                self.assertEqual(reopened.system, p.system)
                result = self.codegen.generate_to_dir(reopened, Path(temp) / "idf")
                self.assertFalse(result.warnings)
                config = (Path(temp) / "idf/sdkconfig.defaults").read_text(encoding="utf-8")
                self.assertIn("CONFIG_SPIRAM_MODE_QUAD=y", config)
                self.assertNotIn("CONFIG_SPIRAM_MODE_OCT", config)

    def test_quad_psram_pad_respects_selected_physical_variant(self):
        # Both bare HR2/HR8 packages and fitted WROOM variants use SPICS1
        # regardless of software configuration. The C5 N4 is flash-only.
        for target, gpio in (("esp32c5", 15), ("esp32c61", 14)):
            bare = self.bare(target)
            module = create_default_project(self.db, TargetType.MODULE, target, target + "_wroom1", "N8R2")
            for p in (bare, module):
                with self.subTest(target=target, kind=p.hardware.target_type):
                    p.system.psram_mode, p.system.psram_size_mb = PsramMode.NONE, 0
                    self.router.assign_signal(p, gpio, "GPIO_OUTPUT")  # simulate an imported assignment
                    findings = self.drc.run_checks(p)
                    self.assertTrue(any(d.code == "PIN_QUAD_PSRAM_RESERVED" and d.gpio == gpio for d in findings))
                    views = [pin for pin in self.router.build_resolved_pin_views(p) if pin.gpio == gpio]
                    if self.db.is_gpio_exposed(p.hardware, gpio):
                        self.assertTrue(views)
                        self.assertTrue(all(pin.is_reserved and "Quad" in pin.reserved_reason for pin in views))
                    else:
                        self.assertEqual(views, [])  # no module pad should display an unexposed GPIO
        n4 = create_default_project(self.db, TargetType.MODULE, "esp32c5", "esp32c5_wroom1", "N4")
        self.router.assign_signal(n4, 15, "GPIO_OUTPUT")
        self.assertFalse(any(d.gpio == 15 for d in self.drc.run_checks(n4)))
        n4.system.psram_mode, n4.system.psram_size_mb = PsramMode.QUAD, 2
        self.assertIn("PSRAM_VARIANT_NOT_FITTED", {d.code for d in self.drc.run_checks(n4)})

    def test_ledc_native_resolution_and_strict_upper_bound(self):
        for target in ("esp32c5", "esp32c61"):
            with self.subTest(target=target):
                p = self.bare(target)
                # 50 Hz x 2**20 fits the 80 MHz PLL divider source.
                self.router.assign_signal(p, 2, "LEDC_CH0")
                cfg = p.peripherals.ledc["LEDC_CH0"]
                cfg.clk_cfg, cfg.frequency_hz, cfg.duty_resolution_bits = "LEDC_USE_PLL_DIV_CLK", 50, 20
                result = self.codegen.preview(p)
                source = next(f.content for f in result.files if f.rel_path == "main/esp32mx_periph.c")
                self.assertIn(".duty_resolution = LEDC_TIMER_20_BIT", source)
                self.assertIn(".clk_cfg = LEDC_USE_PLL_DIV_CLK", source)
                cfg.duty_resolution_bits = 21
                with self.assertRaisesRegex(ValueError, "1..20"):
                    self.codegen.preview(p)

    def test_c61_rejects_absent_controllers_without_claiming_classic_can(self):
        p = self.bare("esp32c61")
        p.peripherals.twai["TWAI0"] = TwaiConfig(enabled=True, enable_fd=True)
        p.peripherals.rmt["RMT_CH0"] = RmtChannelConfig(enabled=True, with_dma=True)
        findings = self.drc.run_checks(p)
        self.assertEqual({(d.peripheral, d.code) for d in findings},
                         {("TWAI0", "PERIPH_INSTANCE_UNSUPPORTED"), ("RMT_CH0", "PERIPH_INSTANCE_UNSUPPORTED")})
        result = self.codegen.preview(p)
        for component in ("esp_driver_twai", "esp_driver_rmt"):
            self.assertNotIn(component, result.required_idf_components)


if __name__ == "__main__":
    unittest.main()
