"""Register the packaged stdio server without sending a prompt or reading auth files."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import tomllib

from .cli_backends import CliBackendError, _SERVER, _json_no_duplicates, _mcp_entry, _name, _probe_env, _verified


def _location(client: str) -> Path:
    if client == "codex":
        base = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
        return base / "config.toml"
    # Verified with Gemini 0.74.1: GEMINI_CLI_HOME, when set, is the base
    # for the .gemini directory. No override -> ~/.gemini/settings.json.
    base = Path(os.environ.get("GEMINI_CLI_HOME") or Path.home())
    return base / ".gemini" / "settings.json"


def _command(client: str, exe: list[str], mcp: list[str]) -> list[str]:
    if client == "codex":
        return [*exe, "mcp", "add", _SERVER, "--", *mcp]
    # End options *after* the positional program; -m must belong to Python.
    return [*exe, "mcp", "add", "--scope", "user", _SERVER, mcp[0], "--", *mcp[1:]]


def _generated(client: str, exe: list[str], mcp: list[str]) -> tuple[dict, str]:
    """Run the official registration helper in a blank profile, never on real settings."""
    with tempfile.TemporaryDirectory(prefix="esp32mx-register-") as tmp:
        root = Path(tmp)
        env = _probe_env(root)
        cwd = root / "work"
        cwd.mkdir()
        try:
            done = subprocess.run(_command(client, exe, mcp), cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  timeout=30, check=False, shell=False)
            if done.returncode:
                raise ValueError
            home = root / "home"
            if client == "gemini":
                body = (home / ".gemini" / "settings.json").read_text(encoding="utf-8")
                entry = json.loads(body)["mcpServers"][_SERVER]
            else:
                body = (home / ".codex" / "config.toml").read_text(encoding="utf-8")
                parsed = tomllib.loads(body)
                if set(parsed) != {"mcp_servers"} or set(parsed["mcp_servers"]) != {_SERVER}:
                    raise ValueError
                entry = parsed["mcp_servers"][_SERVER]
            if not isinstance(entry, dict) or entry.get("command") != mcp[0] or entry.get("args", []) != mcp[1:]:
                raise ValueError
            if set(entry) - {"command", "args", "type"} or entry.get("type", "stdio") != "stdio":
                raise ValueError
        except (ValueError, KeyError, OSError, TypeError, subprocess.TimeoutExpired):
            raise CliBackendError(f"{client} 没有生成预期的 MCP 注册配置，未更改用户设置。") from None
        return entry, body


def _read_existing(path: Path) -> bytes | None:
    # Never follow a reparse point/symlink into some other settings file.
    for part in [path, path.parent]:
        if part.exists() or part.is_symlink():
            info = part.lstat()
            if (stat.S_ISLNK(info.st_mode) or
                    getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise CliBackendError("配置路径是链接，未改动；请手动注册。")
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_size > 4 << 20:
        raise CliBackendError("配置文件类型或大小异常，未改动。")
    return path.read_bytes()


def _merge(client: str, before: bytes | None, entry: dict, generated: str) -> bytes | None:
    try:
        body = (before or b"").decode("utf-8-sig")
        if client == "gemini":
            old = json.loads(body, object_pairs_hook=_json_no_duplicates) if body.strip() else {}
            servers = old.setdefault("mcpServers", {})
        else:
            old = tomllib.loads(body)
            servers = old.setdefault("mcp_servers", {})
        if not isinstance(servers, dict):
            raise ValueError
        if _SERVER in servers:
            if servers[_SERVER] == entry:
                return None
            raise CliBackendError("已存在不同的 esp32cubemx 注册项，未覆盖；请先核对原配置。")
        servers[_SERVER] = entry
        if client == "gemini":
            new = json.dumps(old, indent=2, ensure_ascii=False) + "\n"
        else:
            # Preserve comments, formatting, and unrelated tokens verbatim. An
            # inline table that TOML can't extend safely is refused, not rewritten.
            new = body + ("\n" if body.endswith("\n") else "\n\n") + generated if body else generated
            if tomllib.loads(new) != old:
                raise ValueError
        bom = b"\xef\xbb\xbf" if before and before.startswith(b"\xef\xbb\xbf") else b""
        return bom + new.encode("utf-8")
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise CliBackendError("原配置不是可安全合并的 JSON/TOML（含注释的 JSON 需手动注册）；未写入。") from None


def setup_mcp(client: str, *, dry_run: bool = False) -> dict:
    """Return a printable plan/result. Dry-run neither starts a CLI nor writes files."""
    name = _name(client)
    path, mcp = _location(name), _mcp_entry()
    result = {"client": name, "config": str(path), "command": _command(name, [name], mcp),
              "status": "dry-run" if dry_run else "pending"}
    if dry_run:
        return result
    exe = _verified(name, setup=True)
    entry, generated = _generated(name, exe, mcp)
    try:
        before = _read_existing(path)
        updated = _merge(name, before, entry, generated)
        if updated is None:
            return {**result, "status": "unchanged"}
        path.parent.mkdir(parents=True, exist_ok=True)
        if before is not None:
            fd, backup = tempfile.mkstemp(prefix=path.name + ".", suffix=".bak", dir=path.parent)
            with os.fdopen(fd, "wb") as output:
                output.write(before)
                output.flush()
                os.fsync(output.fileno())
            result["backup"] = backup
        fd, staged = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(updated)
                output.flush()
                os.fsync(output.fileno())
            if _read_existing(path) != before:
                raise CliBackendError("配置已被其他程序改动；请重试，未覆盖当前版本。")
            if before is None:
                os.link(staged, path)  # atomically refuse to replace a concurrently created file
            else:
                os.replace(staged, path)
        finally:
            Path(staged).unlink(missing_ok=True)
    except OSError:
        raise CliBackendError("无法备份或写入 CLI 配置，请检查文件权限；未覆盖其他注册项。") from None
    return {**result, "status": "registered"}
