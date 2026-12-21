import json
import subprocess
import sys

from esp32cubemx.ai.context import build_system_prompt, project_summary, redact_data, redact_text
from esp32cubemx.ai.tools import ToolSession
from esp32cubemx.core.hardware_db import HardwareDB
from esp32cubemx.core.project_model import create_default_project
from esp32cubemx.core.router import SignalRouter


def test_compact_safe_prompt_and_tools_even_when_labels_repeat_credentials():
    db = HardwareDB()
    project = create_default_project(db)
    secrets = {"ssid": "Station:name!", "password": 'station"pass\\01', "ap_ssid": "AP<name>",
               "ap_password": "AP密钥:4567890"}
    for key, secret in secrets.items():
        setattr(project.wifi, key, secret)
    project.wifi.mode = "APSTA"
    project.meta.project_name = "我的工程 " + secrets["ssid"]
    SignalRouter(db).assign_signal(project, 17, "UART1_TX", "GPS / " + " / ".join(secrets.values()))
    project.pins[17].locked = True
    original = project.model_dump()
    prompt = build_system_prompt(project, db)
    assert len(prompt) < 2400
    assert "中文" in prompt and "esp32s3_wroom1" in prompt and "N16R8" in prompt
    assert "I2C1_SCL" not in prompt and "UART1" in prompt
    s = ToolSession(project, db)
    for tool, args in [
        ("get_project_summary", {}), ("get_gpio_info", {"gpio": 17}),
        ("find_pins_for_signal", {"signal_id": "UART1_TX"}), ("run_drc", {}),
        ("set_system", {"fields": {"wifi_enabled": True, "password": secrets["password"]}}),
        ("configure_peripheral", {"group": "uart", "instance": "UART1", "fields": {"bad_key": secrets["ssid"]}}),
        ("get_gpio_info", {"gpio": secrets["ap_password"]}),
    ]:
        response = json.dumps(s.call(tool, args), ensure_ascii=False)
        for secret in secrets.values():
            assert secret not in prompt and secret not in response
            encoded = json.dumps(secret, ensure_ascii=False)[1:-1]
            assert encoded not in prompt and encoded not in response
    summary = project_summary(project, db)
    assert "wifi" not in summary and summary["pins"][0]["locked"]
    assert all(k not in prompt for k in secrets)
    assert "project_name" not in summary["system"]
    assert project.model_dump() == original and s.draft.model_dump() == original


def test_all_four_credential_edits_rejected_with_no_echo():
    db = HardwareDB()
    s = ToolSession(create_default_project(db), db)
    before = s.draft.model_dump()
    for name in ("ssid", "password", "ap_ssid", "ap_password"):
        for tool, args in (("set_system", {}), ("configure_peripheral", {"group": "uart", "instance": "UART1"})):
            result = s.call(tool, {**args, "fields": {name: "test-sensitive-value"}})
            assert not result["ok"] and "test-sensitive-value" not in str(result)
    assert s.draft.model_dump() == before


def test_free_text_and_structural_redaction():
    db = HardwareDB()
    p = create_default_project(db)
    p.wifi.ssid, p.wifi.password = "1", "my-PASS"
    p.wifi.ap_password = "my-PASS/longer"
    assert redact_text(p, "UART1_TX: 1") == "UART1_TX: ［已隐去］"
    assert redact_text(p, "use my-PASS/longer!") == "use ［已隐去］!"
    safe = redact_data(p, {"ap_ssid": "hide", "data": [{"note": "prefix my-PASS!"}]})
    assert safe == {"data": [{"note": "prefix ［已隐去］!"}]}


def test_core_imports_do_not_load_gui():
    subprocess.run([sys.executable, "-c",
        "import sys; from esp32cubemx.ai.tools import ToolSession;"
        "from esp32cubemx.ai.context import build_system_prompt;"
        "assert not any(k == 'PySide6' or k.startswith('PySide6.') for k in sys.modules)"], check=True)
