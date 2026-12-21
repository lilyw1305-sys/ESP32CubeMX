"""Exercise the same public, headless tool interface used by MCP and both UIs."""
import json
from pathlib import Path

import pytest

from esp32cubemx.ai.tools import ToolSession, tool_schemas
from esp32cubemx.core.contracts import PinAssignment, ProjectConfig
from esp32cubemx.core.hardware_db import HardwareDB
from esp32cubemx.core.project_model import create_default_project, load_project


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def db():
    return HardwareDB()


@pytest.fixture
def session(db):
    return ToolSession(create_default_project(db), db)


def invoke(session, name, **args):
    result = session.call(name, args)
    json.dumps(result, ensure_ascii=False, allow_nan=False)
    assert result["ok"], result
    return result


def rejected(session, name, code=None, **args):
    before = session.draft.model_dump()
    result = session.call(name, args)
    json.dumps(result, allow_nan=False)
    assert result["ok"] is False
    assert result["error"]["message"]
    if code:
        assert result["error"]["code"] == code
    assert session.draft.model_dump() == before
    return result["error"]


def test_registry_is_fresh_and_closed(session):
    expected = {"get_project_summary", "list_peripheral_instances", "find_pins_for_signal", "get_gpio_info",
                "run_drc", "assign_signal", "clear_pin", "configure_peripheral", "set_system"}
    defs = tool_schemas()
    assert len(defs) == 9 and {x["function"]["name"] for x in defs} == expected
    assert all(x["type"] == "function" and x["function"]["parameters"]["additionalProperties"] is False
               for x in defs)
    defs[0]["function"]["parameters"]["properties"]["hidden"] = True
    assert "hidden" not in tool_schemas()[0]["function"]["parameters"]["properties"]
    rejected(session, "__class__", "unknown_tool")
    rejected(session, "assign_signal", "invalid_arguments", gpio=2)
    rejected(session, "get_project_summary", "invalid_arguments", extra=5)
    rejected(session, "assign_signal", "invalid_type", gpio=True, signal_id="GPIO_OUTPUT")
    rejected(session, "assign_signal", "invalid_arguments", gpio=2, signal_id="GPIO_OUTPUT", label="a\nb")
    assert not session.call("run_drc", None)["ok"]


def test_read_only_advertises_routes_flags_and_current_state(session):
    invoke(session, "assign_signal", gpio=17, signal_id="UART1_TX")
    session.draft.pins[17].locked = True
    before = session.draft.model_dump()
    result = invoke(session, "find_pins_for_signal", signal_id="UART1_TX")["candidates"]
    mux = next(item for item in result["io_mux"] if item["gpio"] == 17)
    assert mux["locked"] and mux["occupied"] and mux["signal_id"] == "UART1_TX" and mux["exposed"]
    assert any(pin["strapping"] for pin in result["gpio_matrix"])
    assert any(pin["reserved"] and pin["reserved_reason"] for pin in result["gpio_matrix"])
    assert any(not pin["exposed"] for pin in result["gpio_matrix"])
    assert [p["gpio"] for p in invoke(session, "find_pins_for_signal", signal_id="ADC1_CH0")["candidates"]["analog_fixed"]] == [1]
    assert invoke(session, "find_pins_for_signal", signal_id="GPIO_OUTPUT")["candidates"]["gpio_direct"]
    assert invoke(session, "get_gpio_info", gpio=1)["signals"]["analog_fixed"] == ["ADC1_CH0", "TOUCH1"]
    assert invoke(session, "list_peripheral_instances")["instances"]["uart"] == ["UART0", "UART1", "UART2"]
    assert invoke(session, "list_peripheral_instances", group="uart", instance="UART1")["settings"]["enabled"]
    assert invoke(session, "get_project_summary")["summary"]["enabled_peripherals"]["uart"] == ["UART1"]
    assert invoke(session, "run_drc")["counts"]["error"] == 0
    assert session.draft.model_dump() == before


def test_pin_reassignment_moves_only_unlocked_exclusive_signals(session):
    original = session.draft.model_copy(deep=True)
    s = ToolSession(original, session.hw_db)
    invoke(s, "assign_signal", gpio=17, signal_id="UART1_TX", label="GPS_TX")
    invoke(s, "assign_signal", gpio=21, signal_id="GPIO_OUTPUT")
    invoke(s, "assign_signal", gpio=21, signal_id="UART1_TX", label="GPS_TX")
    assert set(s.draft.pins) == {21}
    assert s.draft.pins[21].user_label == "GPS_TX"
    s.draft.pins[21].locked = True
    rejected(s, "assign_signal", "pin_locked", gpio=18, signal_id="UART1_TX")
    rejected(s, "assign_signal", "pin_locked", gpio=21, signal_id="GPIO_INPUT")
    rejected(s, "clear_pin", "pin_locked", gpio=21)
    s.draft.pins[21].locked = False
    assert invoke(s, "clear_pin", gpio=21)["cleared"] and not s.draft.pins
    assert not invoke(s, "clear_pin", gpio=21)["cleared"]
    for pin in (17, 18):
        invoke(s, "assign_signal", gpio=pin, signal_id="GPIO_OUTPUT")
    assert set(s.draft.pins) == {17, 18}
    assert not original.pins and not original.peripherals.uart["UART1"].enabled


@pytest.mark.parametrize(("name", "args", "code"), [
    ("get_gpio_info", {"gpio": 999}, "invalid_gpio"),
    ("clear_pin", {"gpio": -1}, "invalid_gpio"),
    ("assign_signal", {"gpio": 17, "signal_id": "UART999_TX"}, "invalid_signal"),
    ("find_pins_for_signal", {"signal_id": "ADC9_CH80"}, "invalid_signal"),
    ("assign_signal", {"gpio": 2, "signal_id": "ADC1_CH0"}, "invalid_route"),
    ("assign_signal", {"gpio": 2, "signal_id": "USB_DP"}, "invalid_route"),
    ("list_peripheral_instances", {"instance": "UART0"}, "invalid_arguments"),
    ("list_peripheral_instances", {"group": "wifi"}, "unknown_group"),
    ("configure_peripheral", {"group": "uart", "instance": "UART99", "fields": {"enabled": True}}, "unknown_instance"),
    ("configure_peripheral", {"group": "wifi", "instance": "STA", "fields": {"ssid": "new"}}, "unknown_group"),
    ("set_system", {"fields": {"wifi": {"password": "x"}}}, "invalid_fields"),
    ("set_system", {"fields": {"cpu_freq_mhz": True}}, "invalid_type"),
    ("set_system", {"fields": {"freertos_hz": 0}}, "out_of_range"),
    ("set_system", {"fields": {"cpu_freq_mhz": 999}}, "invalid_choice"),
    ("set_system", {"fields": {"psram_mode": "none", "psram_size_mb": 8}}, "out_of_range"),
])
def test_bad_argument_or_unsupported_edit(session, name, args, code):
    rejected(session, name, code, **args)


def test_locked_or_reserved_pin_not_routed(session):
    rejected(session, "assign_signal", gpio=35, signal_id="UART1_TX")
    rejected(session, "assign_signal", gpio=26, signal_id="GPIO_OUTPUT")


@pytest.mark.parametrize(("group", "instance", "fields"), [
    ("uart", "UART1", {"baud_rate": 0}), ("uart", "UART1", {"enabled": "False"}),
    ("uart", "UART1", {"enabled": True, "baud_rate": 9600, "password": "private"}),
    ("uart", "UART1", {"rx_buffer_size": 128}), ("uart", "UART1", {"tx_buffer_size": 8}),
    ("i2c", "I2C0", {"clk_speed_hz": 99_000_000}),
    ("ledc", "LEDC_CH0", {"duty_percent": float("nan")}),
    ("ledc", "LEDC_CH0", {"duty_percent": 100.1}), ("ledc", "LEDC_CH0", {"duty_resolution_bits": 15}),
    ("twai", "TWAI0", {"enable_fd": True}), ("twai", "TWAI0", {"bitrate": -10}),
    ("twai", "TWAI0", {"tx_queue_depth": 0}), ("mcpwm", "MCPWM0", {"duty_ticks": 21, "period_ticks": 20}),
    ("rmt", "RMT_CH0", {"mem_block_symbols": 49}), ("i2s", "I2S0", {"slot_mode": "FREE_FORM"}),
])
def test_rejects_invalid_fields_without_partial_changes(session, group, instance, fields):
    rejected(session, "configure_peripheral", group=group, instance=instance, fields=fields)


def test_system_and_nondefault_instance_setting_only_patch_requested_fields(session):
    original = session.draft.model_copy(deep=True)
    s = ToolSession(original, session.hw_db)
    invoke(s, "set_system", fields={"freertos_hz": 250, "console_channel": "none", "log_default_level": "DEBUG"})
    assert s.draft.system.freertos_hz == 250 and s.draft.system.console_channel == "none"
    assert original.system.freertos_hz == 1000 and original.system.console_channel == "uart0"
    a = invoke(s, "configure_peripheral", group="twai", instance="TWAI0",
               fields={"enabled": True, "enable_listen_only": True, "tx_queue_depth": 0})
    assert a["settings"]["bitrate"] == 500_000
    assert s.draft.peripherals.twai["TWAI0"].tx_queue_depth == 0 and not original.peripherals.twai["TWAI0"].enabled


def test_sparse_target_defaults_are_read_without_backfill(db):
    original = ProjectConfig.model_validate({"hardware": {"target_type": "chip", "chip_id": "esp32p4",
                                          "module_id": None, "variant_id": None}})
    s = ToolSession(original, db)
    before = s.draft.model_dump()
    assert invoke(s, "list_peripheral_instances", group="usb_otg", instance="USB_OTG0")["settings"]["speed"] == "HIGH_SPEED"
    assert s.draft.model_dump() == before
    val = invoke(s, "configure_peripheral", group="usb_otg", instance="USB_OTG0", fields={"enabled": True})
    assert val["settings"]["speed"] == "HIGH_SPEED" and not s.draft.peripherals.emac


@pytest.mark.parametrize(("target", "file"), [("esp32c5", "c5_dual_twai_fd"), ("esp32c61", "c61_sensor_hub")])
def test_tools_match_shipped_v02_profiles(db, target, file):
    s = ToolSession(load_project(ROOT / "examples" / target / (file + ".esp32mx")), db)
    assert invoke(s, "get_project_summary")["summary"]["hardware"]["chip_id"] == target
    assert invoke(s, "run_drc")["counts"]["error"] == 0
    if target == "esp32c61":
        assert invoke(s, "list_peripheral_instances", group="twai")["instances"]["twai"] == []
        rejected(s, "configure_peripheral", "unknown_instance", group="twai", instance="TWAI0", fields={"enabled": True})
    else:
        for name in ("TWAI0", "TWAI1"):
            invoke(s, "configure_peripheral", group="twai", instance=name,
                   fields={"enable_fd": True, "bitrate": 500_000, "data_bitrate": 5_000_000})
        assert invoke(s, "run_drc")["counts"]["error"] == 0


def test_drc_keeps_real_diagnostics(session):
    # Simulate an already-invalid imported project and use the tools to repair it.
    session.draft.pins[26] = PinAssignment(gpio=26, signal_id="GPIO_OUTPUT")
    issues = invoke(session, "run_drc")
    assert issues["counts"]["error"] and any(d["gpio"] == 26 for d in issues["diagnostics"])
    invoke(session, "clear_pin", gpio=26)
    assert invoke(session, "run_drc")["counts"]["error"] == 0


def test_query_schema_matches_target_caps_and_preserves_edit_provenance(session):
    group, name = "uart", "UART1"
    ctx = invoke(session, "list_peripheral_instances", group=group, instance=name)
    assert ctx["field_schema"]["baud_rate"] == {"type": "integer", "minimum": 1, "maximum": 5_000_000}
    assert ctx["field_schema"]["parity"]["enum"]
    before = session.draft.peripherals.uart[name].model_fields_set.copy()
    invoke(session, "configure_peripheral", group=group, instance=name, fields={"baud_rate": 9600})
    assert session.draft.peripherals.uart[name].model_fields_set == before | {"baud_rate"}
    twai = invoke(session, "list_peripheral_instances", group="twai", instance="TWAI0")
    assert twai["field_schema"]["data_bitrate"]["readOnly"]
    rejected(session, "configure_peripheral", "unsupported_field", group="twai", instance="TWAI0",
             fields={"data_bitrate": 5_000_000})
