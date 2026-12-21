"""Headless ESP32CubeMX command line. No QApplication or Qt imports."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .ai.project_io import ProjectFiles, ProjectIOError, make_project
from .core.hardware_db import HardwareDB


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ProjectIOError("usage", message)


def _json_flag(parser):
    parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="输出适合脚本读取的 JSON（MCP 始终使用 JSON-RPC）")


def parser():
    root = Parser(prog="esp32cubemx-cli", description="ESP32CubeMX 无界面工程工具")
    _json_flag(root)
    sub = root.add_subparsers(dest="command", required=True)
    for name, help_text in [
        ("new", "新建工程，不覆盖已有文件"), ("info", "读取工程概要"), ("pins", "按信号或 GPIO 查询"),
        ("assign", "分配引脚"), ("clear", "清除未锁定引脚"), ("set", "批量修改外设或系统配置"),
        ("drc", "运行设计规则检查，有错误退出 1"), ("generate", "生成 ESP-IDF 工程"),
        ("ask", "生成 AI 变更建议，默认不改文件"), ("mcp", "在 stdio 上运行 MCP 服务"),
        ("ai", "配置本机 AI 客户端"),
    ]:
        p = sub.add_parser(name, help=help_text)
        _json_flag(p)
        if name not in ("ai", "mcp"):
            p.add_argument("file", type=Path, help=".esp32mx 工程")
        if name == "new":
            g = p.add_mutually_exclusive_group()
            g.add_argument("--module", help="模组 ID，默认 esp32s3_wroom1")
            g.add_argument("--chip", help="裸芯片 ID")
            p.add_argument("--variant", help="模组变体，默认使用模组推荐变体")
            p.add_argument("--name", help="ESP-IDF 工程名")
        elif name == "pins":
            g = p.add_mutually_exclusive_group(required=True)
            g.add_argument("--signal", help="信号 ID，例如 UART1_TX")
            g.add_argument("--gpio", type=int)
        elif name in ("assign", "clear"):
            p.add_argument("gpio", type=int)
            if name == "assign":
                p.add_argument("signal")
                p.add_argument("--label")
        elif name == "set":
            p.add_argument("fields", nargs="+", metavar="group.instance.field=value",
                           help="也支持 system.field=value；一处失败整批不写回")
        elif name == "generate":
            p.add_argument("-o", "--output", type=Path, required=True)
        elif name == "ask":
            p.add_argument("prompt")
            p.add_argument("--backend", help="如 deepseek、ollama、gemini-cli、codex-cli，默认 deepseek")
            p.add_argument("--yes", action="store_true", help="确认将本次通过校验的草稿写回文件")
        elif name == "mcp":
            p.add_argument("--root", type=Path, default=Path.cwd())
            p.add_argument("--project", help="预先打开根目录中的 .esp32mx")
            p.add_argument("--draft-only", action="store_true",
                           help="仅用于 CLI 后端的脱敏临时工程；禁用切换、另存和生成代码")
        elif name == "ai":
            setup = p.add_subparsers(dest="subcommand", required=True).add_parser(
                "setup", help="配置本机 MCP 客户端")
            _json_flag(setup)
            setup.add_argument("client", choices=("codex", "gemini"))
            setup.add_argument("--dry-run", action="store_true", help="只显示计划，不写配置")
    return root


def _assignments(fields):
    """Group sibling edits before validation; the caller publishes only if every group succeeds."""
    groups = {}
    for entry in fields:
        key, sep, raw = entry.partition("=")
        parts = key.split(".")
        if not sep or not all(p.isidentifier() and not p.startswith("_") for p in parts):
            raise ProjectIOError("invalid_field", "字段格式应为 group.instance.field=value 或 system.field=value。")
        if len(parts) == 2 and parts[0] == "system":
            group = ("system", None)
        elif len(parts) == 3 and parts[0] != "system":
            group = tuple(parts[:2])
        else:
            raise ProjectIOError("invalid_field", "字段层级错误。")
        try:
            value = json.loads(raw)
        except (ValueError, RecursionError):
            value = raw
        options = groups.setdefault(group, {})
        if parts[-1] in options:
            raise ProjectIOError("duplicate_field", "同一条命令中字段不能重复。")
        options[parts[-1]] = value
    for (group, instance), options in groups.items():
        if instance is None:
            yield "set_system", {"fields": options}
        else:
            yield "configure_peripheral", {"group": group, "instance": instance, "fields": options}


def _ask(project, prompt, backend_name, db):
    """Late-bound adapters keep offline commands independent of network and vendor CLIs."""
    from .ai.providers import CLI_PROVIDERS

    if backend_name in CLI_PROVIDERS:
        from .ai.cli_backends import CliBackendError, run_cli_agent
        try:
            return run_cli_agent(project, prompt, backend_name, hw_db=db)
        except CliBackendError as exc:
            raise ProjectIOError("cli_backend", str(exc)) from None
    from .ai.agent import run_agent
    from .ai.llm_client import LLMError, OpenAICompatibleClient
    from .ai.settings import load_settings
    try:
        client = OpenAICompatibleClient(load_settings(provider=backend_name))
        return run_agent(project, prompt, client, hw_db=db)
    except LLMError as exc:
        raise ProjectIOError(exc.code, str(exc)) from None


def _setup(client, dry_run):
    from .ai.cli_backends import CliBackendError
    from .ai.cli_setup import setup_mcp
    try:
        return setup_mcp(client, dry_run=dry_run)
    except CliBackendError as exc:
        raise ProjectIOError("setup_failed", str(exc)) from None


def _run(args):
    command = args.command
    if command == "ai":
        value = _setup(args.client, args.dry_run)
        return {"ok": True, **value}, 0
    if command == "mcp":
        from .ai.mcp_server import serve
        return None, serve(args.root, args.project, draft_only=args.draft_only)
    fs = ProjectFiles()
    db = HardwareDB()
    if command == "new":
        project = make_project(db, module=args.module, chip=args.chip, variant=args.variant, name=args.name)
        fs.write(project, args.file, None)
        return {"ok": True, "file": str(args.file), "state": "created",
                "hardware": project.hardware.model_dump(mode="json")}, 0

    project, revision = fs.read(args.file)
    if command == "generate":
        return fs.generate(db, project, args.output), 0
    if command == "ask":
        result = _ask(project, args.prompt, args.backend, db)
        saved = bool(args.yes and result.can_apply and result.changeset.has_changes)
        if saved:
            fs.write(result.draft, args.file, revision)
        return {"ok": result.status == "completed", "status": result.status,
                "reply": result.reply, "changeset": result.changeset.to_dict(),
                "summary": result.changeset.render_text(), "saved": saved}, int(result.status != "completed")

    from .ai.tools import ToolSession
    session = ToolSession(project, db)
    if command == "info":
        actions = [("get_project_summary", {})]
    elif command == "pins":
        actions = ([("get_gpio_info", {"gpio": args.gpio})] if args.gpio is not None else
                   [("find_pins_for_signal", {"signal_id": args.signal})])
    elif command == "assign":
        values = {"gpio": args.gpio, "signal_id": args.signal}
        if args.label is not None:
            values["label"] = args.label
        actions = [("assign_signal", values)]
    elif command == "clear":
        actions = [("clear_pin", {"gpio": args.gpio})]
    elif command == "set":
        actions = list(_assignments(args.fields))
    else:
        actions = [("run_drc", {})]
    for name, arguments in actions:
        value = session.call(name, arguments)
        if not value.get("ok"):
            return value, 2
    if command in ("assign", "clear", "set"):
        fs.write(session.draft, args.file, revision)
        return {"ok": True, "state": "saved", "file": str(args.file)}, 0
    if command == "drc":
        return value, int(any(d["severity"] == "error" for d in value["diagnostics"]))
    return value, 0


def main(argv=None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    is_json = "--json" in arguments
    command = None
    try:
        args = parser().parse_args(arguments)
        command = args.command
        is_json = getattr(args, "json", False)
        data, status = _run(args)
    except ProjectIOError as exc:
        data, status = {"ok": False, "error": {"code": exc.code, "message": str(exc)}}, 2
    except (OSError, KeyError, ValueError, RuntimeError) as exc:
        # Validation exceptions may include credentials from a malformed file.
        message = ("文件操作失败，请检查路径和权限。" if isinstance(exc, OSError)
                   else "配置或操作无效，请检查后重试。")
        data, status = {"ok": False, "error": {"code": "operation_failed", "message": message}}, 2
    except KeyboardInterrupt:
        data, status = {"ok": False, "error": {"code": "cancelled", "message": "已取消。"}}, 130
    if data is not None:
        output = sys.stderr if command == "mcp" or (not is_json and "error" in data) else sys.stdout
        if is_json:
            # Escaped JSON is valid UTF-8 even when redirected by a legacy Windows
            # console (cp1252/cp936). JSON parsers still recover the original text.
            text = json.dumps(data, ensure_ascii=True, allow_nan=False)
        elif "error" in data:
            text = f"错误 [{data['error']['code']}]：{data['error']['message']}"
        elif command == "ask":
            text = "\n".join(filter(None, (data["reply"], data["summary"],
                              "已写回工程。" if data["saved"] else "工程文件未修改。")))
        else:
            text = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
        try:
            print(text, file=output)
        except UnicodeEncodeError:
            # Human mode on a legacy terminal must not lose the operation result.
            codec = output.encoding or "ascii"
            print(text.encode(codec, "backslashreplace").decode(codec), file=output)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
