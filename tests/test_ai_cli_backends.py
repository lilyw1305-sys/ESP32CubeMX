"""Offline provider boundary tests; no vendor login, billing, real user config or API."""
import json
from pathlib import Path
import sys
import threading
import time
import tomllib

import pytest

from esp32cubemx.ai import cli_backends as cli
from esp32cubemx.ai import cli_setup as setup
from esp32cubemx.ai.mcp_server import MCPServer
from esp32cubemx.core.hardware_db import HardwareDB
from esp32cubemx.core.project_model import create_default_project


@pytest.fixture
def project():
    p = create_default_project(HardwareDB())
    p.wifi.ssid, p.wifi.password = "sta-private-net", "sta-private-pass"
    p.wifi.ap_ssid, p.wifi.ap_password = "ap-private-net", "ap-private-pass"
    p.meta.author = "private-author"
    return p


def codex_events(reply, status="completed", server="esp32cubemx"):
    return "\n".join(json.dumps(event) for event in (
        {"type": "item.completed", "item": {"type": "mcp_tool_call", "server": server,
         "tool": "get_project_summary", "status": status, "result": {"content": [{"text": "summary"}]}}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": reply}},
        {"type": "turn.completed"},
    ))


@pytest.mark.parametrize("stream", [
    codex_events("blocked", status="failed"),
    codex_events("not our server", server="other"),
    codex_events("truncated").rsplit("\n", 1)[0],
    "invalid JSON",
])
def test_codex_refuses_unverified_completion(project, monkeypatch, stream):
    monkeypatch.setattr(cli, "_verified", lambda name, **kw: [name])
    monkeypatch.setattr(cli, "_invoke", lambda *a: stream)
    before = project.model_dump_json()
    with pytest.raises(cli.CliBackendError, match="未接受草稿"):
        cli.run_cli_agent(project, "检查工程", "codex-cli")
    assert project.model_dump_json() == before


@pytest.fixture
def vendor(monkeypatch):
    monkeypatch.setattr(cli, "_verified", lambda name, **kw: [name])
    def mock(fn):
        def invoke(args, *rest):
            reply = fn(args, *rest)
            if args[0] != "codex":
                return reply
            assert "--json" in args and args[args.index("--sandbox") + 1] == "read-only"
            assert 'mcp_servers.esp32cubemx.default_tools_approval_mode="approve"' in args
            return codex_events(reply)
        monkeypatch.setattr(cli, "_invoke", invoke)
    return mock


@pytest.mark.parametrize("vendor_name", ["codex", "gemini"])
def test_preview_via_real_draft_only_mcp(project, vendor, vendor_name, monkeypatch):
    monkeypatch.setenv("ESP32CUBEMX_AI_KEY", "not-for-child")
    monkeypatch.setenv("UNRELATED_API_TOKEN", "not-for-child")
    seen = []
    def driver(args, prompt, cwd, cancel, deadline):
        data = cwd.parent / "data"
        server = MCPServer(data, data / "draft.esp32mx", draft_only=True)
        snapshot = (data / "draft.esp32mx").read_text(encoding="utf-8")
        dump = "\n".join([snapshot, prompt, repr(args), repr(cli._environment())])
        assert not any(s in dump for s in (
            "sta-private-net", "sta-private-pass", "ap-private-net", "ap-private-pass",
            "private-author", "not-for-child",
        ))
        assert server.call("assign_signal", {"gpio": 4, "signal_id": "GPIO_OUTPUT", "label": "lamp"})["ok"]
        assert not server.call("new_project", {})["ok"]
        assert "--draft-only" in (repr(args) + (cwd / ".gemini/settings.json").read_text(encoding="utf-8")
                                  if vendor_name == "gemini" else repr(args))
        assert "--yolo" not in args and "--dangerously-bypass-approvals-and-sandbox" not in args
        seen.append(cwd)
        return json.dumps({"response": "预览完成。"}) if vendor_name == "gemini" else "预览完成。"
    vendor(driver)
    before = project.model_dump_json()
    result = cli.run_cli_agent(project, "GPIO4 做输出，sta-private-net", vendor_name + "-cli")
    assert result.can_apply and result.draft.pins[4].user_label == "lamp"
    assert result.draft.wifi == project.wifi and result.draft.meta.author == "private-author"
    assert result.reply == "预览完成。" and project.model_dump_json() == before and not seen[0].exists()


@pytest.mark.parametrize("tamper", ["wifi", "locked", "unknown", "unjournaled", "forged", "symlink"])
def test_no_trust_in_child_output(project, vendor, tmp_path, tamper):
    def driver(args, prompt, cwd, cancel, deadline):
        data = cwd.parent / "data"
        path = data / cli._DRAFT
        body = json.loads(path.read_text(encoding="utf-8"))
        if tamper == "wifi":
            body["wifi"]["password"] = "changed"
        elif tamper == "locked":
            body["pins"]["3"]["locked"] = False
        elif tamper == "unknown":
            body["extra_unknown"] = True
        elif tamper == "unjournaled":
            body["system"]["freertos_hz"] = 500
        elif tamper == "forged":
            (data / cli._JOURNAL).write_text(json.dumps(
                {"name": "clear_pin", "arguments": {"gpio": 3}}
            ) + "\n", encoding="utf-8")
        else:
            target = tmp_path / "unrelated"
            target.write_text(json.dumps(body))
            path.unlink()
            try:
                path.symlink_to(target)
            except OSError:
                pytest.skip("symlinks unavailable")
            return "完成"
        path.write_text(json.dumps(body), encoding="utf-8")
        return "完成"
    from esp32cubemx.core.contracts import PinAssignment
    project.pins[3] = PinAssignment(gpio=3, signal_id="GPIO_OUTPUT", locked=True)
    previous = project.model_dump_json()
    vendor(driver)
    with pytest.raises(cli.CliBackendError, match="已拒绝"):
        cli.run_cli_agent(project, "改引脚", "codex-cli")
    assert project.model_dump_json() == previous


@pytest.mark.parametrize("fix", [True, False])
def test_drc_one_repair_or_block(project, vendor, fix):
    prompts = []
    def driver(args, prompt, cwd, cancel, deadline):
        data = cwd.parent / "data"
        server = MCPServer(data, cli._DRAFT, draft_only=True)
        prompts.append(prompt)
        if len(prompts) == 1:
            for i in range(2):
                assert server.call("configure_peripheral", {"group":"rmt", "instance":f"RMT_CH{i}",
                                    "fields":{"enabled": True, "with_dma": True}})["ok"]
        elif fix:
            assert server.call("configure_peripheral", {"group":"rmt", "instance":"RMT_CH1",
                                "fields":{"with_dma": False}})["ok"]
        return "请审阅"
    vendor(driver)
    r = cli.run_cli_agent(project, "设置RMT", "codex")
    assert len(prompts) == r.rounds == 2 and "RMT_DMA_DIRECTION_LIMIT" in prompts[1]
    assert r.can_apply == fix and (r.status == "drc_failed") != fix
    assert not project.peripherals.rmt["RMT_CH0"].enabled


def test_cancellation_and_bad_gemini_response(project, vendor, monkeypatch):
    cancel = threading.Event()
    cancel.set()
    vendor(lambda *a: pytest.fail("should not launch"))
    r = cli.run_cli_agent(project, "检查", "codex", cancel_event=cancel)
    assert r.status == "cancelled" and not r.can_apply and r.draft == project
    vendor(lambda *a: "not JSON")
    with pytest.raises(cli.CliBackendError, match="有效结果"):
        cli.run_cli_agent(project, "检查", "gemini")


def test_process_cancellation_and_no_option_injection(tmp_path):
    cancel = threading.Event()
    timer = threading.Timer(0.3, cancel.set)
    timer.start()
    try:
        with pytest.raises(cli._Cancelled):
            cli._invoke([sys.executable, "-c", "import time; time.sleep(10)"],
                        '-x ; invalid', tmp_path, cancel, time.monotonic() + 5)
    finally:
        timer.join()
    prompt = '引脚 " --flag ; & | test\n'
    text = cli._invoke([sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"],
                       prompt, tmp_path, None, time.monotonic() + 5)
    assert text == prompt.strip()


def test_unavailable_and_incompatible_cli(monkeypatch):
    monkeypatch.setattr(cli.shutil, "which", lambda n: None)
    with pytest.raises(cli.CliBackendError, match="PATH"):
        cli.check_cli("gemini-cli")
    monkeypatch.setattr(cli, "_executable", lambda n: ["example"])
    monkeypatch.setattr(cli, "_probe", lambda *a: "old")
    with pytest.raises(cli.CliBackendError, match="不兼容"):
        cli.check_cli("codex")


def test_dry_run_never_launches_or_writes(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setenv("GEMINI_CLI_HOME", str(tmp_path / "gemini"))
    monkeypatch.setattr(setup, "_verified", lambda *a, **kw: pytest.fail("dry-run launched CLI"))
    for name in ("gemini", "codex"):
        plan = setup.setup_mcp(name, dry_run=True)
        assert plan["status"] == "dry-run" and plan["command"][:3] == [name, "mcp", "add"]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("name", ["codex", "gemini"])
def test_setup_backup_preserve_and_idempotent(monkeypatch, tmp_path, name):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setenv("GEMINI_CLI_HOME", str(tmp_path / "gemini"))
    monkeypatch.setattr(setup, "_verified", lambda *a, **k: [name])
    def generated(client, argv, mcp):
        entry = {"command": mcp[0], "args":mcp[1:]}
        return entry, ("[mcp_servers.esp32cubemx]\ncommand=" + json.dumps(mcp[0]) +
                       "\nargs=" + json.dumps(mcp[1:]) + "\n")
    monkeypatch.setattr(setup, "_generated", generated)
    file = setup._location(name)
    file.parent.mkdir(parents=True)
    before = ('# preserved\nmodel = "demo"\n[mcp_servers.other]\ncommand = "other"\n' if name == "codex"
              else '{"theme":"dark","mcpServers":{"other":{"command":"other"}}}').encode()
    file.write_bytes(before)
    result = setup.setup_mcp(name)
    assert result["status"] == "registered" and Path(result["backup"]).read_bytes() == before
    after = file.read_text(encoding="utf-8")
    if name == "codex":
        assert "# preserved" in after and tomllib.loads(after)["mcp_servers"]["other"] == {"command":"other"}
    else:
        assert json.loads(after)["theme"] == "dark" and "other" in json.loads(after)["mcpServers"]
    assert setup.setup_mcp(name)["status"] == "unchanged"


def test_setup_refuses_collision_and_invalid_config(monkeypatch, tmp_path):
    mcp = {"command": "/bin/prog","args":["mcp"]}
    for body in (b'{broken', b'{"mcpServers":{"esp32cubemx":{"command":"other"}}}',
                 b'{"mcpServers":{},"mcpServers":{"other":{"command":"other"}}}'):
        with pytest.raises(cli.CliBackendError):
            setup._merge("gemini", body, mcp, "")


def test_cli_keeps_conversation_context_masked(project, vendor):
    def driver(args, prompt, cwd, cancel, deadline):
        assert "上次选的" in prompt and "看 GPIO4" in prompt and "sta-private-net" not in prompt
        return "GPIO4"
    vendor(driver)
    r = cli.run_cli_agent(project, "上次选的哪个脚？", "codex",
                          history=[{"role": "user", "content": "看 GPIO4 sta-private-net"}])
    assert r.history[0]["role"] == "user" and "sta-private-net" not in str(r.history)


def test_cancel_during_vendor_help(monkeypatch, project):
    cancel = threading.Event()
    monkeypatch.setattr(cli, "_executable", lambda n: [sys.executable, "-c", "import time; time.sleep(8)"])
    timer = threading.Timer(0.2, cancel.set)
    start = time.monotonic()
    timer.start()
    try:
        result = cli.run_cli_agent(project, "读工程", "gemini", cancel_event=cancel)
    finally:
        timer.join()
    assert result.status == "cancelled" and time.monotonic() - start < 5 and result.draft == project
