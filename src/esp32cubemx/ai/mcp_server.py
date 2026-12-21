"""Newline-delimited JSON-RPC 2.0 (MCP stdio). Stdout is protocol-only."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import TextIO

from .. import __version__
from ..core.hardware_db import HardwareDB
from .project_io import ProjectFiles, ProjectIOError, make_project
from .tools import ToolSession, tool_schemas


_SUPPORTED = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
_MUTATORS = frozenset({"assign_signal", "clear_pin", "configure_peripheral", "set_system"})
_MAX_MESSAGE = 1_048_576


def _tool(name, description, properties, required=()):
    return {"name": name, "description": description, "inputSchema": {
        "type": "object", "properties": {p: {"type": "string"} for p in properties},
        "required": list(required), "additionalProperties": False}}


_PROJECT_TOOLS = {
    "open_project": _tool("open_project", "打开根目录中的 .esp32mx 文件作为当前草稿。", ["path"], ["path"]),
    "new_project": _tool("new_project", "新建内存草稿。module 与 chip 二选一；如提供 path，随后可直接保存。",
                         ["path", "module", "chip", "variant", "name"]),
    "save_project": _tool("save_project", "保存当前草稿；可另存为不存在的 .esp32mx 文件。",
                          ["path"]),
    "generate_code": _tool("generate_code", "用当前草稿生成 ESP-IDF 工程，返回相对文件名，不返回源码。",
                           ["path"], ["path"]),
}


def _failure(code, message):
    return {"ok": False, "error": {"code": code, "message": message}}


def _strict_json(line):
    def reject(token):
        raise ValueError("non-JSON number")
    return json.loads(line, parse_constant=reject)


class ProtocolError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class MCPServer:
    def __init__(self, root: Path, project: str | Path | None = None, *, draft_only=False):
        self.fs = ProjectFiles(root)
        self.db = HardwareDB()
        self.session: ToolSession | None = None
        self.project_path: Path | None = None
        self.revision: str | None = None
        self.protocol = None
        self.draft_only = draft_only
        if draft_only and project is None:
            raise ProjectIOError("invalid_draft", "--draft-only 需要指定已创建的临时草稿 --project。")
        if project is not None:
            self._open(project)

    def _open(self, path):
        dest = self.fs.path(path, project=True)
        project, revision = self.fs.read(dest)
        session = ToolSession(project, self.db)
        self.session, self.project_path, self.revision = session, dest, revision

    def _commit_temp(self, staged, name, arguments):
        # A sandboxed vendor CLI is still untrusted. The host replays this bounded
        # journal through ToolSession on its own original and compares the result
        # with the staged file (never accepts arbitrary subprocess JSON as edits).
        journal = self.fs.path(self.fs.root / "operations.jsonl")
        self.fs.regular(journal)
        line = (json.dumps({"name": name, "arguments": arguments}, ensure_ascii=False,
                           allow_nan=False) + "\n").encode("utf-8")
        if len(line) > 16_384:
            raise ProjectIOError("journal_limit", "临时草稿操作过大。")
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(journal, flags, 0o600), "r+b") as f:
            data = f.read(262_145)
            if len(data) + len(line) > 262_144 or data.count(b"\n") >= 128 or (
                    data and not data.endswith(b"\n")):
                raise ProjectIOError("journal_limit", "临时草稿操作超过限制或日志无效。")
            f.write(line)
            f.flush()
            try:
                revision = self.fs.write(staged.draft, self.project_path, self.revision)
            except Exception:
                f.truncate(len(data))
                raise
        self.session, self.revision = staged, revision

    def schemas(self):
        tools = [{"name": f["name"], "description": f.get("description", ""),
                  "inputSchema": f["parameters"]}
                 for item in tool_schemas() for f in (item["function"],)]
        if self.draft_only:
            tools.append(_tool("save_project", "仅保存启动时指定的临时草稿。", []))
        else:
            tools.extend(_PROJECT_TOOLS.values())
        return tools

    def call(self, name, args):
        try:
            if name in _PROJECT_TOOLS:
                if self.draft_only and name != "save_project":
                    return _failure("draft_only", "当前会话只允许操作临时草稿。")
                schema = _PROJECT_TOOLS[name]["inputSchema"]
                allowed = set() if self.draft_only else schema["properties"].keys()
                if (args.keys() - allowed or set(schema["required"]) - args.keys()
                        or any(type(v) is not str or not v.strip() for v in args.values())):
                    return _failure("invalid_arguments", "工程操作参数无效。")
                if name == "open_project":
                    self._open(args["path"])
                    return {"ok": True, "state": "opened"}
                if name == "new_project":
                    options = dict(args)
                    path = options.pop("path", None)
                    dest = self.fs.path(path, project=True) if path else None
                    if dest is not None and self.fs.revision(dest) is not None:
                        raise ProjectIOError("already_exists", "目标已存在，未覆盖。")
                    session = ToolSession(make_project(self.db, **options), self.db)
                    self.session, self.project_path, self.revision = session, dest, None
                    return {"ok": True, "state": "draft"}
            if self.session is None:
                return _failure("no_project", "请先打开或新建工程。")
            if name == "save_project":
                dest = (self.fs.path(args["path"], project=True)
                        if "path" in args else self.project_path)
                if dest is None:
                    return _failure("path_required", "首次保存需要提供工程路径。")
                expected = self.revision if dest == self.project_path else None
                revision = self.fs.write(self.session.draft, dest, expected)
                self.project_path, self.revision = dest, revision
                return {"ok": True, "state": "saved"}
            if name == "generate_code":
                return self.fs.generate(self.db, self.session.draft, args["path"])
            if self.draft_only and name in _MUTATORS:
                # Commit the entire operation to the private temp file, or leave even the
                # in-memory session unchanged if another process has touched the draft.
                staged = ToolSession(self.session.draft, self.db)
                outcome = staged.call(name, args)
                if outcome.get("ok"):
                    self._commit_temp(staged, name, args)
                return outcome
            return self.session.call(name, args)
        except ProjectIOError as exc:
            return _failure(exc.code, str(exc))
        except (OSError, ValueError, KeyError, RuntimeError, UnicodeError):
            return _failure("project_error", "操作失败，请检查工程配置、权限及路径。")

    def handle(self, request):
        ident = None
        notification = False
        try:
            if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
                raise ProtocolError(-32600, "Invalid request")
            method = request.get("method")
            if not isinstance(method, str) or ("id" in request and
                    type(request["id"]) not in (int, str)):
                raise ProtocolError(-32600, "Invalid request")
            ident = request.get("id")
            notification = "id" not in request
            if notification:
                # Never perform tools/call as a notification, nor reply to notifications.
                return None
            params = request.get("params", {})
            if not isinstance(params, dict):
                raise ProtocolError(-32602, "Expected named parameters")
            if method == "ping":
                result = {}
            elif method == "initialize":
                version = params.get("protocolVersion")
                if not isinstance(version, str):
                    raise ProtocolError(-32602, "Missing protocolVersion")
                self.protocol = version if version in _SUPPORTED else _SUPPORTED[0]
                result = {"protocolVersion": self.protocol, "capabilities": {"tools": {}},
                          "serverInfo": {"name": "esp32cubemx", "version": __version__}}
            elif self.protocol is None:
                raise ProtocolError(-32002, "Initialize the server first")
            elif method == "tools/list":
                result = {"tools": self.schemas()}
            elif method == "tools/call":
                name = params.get("name")
                args = params.get("arguments", {})
                if not isinstance(name, str) or name not in {s["name"] for s in self.schemas()}:
                    raise ProtocolError(-32602, "Unknown tool")
                if not isinstance(args, dict):
                    raise ProtocolError(-32602, "Tool arguments must be an object")
                data = self.call(name, args)
                result = {"content": [{"type": "text", "text": json.dumps(
                    data, ensure_ascii=False, allow_nan=False)}], "isError": not data.get("ok", False)}
                if self.protocol in _SUPPORTED[:2]:
                    result["structuredContent"] = data
            else:
                raise ProtocolError(-32601, "Method not found")
            return {"jsonrpc": "2.0", "id": ident, "result": result}
        except ProtocolError as exc:
            return {"jsonrpc": "2.0", "id": ident, "error": {"code": exc.code, "message": str(exc)}}
        except Exception:
            # An unexpected implementation error must never disclose private inputs or stop
            # processing unrelated requests. Never send raw exceptions to an MCP client.
            if not notification:
                return {"jsonrpc": "2.0", "id": ident, "error": {
                    "code": -32603, "message": "Internal error"}}
            return None


def serve(root: Path | None = None, project: str | Path | None = None, *, draft_only=False,
          stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
    source = stdin if stdin is not None else getattr(sys.stdin, "buffer", sys.stdin)
    sink = stdout if stdout is not None else sys.stdout
    server = MCPServer(root if root is not None else Path.cwd(), project, draft_only=draft_only)
    while line := source.readline(_MAX_MESSAGE + 1):
        try:
            if len(line) > _MAX_MESSAGE:
                while line and not line.endswith(b"\n" if isinstance(line, bytes) else "\n"):
                    line = source.readline(_MAX_MESSAGE + 1)
                raise ValueError("message too large")
            response = server.handle(_strict_json(line))
        except (ValueError, RecursionError):
            response = {"jsonrpc": "2.0", "id": None,
                        "error": {"code": -32700, "message": "Invalid JSON or message too large"}}
        if response is not None:
            # ASCII JSON also works with Windows' locale-dependent stdio codecs.
            sink.write(json.dumps(response, ensure_ascii=True, allow_nan=False, separators=(",", ":")) + "\n")
            sink.flush()
    return 0
