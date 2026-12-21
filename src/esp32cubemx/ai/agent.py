"""Bounded, backend-independent planning loop. Only ToolSession can edit a draft."""
from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from threading import Event
from typing import Any, Literal, Protocol

from ..core.contracts import HardwareDBProtocol, ProjectConfig
from ..core.drc import DRCEngine
from ..core.hardware_db import HardwareDB
from ..core.router import SignalRouter
from .changeset import ChangeSet, build_changeset
from .context import build_system_prompt, redact_data, redact_text
from .llm_client import LLMError
from .tools import ToolSession, tool_schemas

MAX_ROUNDS = 12
MAX_TOOLS_PER_RESPONSE = 32
_HISTORY_MESSAGES = 24


class ModelBackend(Protocol):
    def complete(self, messages: list[dict], tools: list[dict], *, cancel: Event | None = None) -> dict:
        """Return one OpenAI-style assistant message, with optional function tool_calls."""
        ...


AgentStatus = Literal["completed", "round_limit", "drc_failed", "cancelled"]


@dataclass
class AgentResult:
    reply: str
    draft: ProjectConfig
    changeset: ChangeSet
    status: AgentStatus = "completed"
    history: list[dict[str, str]] = field(default_factory=list)
    rounds: int = 0

    @property
    def can_apply(self) -> bool:
        """Eligibility for an *explicit* apply; this API never writes a project."""
        return self.status == "completed" and self.changeset.has_changes and not self.changeset.new_errors


def _history(project: ProjectConfig, previous: Sequence[dict] | None) -> list[dict[str, str]]:
    # Only keep user-facing conversation, not stale tool/system messages from a
    # previous draft. The current system prompt always describes the actual draft.
    return [
        {"role": m["role"], "content": redact_text(project, m["content"])}
        for m in (previous or [])[-_HISTORY_MESSAGES:]
        if isinstance(m, dict) and m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str)
    ]


def _strict_object(pairs: list[tuple[str, Any]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate fields")
    return result


def _invalid_constant(token: str):
    raise ValueError("non-finite number")


def _function_calls(message: dict) -> list[tuple[str, str, str | None, dict | None]]:
    calls = message.get("tool_calls", [])
    if calls is None:
        calls = []
    if not isinstance(calls, list) or len(calls) > MAX_TOOLS_PER_RESPONSE:
        raise LLMError("invalid_response")
    parsed = []
    seen = set()
    for call in calls:
        if not isinstance(call, dict) or call.get("type", "function") != "function":
            raise LLMError("invalid_response")
        fn, call_id = call.get("function"), call.get("id")
        if not isinstance(fn, dict) or not isinstance(fn.get("name"), str) or not fn["name"]:
            raise LLMError("invalid_response")
        if not isinstance(call_id, str) or not call_id or call_id in seen:
            raise LLMError("invalid_response")
        seen.add(call_id)
        # A well-formed tool call carrying malformed arguments is recoverable:
        # reply with an ordinary structured tool error so the model may correct it.
        try:
            raw = fn.get("arguments")
            args = json.loads(raw, object_pairs_hook=_strict_object, parse_constant=_invalid_constant
                              ) if isinstance(raw, str) else None
        except (TypeError, ValueError, RecursionError):
            args = None
        parsed.append((call_id, fn["name"], raw, args if isinstance(args, dict) else None))
    return parsed


def run_agent(
    project: ProjectConfig,
    prompt: str,
    backend: ModelBackend,
    *,
    draft: ProjectConfig | None = None,
    hw_db: HardwareDBProtocol | None = None,
    cancel: Event | None = None,
    history: Sequence[dict] | None = None,
    max_rounds: int = MAX_ROUNDS,
) -> AgentResult:
    """Plan against a copy; the caller controls persistence and confirmation.

    For a follow-up, pass the SAME original project with the previous result's
    draft and history. The diff and final DRC are always relative to the original;
    starting a new turn never hides an unaccepted edit or resets its DRC baseline.
    Auth/network/protocol errors are raised without publishing a partial draft;
    cancellation rolls this turn back, leaving any previously pending draft intact.
    """
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("请输入需求。")
    if isinstance(max_rounds, bool) or not isinstance(max_rounds, int) or max_rounds < 1:
        raise ValueError("max_rounds 必须是正整数。")
    limit = min(max_rounds, MAX_ROUNDS)
    db = hw_db if hw_db is not None else HardwareDB()
    original = project.model_copy(deep=True)
    seed = draft if draft is not None else original
    session = ToolSession(seed, db)
    checker = DRCEngine(db, SignalRouter(db))
    initial_diagnostics = checker.run_checks(original)

    def diff(current: ProjectConfig) -> ChangeSet:
        # Intentionally independent from the model deciding to call run_drc.
        return build_changeset(original, current, db, before_drc=initial_diagnostics,
                               after_drc=checker.run_checks(current))

    transcript = _history(original, history)
    request = {"role": "user", "content": redact_text(original, prompt)}
    messages = [{"role": "system", "content": build_system_prompt(session.draft, db)},
                *transcript, request]
    schemas = tool_schemas()
    rounds = 0

    def check_cancel() -> None:
        if cancel is not None and cancel.is_set():
            raise LLMError("cancelled")

    def ask() -> tuple[str, bool]:
        nonlocal rounds
        check_cancel()
        rounds += 1
        response = backend.complete(messages, schemas, cancel=cancel)
        check_cancel()
        if not isinstance(response, dict) or response.get("role", "assistant") != "assistant":
            raise LLMError("invalid_response")
        raw_text = response.get("content")
        if raw_text is not None and not isinstance(raw_text, str):
            raise LLMError("invalid_response")
        text = redact_text(original, raw_text or "").strip()
        calls = _function_calls(response)
        if not calls and not text:
            raise LLMError("invalid_response")
        assistant: dict[str, Any] = {"role": "assistant", "content": text or None}
        if calls:
            # Normalize to this exchange's allowed fields and redact arguments in
            # transcripts. Never feed reasoning, credentials or raw tracebacks back.
            public_calls = []
            for cid, name, raw, args in calls:
                redacted = redact_data(original, args or {})
                # Some providers sign the original call including its argument
                # bytes. Preserve those bytes unless they actually need redaction.
                public_args = (raw if args is not None and redacted == args and redact_text(original, raw) == raw
                               else json.dumps(redacted, ensure_ascii=False))
                public_calls.append({"id": cid, "type": "function",
                                     "function": {"name": name, "arguments": public_args}})
            assistant["tool_calls"] = public_calls
        messages.append(assistant)
        for call_id, name, _, args in calls:
            check_cancel()
            if args is None:
                result = {"ok": False, "error": {"code": "invalid_arguments", "message": "工具参数必须是 JSON 对象。"}}
            else:
                result = session.call(name, args)
            messages.append({"role": "tool", "tool_call_id": call_id, "content":
                json.dumps(redact_data(original, result), ensure_ascii=False)})
        check_cancel()
        return text, bool(calls)

    try:
        status: AgentStatus = "round_limit"
        reply = "已达到工具轮数上限，草稿尚未确认。"
        for _ in range(limit):
            text, made_calls = ask()
            if not made_calls:
                reply, status = text, "completed"
                break

        changes = diff(session.draft)
        check_cancel()
        if changes.new_errors:
            issues = redact_data(original, [d.model_dump(mode="json") for d in changes.new_errors])
            messages.append({"role": "user", "content":
                "本地最终 DRC 检出了本次草稿新增的错误。只剩一轮修复机会，请在这次回复中调用工具处理：\n"
                + json.dumps(issues, ensure_ascii=False)})
            text, made_calls = ask()
            changes = diff(session.draft)
            if changes.new_errors:
                status = "drc_failed"
                reply = f"修复后仍有 {len(changes.new_errors)} 项新增 DRC 错误，当前草稿不能应用。"
            elif status == "completed":
                reply = ("已修复本次新增的 DRC 错误。请查看变更后再决定是否应用。"
                         if made_calls else text)
        check_cancel()
    except LLMError as exc:
        if exc.code != "cancelled":
            raise
        restored = seed.model_copy(deep=True)
        return AgentResult("已停止，保留了本轮开始前的草稿。", restored, diff(restored),
                           "cancelled", transcript, rounds)

    new_history = [*transcript, request, {"role": "assistant", "content": reply}][-_HISTORY_MESSAGES:]
    return AgentResult(reply, session.draft, changes, status, new_history, rounds)
