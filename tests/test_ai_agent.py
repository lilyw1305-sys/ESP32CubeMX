"""Offline, end-to-end model replays against the real tool router/project/DRC."""
from copy import deepcopy
import json
from threading import Event

import pytest

from esp32cubemx.ai.agent import run_agent
from esp32cubemx.ai.llm_client import LLMError
from esp32cubemx.core.hardware_db import HardwareDB
from esp32cubemx.core.project_model import create_default_project


class FakeLLM:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []

    def complete(self, messages, tools, *, cancel=None):
        self.requests.append(deepcopy(messages))
        assert all(t["type"] == "function" for t in tools)
        reply = self.replies.pop(0)
        if callable(reply):
            return reply()
        if isinstance(reply, str):
            return {"role": "assistant", "content": reply}
        return {"role": "assistant", "content": None, "tool_calls": [
            {"type": "function", "id": f"call_{len(self.requests)}_{i}",
             "function": {"name": name, "arguments": args if isinstance(args, str) else json.dumps(args)}}
            for i, (name, args) in enumerate(reply)
        ]}


@pytest.fixture(scope="module")
def db():
    return HardwareDB()


def project(db, chip):
    return create_default_project(db, chip_id=chip, module_id=f"{chip}_wroom1",
                                  variant_id="N8R2" if chip == "esp32c61" else "N16R8")


def assign(gpio, signal, label):
    return "assign_signal", {"gpio": gpio, "signal_id": signal, "label": label}


def configure(group, instance, **fields):
    return "configure_peripheral", {"group": group, "instance": instance, "fields": fields}


def test_c61_sensor_hub_from_nothing(db):
    p = project(db, "esp32c61")
    before = p.model_dump(mode="json")
    fake = FakeLLM(
        [("get_project_summary", {}), ("find_pins_for_signal", {"signal_id": "ADC1_CH0"})],
        [assign(g, s, l) for g, s, l in (
            (1, "ADC1_CH0", "SENSE"), (22, "UART2_TX", "SENSOR_TX"), (23, "UART2_RX", "SENSOR_RX"),
            (24, "LEDC_CH0", "STATUS_PWM"), (25, "I2C0_SDA", "SENSOR_SDA"), (26, "I2C0_SCL", "SENSOR_SCL"),
        )],
        [configure("uart", "UART2", baud_rate=9600),
         configure("ledc", "LEDC_CH0", frequency_hz=1000, duty_percent=25.0),
         configure("adc", "ADC1", mode="oneshot"), ("run_drc", {})], "传感器节点草稿已就绪。",
    )
    result = run_agent(p, "设计 C61 传感器节点", fake, hw_db=db)
    assert result.status == "completed" and result.can_apply
    assert result.changeset.drc.after["error"] == 0 and len(result.draft.pins) == 6
    assert result.draft.peripherals.uart["UART2"].baud_rate == 9600
    assert result.draft.peripherals.ledc["LEDC_CH0"].frequency_hz == 1000
    assert all(getattr(result.draft.peripherals, group)[name].enabled for group, name in
               (("uart", "UART2"), ("ledc", "LEDC_CH0"), ("adc", "ADC1"), ("i2c", "I2C0")))
    assert p.model_dump(mode="json") == before and not fake.replies
    assert all(json.loads(m["content"])["ok"] for m in fake.requests[-1] if m["role"] == "tool")


def test_c5_dual_twai_fd(db):
    p = project(db, "esp32c5")
    fake = FakeLLM(
        [assign(6, "TWAI0_TX", "CAN_A_TX"), assign(8, "TWAI0_RX", "CAN_A_RX"),
         assign(9, "TWAI1_TX", "CAN_B_TX"), assign(10, "TWAI1_RX", "CAN_B_RX")],
        [configure("twai", f"TWAI{n}", enabled=True, enable_fd=True,
                   bitrate=500_000, data_bitrate=5_000_000) for n in range(2)],
        "双路 CAN FD 草稿已就绪。",
    )
    result = run_agent(p, "配置 C5 双路 CAN FD", fake, hw_db=db)
    assert result.status == "completed" and result.can_apply
    assert result.changeset.drc.after["error"] == 0
    assert {k for k, v in result.draft.peripherals.twai.items() if v.enabled and v.enable_fd} == {"TWAI0", "TWAI1"}
    assert all(v.data_bitrate == 5_000_000 for v in result.draft.peripherals.twai.values())
    assert result.draft.pins[6].signal_id == "TWAI0_TX" and result.draft.pins[10].signal_id == "TWAI1_RX"
    assert p.pins == {}


def test_final_drc_independent_of_model_and_one_repair(db):
    p = project(db, "esp32s3")
    conflicts = [configure("rmt", f"RMT_CH{i}", enabled=True, direction="tx", with_dma=True) for i in (0, 1)]
    repair = [configure("rmt", "RMT_CH1", with_dma=False)]
    fake = FakeLLM(conflicts, "完成。", repair)
    result = run_agent(p, "配置两个 RMT TX", fake, hw_db=db)
    assert len(fake.requests) == 3 and result.can_apply and result.status == "completed"
    assert "RMT_DMA_DIRECTION_LIMIT" in fake.requests[-1][-1]["content"]
    assert result.changeset.drc.after["error"] == 0
    assert result.draft.peripherals.rmt["RMT_CH0"].with_dma and not result.draft.peripherals.rmt["RMT_CH1"].with_dma
    fake = FakeLLM(conflicts, "完成。", "我认为没有问题。")
    failed = run_agent(p, "启用冲突配置", fake, hw_db=db)
    assert failed.status == "drc_failed" and not failed.can_apply
    assert [d.code for d in failed.changeset.new_errors] == ["RMT_DMA_DIRECTION_LIMIT"]
    # A new turn must not treat the previous invalid draft as a fresh clean baseline.
    follow = run_agent(p, "请继续", FakeLLM("没改。", repair), draft=failed.draft, history=failed.history, hw_db=db)
    assert follow.can_apply and follow.changeset.drc.before["error"] == 0 and not follow.changeset.new_errors
    assert follow.draft.peripherals.rmt["RMT_CH0"].with_dma and not p.peripherals.rmt["RMT_CH0"].with_dma


def test_preexisting_error_does_not_trigger_a_new_repair(db):
    p = project(db, "esp32s3")
    for i in (0, 1):
        cfg = p.peripherals.rmt[f"RMT_CH{i}"]
        cfg.enabled, cfg.with_dma = True, True
    result = run_agent(p, "查看当前配置", FakeLLM("这份工程有既有错误。"), hw_db=db)
    assert result.status == "completed" and result.rounds == 1
    assert result.changeset.drc.before["error"] == result.changeset.drc.after["error"] == 1
    assert not result.can_apply and not result.changeset.has_changes and not result.changeset.new_errors


def test_round_limit_never_applies_partially_finished_plan(db):
    p = project(db, "esp32c61")
    fake = FakeLLM([assign(22, "UART2_TX", "TX")], *([[("get_project_summary", {})]] * 11))
    result = run_agent(p, "重复任务", fake, hw_db=db, max_rounds=999)
    assert len(fake.requests) == result.rounds == 12 and result.status == "round_limit"
    assert result.changeset.has_changes and not result.can_apply and p.pins == {}


def test_multi_turn_original_diff_and_cancellation_after_tool(db):
    p = project(db, "esp32c61")
    first = run_agent(p, "加串口", FakeLLM([assign(22, "UART2_TX", "TX")], "已添加 TX。"), hw_db=db)
    second = run_agent(p, "补上 RX", FakeLLM([assign(23, "UART2_RX", "RX")], "已添加 RX。"),
                       draft=first.draft, history=first.history, hw_db=db)
    assert [x.gpio for x in second.changeset.pins] == [22, 23]
    assert 23 not in first.draft.pins and not p.pins
    assert [m["role"] for m in second.history] == ["user", "assistant"] * 2
    stop = Event()

    def cancelled_while_requesting():
        stop.set()
        return {"role": "assistant", "content": "这条回复不该被采纳。"}

    third = run_agent(p, "再改一下", FakeLLM([assign(24, "LEDC_CH0", "PWM")], cancelled_while_requesting),
                      draft=second.draft, history=second.history, hw_db=db, cancel=stop)
    assert third.status == "cancelled" and not third.can_apply
    assert third.history == second.history and third.draft == second.draft and 24 not in third.draft.pins
    pre = run_agent(p, "已停止", FakeLLM(), hw_db=db, cancel=stop)
    assert pre.status == "cancelled" and pre.rounds == 0 and not pre.changeset.has_changes


def test_invalid_tool_args_are_structured_and_transport_fails_closed(db):
    p = project(db, "esp32c61")
    fake = FakeLLM([("assign_signal", "{broken")], "参数写错了。")
    result = run_agent(p, "检查", fake, hw_db=db)
    data = json.loads(fake.requests[-1][-1]["content"])
    assert not data["ok"] and data["error"]["code"] == "invalid_arguments"
    assert not result.can_apply and not result.changeset.has_changes

    def fail():
        raise LLMError("network")

    with pytest.raises(LLMError, match=".+"):
        run_agent(p, "网络中断", FakeLLM([assign(22, "UART2_TX", "TX")], fail), hw_db=db)
    assert p.pins == {}


def test_outbound_history_context_prompt_and_rejected_args_are_scrubbed(db):
    p = project(db, "esp32c61")
    secrets = ["private-sta-ssid", "private-sta-key", "private-ap-ssid", "private-ap-key"]
    p.wifi.ssid, p.wifi.password, p.wifi.ap_ssid, p.wifi.ap_password = secrets
    fake = FakeLLM([("set_system", {"fields": {"password": secrets[1]}}), ("get_project_summary", {})],
                   "设置不受支持。")
    result = run_agent(p, f"看看 {secrets[0]}，{secrets[3]}", fake, hw_db=db,
                       history=[{"role": "user", "content": secrets[2]}])
    assert result.draft.wifi == p.wifi and not result.changeset.has_changes
    transmitted = json.dumps([fake.requests, result.history], ensure_ascii=False)
    assert all(s not in transmitted for s in secrets)


def test_max_rounds_allows_only_one_confirmed_repair_before_safe_stop(db):
    p = project(db, "esp32s3")
    conflicts = [configure("rmt", f"RMT_CH{i}", enabled=True, with_dma=True) for i in (0, 1)]
    fake = FakeLLM(conflicts, [configure("rmt", "RMT_CH1", with_dma=False)])
    result = run_agent(p, "任务太长，尚未确认", fake, hw_db=db, max_rounds=1)
    assert result.rounds == 2 and not result.changeset.new_errors
    assert result.status == "round_limit" and not result.can_apply and not p.peripherals.rmt["RMT_CH0"].enabled


def test_provider_tool_arguments_preserved_verbatim_for_continuation(db):
    p = project(db, "esp32c61")
    original = '{"signal_id":"ADC1_CH0"}'
    fake = FakeLLM([("find_pins_for_signal", original)], "GPIO1。")
    result = run_agent(p, "ADC 用哪个引脚？", fake, hw_db=db)
    msg = next(m for m in fake.requests[-1] if m["role"] == "assistant")
    assert msg["tool_calls"][0]["function"]["arguments"] == original
    assert result.status == "completed" and not result.changeset.has_changes
