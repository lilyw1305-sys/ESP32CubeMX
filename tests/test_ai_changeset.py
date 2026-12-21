import json

from esp32cubemx.ai.changeset import build_changeset
from esp32cubemx.core.contracts import Diagnostic, DiagnosticSeverity, PullMode, RoutingType
from esp32cubemx.core.hardware_db import HardwareDB
from esp32cubemx.core.project_model import create_default_project
from esp32cubemx.core.router import SignalRouter


def test_diff_pin_replace_remove_add_labels_and_peripheral_system_fields():
    db = HardwareDB()
    route = SignalRouter(db)
    base = create_default_project(db, chip_id="esp32c61", module_id="esp32c61_wroom1", variant_id="N8R2")
    route.assign_signal(base, 11, "UART0_TX", "GPS_TX")
    route.assign_signal(base, 23, "UART2_RX", "OLD_RX")
    route.assign_signal(base, 24, "GPIO_OUTPUT", "UNCHANGED")
    draft = base.model_copy(deep=True)
    route.clear_pin(draft, 23)
    route.assign_signal(draft, 25, "UART2_RX", "GPS_RX")
    route.set_user_label(draft, 11, "NEW_TX")
    draft.pins[24].pull = PullMode.PULL_UP
    draft.peripherals.uart["UART2"].baud_rate = 9600
    draft.system.freertos_hz = 100
    draft.wifi.ssid = "must-not-be-in-diff"
    draft.wifi.ap_password = "must-not-be-in-diff-either"
    changes = build_changeset(base, draft, db)
    assert [(c.gpio, c.kind) for c in changes.pins] == [(11, "changed"), (23, "removed"), (24, "changed"), (25, "added")]
    assert changes.pins[0].before.routing == changes.pins[0].after.routing == RoutingType.IO_MUX
    assert changes.pins[-1].after.routing == RoutingType.GPIO_MATRIX
    assert changes.system[0].path == ("system", "freertos_hz")
    assert changes.peripherals[0].path == ("peripherals", "uart", "UART2", "baud_rate")
    text = changes.render_text()
    assert "UART0_TX (GPS_TX) [IO_MUX] → UART0_TX (NEW_TX) [IO_MUX]" in text
    assert "− GPIO23" in text and "+ GPIO25" in text
    assert "GPIO24.pull none → pull_up" in text and "~ UART2.baud_rate 115200 → 9600" in text
    serialized = json.dumps(changes.to_dict(), ensure_ascii=False)
    assert "must-not-be-in-diff" not in serialized and "must-not-be-in-diff" not in text


def test_diagnostics_distinguish_equal_totals_relocation_duplicates_and_info():
    db = HardwareDB()
    proj = create_default_project(db)

    def finding(severity, pin, message):
        return Diagnostic(code="RULE", severity=severity, gpio=pin, message=message)

    a = finding(DiagnosticSeverity.ERROR, 1, "A")
    b = finding(DiagnosticSeverity.ERROR, 2, "B")
    c = finding(DiagnosticSeverity.WARNING, None, "C")
    info = finding(DiagnosticSeverity.INFO, None, "仅提示")
    changes = build_changeset(proj, proj, db, before_drc=[a, c, info], after_drc=[b, c, c])
    assert changes.drc.before == {"error": 1, "warning": 1} and changes.drc.after == {"error": 1, "warning": 2}
    assert changes.new_errors == [b] and changes.drc.added == [b, c] and changes.drc.resolved == [a]
    assert "错误 1 (0)，警告 2 (+1)" in changes.render_text() and not changes.has_changes
    resolved = build_changeset(proj, proj, db, before_drc=[b], after_drc=[])
    assert "错误 0 (−1)" in resolved.render_text() and not resolved.new_errors
