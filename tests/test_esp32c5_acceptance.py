"""Offline acceptance for the public ESP32-C5-WROOM-1-N16R8 dual CAN FD example."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from esp32cubemx.codegen.generator import IdfV61CodeGenerator
from esp32cubemx.core.contracts import DiagnosticSeverity, PsramMode, RoutingType
from esp32cubemx.core.drc import DRCEngine
from esp32cubemx.core.hardware_db import HardwareDB
from esp32cubemx.core.project_model import load_project, save_project, sync_hardware_variant
from esp32cubemx.core.router import SignalRouter

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/esp32c5/c5_dual_twai_fd.esp32mx"
# Module solder pad, logical GPIO, signal (C5-WROOM-1 datasheet, Table 3-1).
PADS = ((8, 6, "TWAI0_TX"), (10, 8, "TWAI0_RX"), (11, 9, "TWAI1_TX"), (12, 10, "TWAI1_RX"))


class TestC5Acceptance(unittest.TestCase):
    def setUp(self):
        self.db = HardwareDB()
        self.router = SignalRouter(self.db)
        self.drc = DRCEngine(self.db, self.router)
        self.project = load_project(EXAMPLE)
        sync_hardware_variant(self.project, self.db)

    def test_example_matches_real_module_and_routes_cleanly(self):
        p = self.project
        self.assertEqual((p.hardware.chip_id, p.hardware.module_id, p.hardware.variant_id),
                         ("esp32c5", "esp32c5_wroom1", "N16R8"))
        self.assertEqual((p.system.flash_size_mb, p.system.psram_mode, p.system.psram_size_mb),
                         (16, PsramMode.QUAD, 8))
        expected_signals = {gpio: signal for _, gpio, signal in PADS}
        self.assertEqual({gpio: assignment.signal_id for gpio, assignment in p.pins.items()}, expected_signals)
        views = {v.pin_number: v for v in self.router.build_resolved_pin_views(p)}
        for pad, gpio, signal in PADS:
            self.assertEqual((views[pad].gpio, views[pad].assigned_signal, views[pad].routing),
                             (gpio, signal, RoutingType.GPIO_MATRIX))
        self.assertEqual([d for d in self.drc.run_checks(p) if d.severity != DiagnosticSeverity.INFO], [])

    def test_module_psram_cs_is_variant_specific_and_usb_console_is_protected(self):
        p = self.project
        # Pin 19 (GPIO15) is a user pad only on N4; R2/R8 variants use it for PSRAM CS.
        self.router.assign_signal(p, 15, "GPIO_OUTPUT")
        errors = {d.gpio for d in self.drc.run_checks(p) if d.severity == DiagnosticSeverity.ERROR}
        self.assertIn(15, errors)
        p.hardware.variant_id = "N4"
        sync_hardware_variant(p, self.db)
        self.assertEqual((p.system.psram_mode, p.system.psram_size_mb), (PsramMode.NONE, 0))
        self.assertFalse(any(d.gpio == 15 and d.severity == DiagnosticSeverity.ERROR
                             for d in self.drc.run_checks(p)))
        for gpio in (13, 14):
            self.router.assign_signal(p, gpio, "GPIO_OUTPUT")
        warnings = {d.gpio for d in self.drc.run_checks(p) if d.code == "USB_JTAG_OVERRIDE"}
        self.assertEqual(warnings, {13, 14})

    def test_round_trip_exports_both_fd_nodes_and_memory_defaults(self):
        with TemporaryDirectory() as temp:
            file = Path(temp) / "reopened.esp32mx"
            save_project(self.project, file)
            reopened = load_project(file)
            self.assertEqual(self.project, reopened)
            out = Path(temp) / "build-input"
            result = IdfV61CodeGenerator(self.db, self.router).generate_to_dir(reopened, out)
            self.assertEqual(result.warnings, [])
            self.assertIn("esp_driver_twai", result.required_idf_components)
            self.assertIn('set(IDF_TARGET "esp32c5")', (out / "CMakeLists.txt").read_text(encoding="utf-8"))
            src = (out / "main/esp32mx_periph.c").read_text(encoding="utf-8")
            for idx, tx, rx in ((0, 6, 8), (1, 9, 10)):
                self.assertRegex(src, rf'(?s)\.tx\s*=\s*GPIO_NUM_{tx},\s*\.rx\s*=\s*GPIO_NUM_{rx},'
                                      rf'[^;]*?\.bit_timing\.bitrate\s*=\s*500000\b'
                                      rf'[^;]*?\.data_timing\.bitrate\s*=\s*5000000\b'
                                      rf'[^;]*?;\s*TRY\(twai_new_node_onchip\(&cfg, &g_twai{idx}_node\)\)')
                self.assertIn(f"twai_node_enable(g_twai{idx}_node)", src)
            sdk = (out / "sdkconfig.defaults").read_text(encoding="utf-8").splitlines()
            for line in ('CONFIG_IDF_TARGET="esp32c5"', 'CONFIG_ESPTOOLPY_FLASHSIZE_16MB=y',
                         'CONFIG_SPIRAM=y', 'CONFIG_SPIRAM_MODE_QUAD=y',
                         'CONFIG_ESP_CONSOLE_USB_SERIAL_JTAG=y'):
                self.assertIn(line, sdk)

    def test_desktop_opens_example_and_exports_via_file_menu(self):
        # Exercise the same File > Open / Generate handlers users operate, without native dialogs.
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
        from esp32cubemx.ui.main_window import MainWindow
        app = QApplication.instance() or QApplication([])
        window = MainWindow(start_empty=True)
        try:
            with TemporaryDirectory() as temp, \
                    patch.object(QFileDialog, "getOpenFileName", return_value=(str(EXAMPLE), "")), \
                    patch.object(QFileDialog, "getExistingDirectory", return_value=temp), \
                    patch.object(QMessageBox, "warning") as warning, \
                    patch.object(QMessageBox, "information") as info:
                menu_actions = window.menuBar().actions()  # Keep the parent QAction alive on PySide6 6.10.
                file_menu = menu_actions[0].menu()
                actions = file_menu.actions()
                next(a for a in actions if "打开工程" in a.text()).trigger()
                app.processEvents()
                self.assertIsNotNone(window.project)
                self.assertEqual(window.project.hardware.variant_id, "N16R8")
                self.assertIn("c5_dual_twai_fd", window.windowTitle())
                next(a for a in actions if "生成代码" in a.text()).trigger()
                app.processEvents()
                warning.assert_not_called()
                info.assert_called_once()
                self.assertTrue((Path(temp) / "main/esp32mx_periph.c").is_file())
        finally:
            window.close()


if __name__ == "__main__":
    unittest.main()
