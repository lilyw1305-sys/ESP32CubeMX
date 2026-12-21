"""Offline, headless CLI integration tests, including explicit-only AI writes."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from esp32cubemx import cli

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "examples/esp32c61/c61_sensor_hub.esp32mx"


def invoke(capsys, *args):
    status = cli.main([*(str(a) for a in args), "--json"])
    streams = capsys.readouterr()
    assert not streams.err
    return status, json.loads(streams.out)


def new(capsys, path):
    status, result = invoke(capsys, "new", path, "--module", "esp32c61_wroom1",
                            "--variant", "N8R2", "--name", "c61_test")
    assert status == 0 and result["hardware"]["chip_id"] == "esp32c61"
    return path.read_bytes()


def test_headless_workflow(tmp_path, capsys):
    p = tmp_path / "board.esp32mx"
    new(capsys, p)
    assert invoke(capsys, "assign", p, 22, "UART2_TX", "--label", "GPS_TX")[0] == 0
    assert invoke(capsys, "assign", p, 23, "UART2_RX")[0] == 0
    assert invoke(capsys, "set", p, "uart.UART2.baud_rate=9600")[0] == 0
    project = json.loads(p.read_text())
    assert project["pins"]["22"]["user_label"] == "GPS_TX"
    assert project["peripherals"]["uart"]["UART2"]["baud_rate"] == 9600
    assert "GPS_TX" in str(invoke(capsys, "info", p))
    assert "UART2_TX" in str(invoke(capsys, "pins", p, "--gpio", "22"))
    assert invoke(capsys, "pins", p, "--signal", "UART2_TX")[0] == 0
    assert invoke(capsys, "drc", p)[0] == 0
    status, payload = invoke(capsys, "generate", p, "-o", tmp_path / "idf")
    assert status == 0 and "main/main.c" in payload["files"]
    assert (tmp_path / "idf/CMakeLists.txt").is_file()
    assert invoke(capsys, "clear", p, 23)[0] == 0
    assert "23" not in json.loads(p.read_text())["pins"]


def test_new_and_batch_set_are_non_destructive(tmp_path, capsys):
    p = tmp_path / "a.esp32mx"
    original = new(capsys, p)
    assert invoke(capsys, "new", p, "--chip", "esp32s3")[0] == 2
    assert invoke(capsys, "set", p, "uart.UART2.baud_rate=9600", "bad.bad.enabled=true")[0] == 2
    assert invoke(capsys, "assign", p, 22, "MADE_UP_SIGNAL")[0] == 2
    assert p.read_bytes() == original
    q = tmp_path / "bad.esp32mx"
    assert invoke(capsys, "new", q, "--chip", "esp32c5", "--variant", "N4")[0] == 2
    assert not q.exists()


def test_drc_exit_status_and_corrupt_file_no_leak(capsys, tmp_path):
    p = tmp_path / "test.esp32mx"
    obj = json.loads(SAMPLE.read_text())
    obj["peripherals"]["twai"] = {"TWAI0": {"enabled": True}}
    p.write_text(json.dumps(obj))
    status, result = invoke(capsys, "drc", p)
    assert status == 1 and any(d["severity"] == "error" for d in result["diagnostics"])
    p.write_text('{"wifi":{"password":"never-log-test-secret"},"system":"invalid"}')
    status, result = invoke(capsys, "info", p)
    assert status == 2 and "never-log-test-secret" not in str(result)


def test_ask_fake_llm_preview_and_confirm(tmp_path, capsys, monkeypatch):
    from esp32cubemx.ai import llm_client
    p = tmp_path / "a.esp32mx"
    original = new(capsys, p)
    class FakeLLM:
        def __init__(self, settings):
            self.sent = False
        def complete(self, messages, tools, *, cancel=None):
            if self.sent:
                return {"role": "assistant", "content": "已调整。"}
            self.sent = True
            return {"role": "assistant", "content": None, "tool_calls": [{
                "id": "t1", "type": "function", "function": {"name": "assign_signal",
                "arguments": json.dumps({"gpio": 24, "signal_id": "GPIO_OUTPUT", "label": "LED"})}}]}
    monkeypatch.setattr(llm_client, "OpenAICompatibleClient", FakeLLM)
    status, before = invoke(capsys, "ask", p, "添加 LED")
    assert status == 0 and not before["saved"] and before["changeset"]["pins"]
    assert p.read_bytes() == original
    status, after = invoke(capsys, "ask", p, "添加 LED", "--yes")
    assert status == 0 and after["saved"] and json.loads(p.read_text())["pins"]["24"]["user_label"] == "LED"


def test_ask_rejects_stale_file_and_failed_plan(tmp_path, capsys, monkeypatch):
    from esp32cubemx.ai.agent import AgentResult
    from esp32cubemx.ai.changeset import build_changeset
    p = tmp_path / "a.esp32mx"
    original = new(capsys, p)

    def stale(project, prompt, backend, db):
        draft = project.model_copy(deep=True)
        draft.system.log_default_level = "DEBUG"
        diff = build_changeset(project, draft, db)
        p.write_bytes(original + b"\n")
        return AgentResult("ok", draft, diff)
    monkeypatch.setattr(cli, "_ask", stale)
    status, result = invoke(capsys, "ask", p, "改设置", "--yes")
    assert status == 2 and result["error"]["code"] == "stale_project"
    assert p.read_bytes() == original + b"\n"

    def unsafe(project, prompt, backend, db):
        draft = project.model_copy(deep=True)
        draft.system.log_default_level = "INFO"
        return AgentResult("stopped", draft, build_changeset(project, draft, db), status="drc_failed")
    monkeypatch.setattr(cli, "_ask", unsafe)
    assert invoke(capsys, "ask", p, "改设置", "--yes")[0] == 1
    assert p.read_bytes() == original + b"\n"


def test_cli_process_without_qt(tmp_path):
    # Do not depend on a console shim being installed when testing a source checkout.
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"}
    src = ("import sys,runpy;"
           "sys.modules['PySide6']=None;"
           "sys.argv=['esp32cubemx-cli','--json','info',sys.argv[1]];"
           "runpy.run_module('esp32cubemx.cli',run_name='__main__')")
    process = subprocess.run([sys.executable, "-c", src, str(SAMPLE)], capture_output=True,
                             encoding="utf-8", env=env, cwd=tmp_path, timeout=20)
    assert process.returncode == 0 and not process.stderr and json.loads(process.stdout)["ok"]


def test_setup_dry_run_is_passed_without_writing(capsys, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    seen = []
    def describe(client, dry_run):
        seen.append((client, dry_run))
        return {"status": "preview"}
    monkeypatch.setattr(cli, "_setup", describe)
    assert invoke(capsys, "ai", "setup", "gemini", "--dry-run")[0] == 0
    assert seen == [("gemini", True)] and list(tmp_path.iterdir()) == []


def test_json_on_legacy_console(tmp_path):
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONIOENCODING": "ascii:strict"}
    bad = tmp_path / "unknown.esp32mx"
    cp = subprocess.run([sys.executable, "-m", "esp32cubemx.cli", "info", str(bad), "--json"],
                        env=env, capture_output=True, timeout=20)
    assert cp.returncode == 2 and not cp.stderr
    assert json.loads(cp.stdout)["error"]["message"] == "找不到工程文件。"
