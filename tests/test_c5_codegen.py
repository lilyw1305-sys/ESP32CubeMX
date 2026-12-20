"""Behavior of ESP32-C5 peripheral generation. No connected hardware is required."""
import unittest

from esp32cubemx.codegen.generator import IdfV61CodeGenerator
from esp32cubemx.core.contracts import PsramMode, TwaiConfig
from esp32cubemx.core.drc import DRCEngine
from esp32cubemx.core.hardware_db import HardwareDB
from esp32cubemx.core.project_model import create_default_project
from esp32cubemx.core.router import SignalRouter


class C5GenerationTests(unittest.TestCase):
    def setUp(self):
        self.db = HardwareDB()
        self.project = create_default_project(self.db, chip_id="esp32c5", module_id="esp32c5_wroom1",
                                              variant_id="N16R8", project_name="c5_regression")
        self.router = SignalRouter(self.db)
        self.gen = IdfV61CodeGenerator(self.db, self.router)
        self.drc = DRCEngine(self.db, self.router)

    def assign(self, pairs):
        for pin, signal in pairs:
            self.router.assign_signal(self.project, pin, signal)

    def preview(self):
        return {f.rel_path: f.content for f in self.gen.preview(self.project).files}

    def test_two_independent_can_fd_handles_and_timings(self):
        self.assign(((8, "TWAI0_TX"), (9, "TWAI0_RX"), (23, "TWAI1_TX"), (24, "TWAI1_RX")))
        for i, rate in enumerate((2_000_000, 5_000_000)):
            cfg = self.project.peripherals.twai[f"TWAI{i}"]
            cfg.enable_fd = True
            cfg.data_bitrate = rate
        files = self.preview()
        c = files["main/esp32mx_periph.c"]
        for i, (tx, rx, rate) in enumerate(((8, 9, 2_000_000), (23, 24, 5_000_000))):
            alloc = f"twai_new_node_onchip(&cfg, &g_twai{i}_node)"
            block = c[:c.index(alloc)].rsplit("twai_onchip_node_config_t cfg =", 1)[1]
            self.assertIn(f".tx = GPIO_NUM_{tx}, .rx = GPIO_NUM_{rx}", block)
            self.assertIn(f".data_timing.bitrate = {rate}", block)
            self.assertIn(".bit_timing.bitrate = 500000", block)
            self.assertIn(f"twai_node_enable(g_twai{i}_node)", c)
        self.assertIn("esp_driver_twai", files["main/CMakeLists.txt"])

    def test_listen_only_rx_without_tx(self):
        self.assign(((24, "TWAI1_RX"),))
        cfg = self.project.peripherals.twai["TWAI1"]
        cfg.enable_listen_only, cfg.tx_queue_depth = True, 0
        c = self.preview()["main/esp32mx_periph.c"]
        self.assertIn(".tx = GPIO_NUM_NC, .rx = GPIO_NUM_24", c)
        self.assertIn(".flags.enable_listen_only = 1", c)
        self.assertIn(".tx_queue_depth = 0", c)
        self.assertNotIn(".data_timing.bitrate", c)

    def test_rejects_unsupported_can_and_out_of_range_timings(self):
        self.project.peripherals.twai["TWAI2"] = TwaiConfig(enabled=True)
        checks = self.drc.run_checks(self.project)
        self.assertTrue(any(d.code == "PERIPH_INSTANCE_UNSUPPORTED" and d.peripheral == "TWAI2" for d in checks))
        self.assign(((8, "TWAI0_TX"), (9, "TWAI0_RX")))
        cfg = self.project.peripherals.twai["TWAI0"]
        cfg.enable_fd = True
        limit = self.db.get_chip("esp32c5").periph_caps.twai_max_data_bitrate_hz
        for bad_rate in (cfg.bitrate - 1, limit + 1):
            with self.subTest(bad_rate=bad_rate):
                cfg.data_bitrate = bad_rate
                self.assertIn("TWAI_BITRATE_EXCEEDED", [d.code for d in self.drc.run_checks(self.project)])
                with self.assertRaisesRegex(ValueError, "TWAI0 FD bitrate"):
                    self.gen.preview(self.project)

    def test_rmt_rejects_a_third_one_block_transmitter(self):
        self.assign(((8, "RMT_CH0"), (9, "RMT_CH1")))
        for key in ("RMT_CH0", "RMT_CH1", "RMT_CH2"):
            c = self.project.peripherals.rmt[key]
            c.direction, c.mem_block_symbols = "tx", 48
        self.assertEqual(self.preview()["main/esp32mx_periph.c"].count("rmt_new_tx_channel("), 2)
        self.assign(((23, "RMT_CH2"),))
        with self.assertRaisesRegex(ValueError, "RMT_CH2"):
            self.gen.preview(self.project)

    def test_external_ram_uses_only_supported_quad_symbol(self):
        # Model an old/migrated configuration requesting an impossible C5 bus.
        self.project.system.psram_mode = PsramMode.OCTAL
        result = self.gen.preview(self.project)
        cfg = next(f.content for f in result.files if f.rel_path == "sdkconfig.defaults")
        self.assertIn("CONFIG_SPIRAM_MODE_QUAD=y", cfg)
        self.assertNotIn("CONFIG_SPIRAM_MODE_OCT", cfg)
        self.assertTrue(any("QUAD" in w for w in result.warnings))

    def test_parlio_16_bit_rejected_in_checks_and_generation(self):
        cfg = self.project.peripherals.parlio["PARLIO0"]
        cfg.enabled, cfg.data_width = True, 16
        for mode in ("rx", "tx"):
            with self.subTest(mode=mode):
                cfg.direction = mode
                self.assertIn("PARLIO_WIDTH_NOT_SUPPORTED", [d.code for d in self.drc.run_checks(self.project)])
                with self.assertRaisesRegex(ValueError, "PARLIO.*8"):
                    self.gen.preview(self.project)


if __name__ == "__main__":
    unittest.main()
