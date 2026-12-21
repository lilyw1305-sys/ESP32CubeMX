"""Drive MCP over actual stdio. All subprocesses and tool calls are offline."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from esp32cubemx.ai.mcp_server import MCPServer

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "examples/esp32c61/c61_sensor_hub.esp32mx"


def rpc(idx, method, params=None):
    msg = {"jsonrpc": "2.0", "method": method}
    if idx is not None:
        msg["id"] = idx
    if params is not None:
        msg["params"] = params
    return msg


def call(idx, name, **args):
    return rpc(idx, "tools/call", {"name": name, "arguments": args})


def run_mcp(base, messages, *options):
    command = [sys.executable, "-m", "esp32cubemx.cli", "mcp", "--root", str(base), *options]
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1"}
    text = "\n".join(json.dumps(m, ensure_ascii=False) if not isinstance(m, str) else m for m in messages)
    cp = subprocess.run(command, cwd=base, env=env, input=text+"\n", capture_output=True,
                        encoding="utf-8", timeout=20)
    assert cp.returncode == 0 and not cp.stderr
    return [json.loads(line) for line in cp.stdout.splitlines()]


def val(response):
    return json.loads(response["result"]["content"][0]["text"])


HELLO = rpc(1, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                              "clientInfo": {"name": "test", "version": "1"}})


def test_full_stdio_and_notifications(tmp_path):
    src = tmp_path / "c61.esp32mx"
    obj = json.loads(SAMPLE.read_text())
    obj["wifi"] = {"ssid": "SECRET-STA", "password": "SECRET-PASS",
                   "ap_ssid": "SECRET-AP", "ap_password": "SECRET-AP-PASS"}
    src.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    msgs = [HELLO, rpc(None, "notifications/initialized"), rpc(2, "tools/list"),
            call(3, "open_project", path=src.name), call(4, "get_project_summary"),
            call(5, "configure_peripheral", group="uart", instance="UART2", fields={"baud_rate": 9600}),
            call(None, "save_project", path="never.esp32mx"), call(6, "save_project"),
            call(7, "generate_code", path="idf"), rpc(8, "ping")]
    out = run_mcp(tmp_path, msgs)
    assert [m["id"] for m in out] == list(range(1, 9))
    assert "tools" in out[0]["result"]["capabilities"]
    assert {t["name"] for t in out[1]["result"]["tools"]} >= {
        "open_project", "new_project", "save_project", "generate_code", "run_drc", "assign_signal"}
    assert all(not m["result"]["isError"] for m in out[2:7])
    assert not any(token in json.dumps(out) for token in ("SECRET-STA", "SECRET-AP", "SECRET-PASS"))
    assert json.loads(src.read_text())["peripherals"]["uart"]["UART2"]["baud_rate"] == 9600
    assert (tmp_path / "idf/main/main.c").is_file()
    assert not (tmp_path / "never.esp32mx").exists()


def test_project_draft_only_until_save_and_no_clobber(tmp_path):
    service = MCPServer(tmp_path)
    assert service.call("new_project", {"chip": "esp32c5", "path": "draft.esp32mx"})["ok"]
    assert not (tmp_path / "draft.esp32mx").exists()
    assert service.call("save_project", {})["ok"]
    p = tmp_path / "draft.esp32mx"
    p.write_bytes(p.read_bytes() + b"\n")
    before = p.read_bytes()
    assert service.call("save_project", {})["error"]["code"] == "stale_project"
    assert p.read_bytes() == before
    assert not service.call("new_project", {"path": "draft.esp32mx"})["ok"]
    assert not service.call("save_project", {"path": "settings.ini"})["ok"]


def test_outside_links_and_generated_paths(tmp_path):
    base, outside = tmp_path / "workspace", tmp_path / "private"
    base.mkdir()
    outside.mkdir()
    service = MCPServer(base)
    assert service.call("new_project", {})["ok"]
    for name, path in (("open_project", "../private/p.esp32mx"),
                       ("save_project", str(outside / "p.esp32mx")),
                       ("generate_code", "../private")):
        assert not service.call(name, {"path": path})["ok"]
    try:
        (base / "indirect").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("current Windows user cannot create symlinks")
    assert not service.call("save_project", {"path": "indirect/p.esp32mx"})["ok"]
    target = base / "gen"
    target.mkdir()
    (target / "main").symlink_to(outside, target_is_directory=True)
    assert not service.call("generate_code", {"path": "gen"})["ok"]
    assert list(outside.iterdir()) == []


def test_hardlinks_are_not_read_or_modified(tmp_path):
    base = tmp_path / "root"
    base.mkdir()
    original = tmp_path / "private.esp32mx"
    original.write_bytes(SAMPLE.read_bytes())
    try:
        os.link(original, base / "aliased.esp32mx")
    except OSError:
        pytest.skip("hard links are unavailable")
    srv = MCPServer(base)
    assert srv.call("open_project", {"path": "aliased.esp32mx"})["error"]["code"] == "unsafe_file"
    assert original.read_bytes() == SAMPLE.read_bytes()


def test_draft_only_limits_and_journals(tmp_path):
    p = tmp_path / "draft.esp32mx"
    p.write_bytes(SAMPLE.read_bytes())
    messages = [HELLO, rpc(2, "tools/list"),
                call(3, "configure_peripheral", group="uart", instance="UART2", fields={"baud_rate": 9600}),
                call(4, "save_project", path="other.esp32mx"), call(5, "generate_code", path="x"),
                call(6, "assign_signal", gpio=24, signal_id="not-a-signal")]
    out = run_mcp(tmp_path, messages, "--project", p.name, "--draft-only")
    names = {t["name"] for t in out[1]["result"]["tools"]}
    assert "save_project" in names and {"generate_code", "open_project", "new_project"}.isdisjoint(names)
    assert val(out[2])["ok"] and not val(out[3])["ok"] and out[4]["error"]["code"] == -32602
    assert not val(out[5])["ok"]
    assert not (tmp_path / "other.esp32mx").exists()
    assert json.loads(p.read_text())["peripherals"]["uart"]["UART2"]["baud_rate"] == 9600
    journal = (tmp_path / "operations.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(journal) == 1 and json.loads(journal[0])["name"] == "configure_peripheral"


def test_invalid_json_bad_method_unknown_tool_do_not_interrupt(tmp_path):
    out = run_mcp(tmp_path, ["{", rpc(0, "tools/list"), HELLO,
                              rpc(2, "bad"), call(3, "not_registered"), rpc(4, "ping")])
    assert [r.get("error", {}).get("code") for r in out] == [-32700, -32002, None, -32601, -32602, None]


def test_root_rejects_version_control_dirs_case_insensitively(tmp_path):
    srv = MCPServer(tmp_path)
    assert srv.call("new_project", {})["ok"]
    assert not srv.call("save_project", {"path": ".GIT/tools.esp32mx"})["ok"]
    assert not (tmp_path / ".GIT").exists()
