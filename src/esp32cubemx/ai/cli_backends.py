"""Optional local Codex/Gemini adapters. No login, install, or network on import.

Only the sanitized draft is staged. The resulting file is *evidence*, not the
source of changes: we replay the bounded MCP journal with our own ToolSession.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from collections.abc import Sequence
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from threading import Event

from ..core.contracts import ProjectConfig
from ..core.hardware_db import HardwareDB
from ..core.project_model import save_project

_SERVER = "esp32cubemx"
_DRAFT = "draft.esp32mx"
_JOURNAL = "operations.jsonl"
_MUTATIONS = {"assign_signal", "clear_pin", "configure_peripheral", "set_system"}
_PRIVATE = ("ssid", "password", "ap_ssid", "ap_password")
_OUTPUT_LIMIT = 2 * 1024 * 1024
_MAX_ACTIONS = 128


class CliBackendError(RuntimeError):
    """A displayable Chinese error; never includes raw subprocess output or keys."""


class _Cancelled(Exception):
    pass


def _name(client: str) -> str:
    name = client.removesuffix("-cli")
    if name not in {"codex", "gemini"}:
        raise CliBackendError("本机 CLI 后端只能选择 codex-cli 或 gemini-cli。")
    return name


def _executable(client: str) -> list[str]:
    path = shutil.which(client)
    if not path:
        raise CliBackendError(f"未在 PATH 找到 {client}。请先安装官方 CLI、登录并重启本工具。")
    path = Path(path).absolute()
    if path.suffix.lower() not in {".cmd", ".bat", ".ps1"}:
        return [str(path)]
    # npm on Windows puts a shell shim on PATH. Never give project/prompt
    # arguments to cmd.exe; resolve the official package's declared JS entry.
    pkg = path.parent / "node_modules" / ("@openai/codex" if client == "codex" else "@google/gemini-cli")
    try:
        meta = json.loads((pkg / "package.json").read_text(encoding="utf-8"))
        binary = meta["bin"]
        entry = (pkg / (binary if isinstance(binary, str) else binary[client])).resolve(strict=True)
        if not entry.is_relative_to(pkg.resolve()) or entry.suffix not in {".js", ".mjs", ".cjs"}:
            raise ValueError
        node = path.parent / "node.exe"
        node_path = str(node) if node.is_file() else shutil.which("node")
        if not node_path:
            raise ValueError
        return [node_path, str(entry)]
    except (KeyError, OSError, TypeError, ValueError):
        raise CliBackendError(f"{client} 的 Windows 启动器不兼容。请使用官方 npm 包或原生可执行文件。") from None


def _mcp_entry() -> list[str]:
    if getattr(sys, "frozen", False):
        current = Path(sys.executable).absolute()
        if current.stem.lower() == "esp32cubemx-cli":
            return [str(current), "mcp"]
        sibling = current.with_name("esp32cubemx-cli" + (".exe" if os.name == "nt" else ""))
        if not sibling.is_file():
            raise CliBackendError("找不到配套的 esp32cubemx-cli，请将命令行版与图形版放在同一目录。")
        return [str(sibling), "mcp"]
    interpreter = Path(sys.executable)
    if interpreter.name.lower() == "pythonw.exe":
        # A PySide gui-script may have no console/stdio; MCP must use python.exe.
        interpreter = interpreter.with_name("python.exe")
        if not interpreter.is_file():
            raise CliBackendError("没有找到可使用标准输入输出的 python.exe；请安装配套命令行版。")
    return [str(interpreter), "-m", "esp32cubemx.cli", "mcp"]


def _environment() -> dict[str, str]:
    # Authentication comes from the user's existing vendor CLI login. Do not
    # pass API keys, repository env, injected NODE_OPTIONS or PYTHONPATH.
    permitted = {
        "PATH", "PATHEXT", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "SYSTEMROOT", "WINDIR",
        "SYSTEMDRIVE", "COMSPEC", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE",
        "CODEX_HOME", "GEMINI_CLI_HOME", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY",
        "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS", "GOOGLE_CLOUD_PROJECT",
        "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
    }
    return {k: v for k, v in os.environ.items() if k.upper() in permitted}


def _probe(argv: list[str], env: dict[str, str], cwd: Path, cancel: Event | None,
           deadline: float | None) -> str:
    until = time.monotonic() + 20
    if deadline is not None:
        until = min(until, deadline)
    try:
        return _invoke(argv, "", cwd, cancel, until, env=env)
    except CliBackendError:
        raise CliBackendError("本机 CLI 帮助命令失败或超时；请检查安装、PATH 和版本。") from None


def _verified(name: str, *, setup: bool = False, cancel: Event | None = None,
              deadline: float | None = None) -> list[str]:
    exe = _executable(name)
    # Some CLIs create local caches even for --help. Keep probes offline and isolated.
    with tempfile.TemporaryDirectory(prefix="esp32mx-help-") as tmp:
        root = Path(tmp)
        cwd = root / "work"
        cwd.mkdir()
        env = _probe_env(root)
        top = _probe(exe + ["--help"], env, cwd, cancel, deadline)
        sub = _probe(exe + (["mcp", "add", "--help"] if setup else
                             ["exec", "--help"] if name == "codex" else ["mcp", "--help"]), env, cwd, cancel, deadline)
    if setup:
        want = ("<NAME>", "<COMMAND>") if name == "codex" else ("--scope", "<commandOrUrl>", "[args...]")
        good = "mcp" in top and all(s in sub for s in want)
    elif name == "codex":
        good = ("--ask-for-approval" in top and all(x in sub for x in (
            "--skip-git-repo-check", "--sandbox", "--ephemeral", "--ignore-user-config", "--config",
            "--color", "--disable", "--json", "stdin",
        )))
    else:
        good = all(x in top for x in ("--prompt", "--output-format", "--allowed-mcp-server-names",
                   "--extensions", "--policy", "--skip-trust")) and "mcp add" in sub
    if not good:
        raise CliBackendError(f"{name} 的参数与本版本不兼容。请更新官方 CLI；未开始模型请求。")
    return exe


def _probe_env(root: Path) -> dict[str, str]:
    home = root / "home"
    codex_dir = home / ".codex"
    codex_dir.mkdir(parents=True)
    return {**_environment(), "HOME": str(home), "USERPROFILE": str(home), "APPDATA": str(home),
            "LOCALAPPDATA": str(home), "XDG_CONFIG_HOME": str(home), "XDG_DATA_HOME": str(home),
            "XDG_CACHE_HOME": str(home), "CODEX_HOME": str(codex_dir), "GEMINI_CLI_HOME": str(home)}


def check_cli(backend: str) -> str:
    """Check local flags only; doesn't send a prompt or expose a logged-in session."""
    return _verified(_name(backend))[0]


def _masked(project: ProjectConfig) -> ProjectConfig:
    from .context import redact_data

    payload = redact_data(project, project.model_dump(mode="json"))
    payload["wifi"].update(dict.fromkeys(_PRIVATE, ""))
    payload["meta"]["author"] = ""
    for dependency in payload["components"]["dependencies"]:
        dependency["url"] = ""  # May be a private mirror or contain a signed URL.
    try:
        return ProjectConfig.model_validate(payload)
    except (TypeError, ValueError):
        raise CliBackendError("此工程中的凭据与结构字段重名，无法生成安全草稿。") from None


def _config_args(name: str, executable: list[str], work: Path, data: Path) -> list[str]:
    mcp = _mcp_entry() + ["--root", str(data), "--project", str(data / _DRAFT), "--draft-only"]
    if name == "codex":
        options = ["web_search=\"disabled\"", "project_doc_max_bytes=0",
                   f"mcp_servers.{_SERVER}.command=" + json.dumps(mcp[0], ensure_ascii=False),
                   f"mcp_servers.{_SERVER}.args=" + json.dumps(mcp[1:], ensure_ascii=False),
                   f"mcp_servers.{_SERVER}.required=true",
                   # Only the ephemeral server above can operate on the masked draft.
                   f'mcp_servers.{_SERVER}.default_tools_approval_mode="approve"']
        args = executable + ["-a", "never", "exec", "--ignore-user-config", "--ephemeral",
                             "--skip-git-repo-check", "--sandbox", "read-only", "--color", "never", "--json"]
        # Only tools of the scoped MCP server are needed in this noninteractive job.
        for feature in ("shell_tool", "unified_exec", "apps", "hooks", "multi_agent",
                        "browser_use", "computer_use", "in_app_browser", "remote_plugin", "code_mode"):
            args.extend(("--disable", feature))
        for option in options:
            args.extend(("-c", option))
        return [*args, "-"]
    # This single-use, application-created workspace contains no original project.
    # --skip-trust is scoped to this workspace/session (never user's project).
    gemini = work / ".gemini"
    gemini.mkdir(mode=0o700)
    config = {"mcpServers": {_SERVER: {"command": mcp[0], "args": mcp[1:]}},
              "tools": {"core": ["__no_builtin_tools__"]}, "hooksConfig": {"enabled": False},
              "context": {"fileName": ".esp32mx-no-context", "includeDirectories": []},
              "model": {"maxSessionTurns": 12}}
    (gemini / "settings.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    policy = work / "esp32mx-policy.toml"
    policy.write_text('[[rule]]\ntoolName = "*"\ndecision = "deny"\npriority = 900\n'
                      '[[rule]]\nmcpName = "esp32cubemx"\ndecision = "allow"\npriority = 950\n',
                      encoding="utf-8")
    return [*executable, "--skip-trust", "--extensions", "none", "--policy", str(policy),
            "--allowed-mcp-server-names", _SERVER, "--output-format", "json", "--prompt",
            "请处理标准输入中的 ESP32CubeMX 需求。"]


def _stop(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        # Kill the owned CLI **and** any stdio MCP process before cleaning its temp files.
        system = os.environ.get("SystemRoot", r"C:\Windows")
        try:
            subprocess.run([str(Path(system) / "System32" / "taskkill.exe"), "/T", "/F", "/PID", str(proc.pid)],
                           capture_output=True, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if proc.poll() is None:
        proc.kill()
    proc.wait()


def _invoke(args: list[str], prompt: str, cwd: Path, cancel: Event | None, deadline: float,
            *, env: dict[str, str] | None = None) -> str:
    if cancel and cancel.is_set():
        raise _Cancelled
    with tempfile.TemporaryFile() as inp, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        inp.write(prompt.encode("utf-8"))
        inp.seek(0)
        try:
            proc = subprocess.Popen(args, cwd=cwd, env=_environment() if env is None else env,
                                    stdin=inp, stdout=out, stderr=err,
                                    shell=False, start_new_session=os.name != "nt",
                                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0)
        except OSError:
            raise CliBackendError("本机 CLI 无法启动；请检查可执行文件和登录状态。") from None
        try:
            while proc.poll() is None:
                if cancel and cancel.is_set():
                    raise _Cancelled
                if time.monotonic() >= deadline:
                    raise CliBackendError("本机 CLI 超时，已终止；未应用草稿。")
                if any(os.fstat(f.fileno()).st_size > _OUTPUT_LIMIT for f in (out, err)):
                    raise CliBackendError("本机 CLI 输出超过限制；未应用草稿。")
                time.sleep(0.06)
        finally:
            if proc.poll() is None:
                _stop(proc)
        if cancel and cancel.is_set():
            raise _Cancelled
        if proc.returncode:
            # Vendor stderr can contain prompts, account data and tokens; don't echo.
            raise CliBackendError(f"本机 CLI 运行失败（退出码 {proc.returncode}）。请检查登录、额度与 MCP 支持。")
        out.seek(0)
        response = out.read(_OUTPUT_LIMIT + 1)
        if len(response) > _OUTPUT_LIMIT:
            raise CliBackendError("本机 CLI 输出超过限制。")
        return response.decode("utf-8", "replace").strip()


def _codex_reply(stream: str) -> str:
    """A zero exit code alone does not prove the noninteractive tools ran."""
    summary = finished = False
    reply = ""
    try:
        for line in stream.splitlines():
            if not line.strip():
                continue
            event = json.loads(line)
            kind = event["type"]
            if kind == "turn.failed":
                raise ValueError
            if kind == "turn.completed":
                finished = True
            if kind != "item.completed":
                continue
            item = event["item"]
            if item["type"] == "mcp_tool_call" and item.get("server") == _SERVER:
                if item.get("status") != "completed" or item.get("error"):
                    raise CliBackendError("Codex 无法调用工程工具，请检查 MCP 审批与连接；未接受草稿。")
                if item.get("tool") == "get_project_summary" and item.get("result"):
                    summary = True
            elif item["type"] == "agent_message":
                reply = item["text"]
        if not finished or not isinstance(reply, str):
            raise ValueError
    except (KeyError, TypeError, ValueError, RecursionError):
        raise CliBackendError("Codex 未返回完整的执行结果；未接受草稿。") from None
    if not summary:
        raise CliBackendError("Codex 未读取工程摘要，请检查 MCP 审批与连接；未接受草稿。")
    return reply


def _local_bytes(path: Path, limit: int) -> bytes:
    """Read only bounded ordinary files created in this temporary data directory."""
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as f:
        current = os.fstat(f.fileno())
        if not os.path.samestat(info, current) or current.st_size > limit:
            raise ValueError
        raw = f.read(limit + 1)
        if len(raw) > limit:
            raise ValueError
        return raw


def _json_no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _replay(project: ProjectConfig, shadow: ProjectConfig, db, data: Path) -> ProjectConfig:
    from .context import redact_data
    from .tools import ToolSession

    try:
        # Comparing plain serialized JSON also rejects silently ignored Pydantic extras/coercions.
        info = data.lstat()
        if (not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError
        payload = json.loads(_local_bytes(data / _DRAFT, 4 << 20), object_pairs_hook=_json_no_duplicates)
        try:
            journal = _local_bytes(data / _JOURNAL, 256 << 10)
        except FileNotFoundError:
            journal = b""
        operations = journal.splitlines()
        if len(operations) > _MAX_ACTIONS:
            raise ValueError
        safe, real = ToolSession(shadow, db), ToolSession(project, db)
        for line in operations:
            if len(line) > 16_384:
                raise ValueError
            op = json.loads(line, object_pairs_hook=_json_no_duplicates)
            if not isinstance(op, dict) or set(op) != {"name", "arguments"} or op["name"] not in _MUTATIONS:
                raise ValueError
            args = op["arguments"]
            if not isinstance(args, dict) or redact_data(project, args) != args:
                raise ValueError
            if not safe.call(op["name"], args).get("ok") or not real.call(op["name"], args).get("ok"):
                raise ValueError
        if json.dumps(payload, sort_keys=True) != json.dumps(safe.draft.model_dump(mode="json"), sort_keys=True):
            raise ValueError
        if real.draft.wifi != project.wifi or any(
                pin.locked and real.draft.pins.get(gpio) != pin for gpio, pin in project.pins.items()):
            raise ValueError
        return real.draft
    except (OSError, TypeError, ValueError, KeyError, RecursionError):
        raise CliBackendError("CLI 草稿与合法工具操作不一致，已拒绝整次修改；原工程未动。") from None


def run_cli_agent(project: ProjectConfig, prompt: str, backend: str, *, cancel_event: Event | None = None,
                  original: ProjectConfig | None = None, hw_db=None, timeout: float = 180,
                  history: Sequence[dict] | None = None):
    """Return an AgentResult for preview. original is the GUI's first baseline."""
    from .agent import AgentResult
    from .changeset import build_changeset
    from .context import redact_text

    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 32768:
        raise CliBackendError("需求不能为空，最多 32768 个字符。")
    if not 0 < timeout <= 3600:
        raise CliBackendError("CLI 超时值必须在 0–3600 秒之间。")
    name = _name(backend)
    db = hw_db if hw_db is not None else HardwareDB()
    baseline = original if original is not None else project
    seed = project.model_copy(deep=True)
    current = seed
    deadline = time.monotonic() + timeout
    prior = [{"role": m["role"], "content": redact_text(seed, m["content"][:4096])}
             for m in (history or [])[-12:]
             if isinstance(m, dict) and m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str)]
    instruction = ("你是 ESP32CubeMX 的中文助手。仅使用 esp32cubemx MCP 的确定性工具；每轮先调用 get_project_summary 读取工程摘要。"
                   "只读问题不要改动；需修改时只用工具，最后运行 DRC。不要访问其他文件、凭据或命令。"
                   + ("\n之前的对话（供理解上下文）：\n" + json.dumps(prior, ensure_ascii=False) if prior else "")
                   + "\n本轮需求：\n"
                   + redact_text(seed, prompt))
    try:
        if cancel_event and cancel_event.is_set():
            raise _Cancelled
        exe = _verified(name, cancel=cancel_event, deadline=deadline)
        for number in (1, 2):
            if cancel_event and cancel_event.is_set():
                raise _Cancelled
            if time.monotonic() >= deadline:
                raise CliBackendError("本机 CLI 超时，未应用草稿。")
            with tempfile.TemporaryDirectory(prefix="esp32mx-cli-") as tmp:
                work, data = Path(tmp) / "work", Path(tmp) / "data"
                work.mkdir(mode=0o700)
                data.mkdir(mode=0o700)
                shadow = _masked(current)
                save_project(shadow, data / _DRAFT)
                args = _config_args(name, exe, work, data)
                raw = _invoke(args, instruction, work, cancel_event, deadline)
                if name == "codex":
                    raw = _codex_reply(raw)
                else:
                    try:
                        raw = json.loads(raw)["response"]
                        if not isinstance(raw, str):
                            raise ValueError
                    except (KeyError, TypeError, ValueError):
                        raise CliBackendError("Gemini CLI 没有返回有效结果。") from None
                if not raw.strip():
                    raise CliBackendError("本机 CLI 没有返回最终答复；未接受草稿。")
                current = _replay(current, shadow, db, data)
            diff = build_changeset(baseline, current, db)
            if cancel_event and cancel_event.is_set():
                raise _Cancelled
            reply = redact_text(seed, raw)
            if not diff.new_errors or number == 2:
                return AgentResult(reply=reply, draft=current, changeset=diff, rounds=number,
                                   status="drc_failed" if diff.new_errors else "completed",
                                   history=[*prior, {"role": "user", "content": redact_text(seed, prompt)},
                                            {"role": "assistant", "content": reply}])
            codes = ", ".join(sorted({d.code for d in diff.new_errors}))
            instruction += "\n当前草稿新增 DRC 错误：" + codes + "。请读取 run_drc，修复后再回答。"
    except _Cancelled:
        return AgentResult(reply="已取消，本轮修改已丢弃。", draft=seed,
                           changeset=build_changeset(baseline, seed, db), status="cancelled")
