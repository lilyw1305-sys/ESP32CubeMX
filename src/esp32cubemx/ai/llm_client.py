"""Small, cancellable OpenAI-compatible HTTP transport. No SDK, Qt or logging."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Sequence
from http.client import HTTPException
from ipaddress import ip_address
import json
from threading import BoundedSemaphore, Event, Lock, Thread
from time import monotonic
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .providers import PROVIDERS
from .settings import AISettings


class LLMError(RuntimeError):
    """Stable error codes; no server text, URLs, prompts or credentials in errors."""
    MESSAGES = {
        "configuration": "AI 配置无效。请检查后端、Base URL、模型名称和 API Key。",
        "auth": "鉴权或授权失败（401/403）。请检查 Key、服务地域和模型权限。",
        "rate_limit": "服务限流（429）。请稍后再试，或检查账户配额。",
        "unsupported_tools": "此模型或端点不支持工具调用；请换用支持 function calling 的模型。",
        "network": "无法连接 AI 服务。请检查网络、代理和服务地址。",
        "timeout": "AI 请求已超时。可以稍后重试，或调整请求超时。",
        "cancelled": "已取消 AI 请求。",
        "redirect": "AI 服务返回重定向。为保护工程数据和 Key，未跟随；请手动核实 Base URL。",
        "busy": "之前的 AI 请求尚在关闭。请稍后再试。",
        "http": "AI 服务返回错误。请检查服务端状态和 API 配置。",
        "invalid_request": "AI 服务未接受此请求。请检查模型和请求参数。",
        "invalid_response": "AI 服务返回了无效或不完整的 Chat Completions 响应。",
        "too_large": "AI 消息超过本机允许的大小。请缩短对话后重试。",
    }

    def __init__(self, code: str):
        self.code = code if code in self.MESSAGES else "invalid_response"
        super().__init__(self.MESSAGES[self.code])


# Bounded even if an OS DNS call survives the socket timeout. No auto-retries.
_HTTP_SLOTS = BoundedSemaphore(4)
_MAX_BYTES = 2 * 1024 * 1024


def _loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # do not forward either the bearer header or the prompt


def urlopen(request: Request, *, timeout: float):
    """Narrow monkeypatch seam for offline tests; direct loopback skips all proxies."""
    host = urlsplit(request.full_url).hostname or ""
    handlers = [_NoRedirect()]
    if _loopback(host):
        handlers.append(ProxyHandler({}))
    return build_opener(*handlers).open(request, timeout=timeout)


def _endpoint(settings: AISettings) -> str:
    preset = PROVIDERS.get(settings.provider)
    if not preset or not settings.model.strip() or (preset.requires_key and not settings.api_key):
        raise LLMError("configuration")
    key = settings.api_key
    if key and (not key.isascii() or any(not 33 <= ord(c) <= 126 for c in key)):
        raise LLMError("configuration")
    base = settings.base_url.strip().rstrip("/")
    if not base or not base.isascii() or any(ord(c) < 33 or ord(c) == 127 for c in base) or "\\" in base:
        raise LLMError("configuration")
    try:
        url = urlsplit(base)
        local = _loopback(url.hostname or "")
        valid = (
            bool(url.hostname) and url.username is None and url.password is None
            and not url.query and not url.fragment and "?" not in base and "#" not in base
            and url.port != 0 and (url.scheme == "https" or (local and url.scheme == "http"))
            and (settings.provider != "ollama" or local)
        )
    except ValueError:
        valid = False
    if not valid:
        raise LLMError("configuration")
    return base if base.endswith("/chat/completions") else base + "/chat/completions"


def _classify_http(exc: HTTPError, used_tools: bool) -> str:
    if exc.code in (401, 403):
        return "auth"
    if exc.code == 429:
        return "rate_limit"
    if exc.code in (408, 504):
        return "timeout"
    if 300 <= exc.code < 400:
        return "redirect"
    if exc.code in (400, 404, 405, 422, 501) and used_tools:
        # The provider may echo the full prompt or key. Inspect only a small
        # bounded prefix for a capability error; never return or log that text.
        desc = exc.read(8192).decode("utf-8", errors="replace").lower()
        if any(t in desc for t in ("tool", "function", "工具", "函数")) and any(
            t in desc for t in ("not support", "unsupported", "not available", "unrecognized",
                               "unknown parameter", "not allowed", "not implement", "不支持", "不允许")
        ):
            return "unsupported_tools"
    return "invalid_request" if 400 <= exc.code < 500 else "http"


def _parse_assistant(doc: Any) -> tuple[dict, dict]:
    """Return public content and a separate, in-memory provider continuation record."""
    if not isinstance(doc, dict) or not isinstance(choices := doc.get("choices"), list) or not choices:
        raise LLMError("invalid_response")
    choice = choices[0]
    if not isinstance(choice, dict) or choice.get("finish_reason") not in (None, "stop", "tool_calls"):
        raise LLMError("invalid_response")
    msg = choice.get("message")
    if not isinstance(msg, dict) or msg.get("role") != "assistant":
        raise LLMError("invalid_response")
    content, raw_calls = msg.get("content"), msg.get("tool_calls") or []
    if (content is not None and not isinstance(content, str)) or not isinstance(raw_calls, list):
        raise LLMError("invalid_response")
    if (not raw_calls and not isinstance(content, str)) or len(raw_calls) > 64:
        raise LLMError("invalid_response")
    calls, signatures, ids = [], {}, set()
    for call in raw_calls:
        if not isinstance(call, dict) or call.get("type") != "function" or not isinstance(call.get("function"), dict):
            raise LLMError("invalid_response")
        ident, f = call.get("id"), call["function"]
        name, args = f.get("name"), f.get("arguments")
        if not isinstance(ident, str) or not ident or ident in ids or not isinstance(name, str) or not name or not isinstance(args, str):
            raise LLMError("invalid_response")
        ids.add(ident)
        calls.append({"id": ident, "type": "function", "function": {"name": name, "arguments": args}})
        extra = call.get("extra_content")
        google = extra.get("google") if isinstance(extra, dict) else None
        signature = google.get("thought_signature") if isinstance(google, dict) else None
        if isinstance(signature, str) and signature:
            signatures[ident] = signature
    public = {"role": "assistant", "content": content}
    opaque = {}
    if calls:
        public["tool_calls"] = calls
        if signatures:
            opaque["signatures"] = signatures
        # Several OpenAI-compatible providers require the exact continuation
        # data on the next tool round. Never put it in transcripts or the GUI.
        if isinstance(msg.get("reasoning_content"), str):
            opaque["reasoning_content"] = msg["reasoning_content"]
    return public, opaque


def _call_key(calls: list[dict]) -> tuple:
    return tuple((c["id"], c["function"]["name"], c["function"]["arguments"]) for c in calls)


class OpenAICompatibleClient:
    """Use one instance per conversation. Cancellation discards in-flight results.

    urllib cannot reliably interrupt a DNS lookup/socket read already in progress.
    The calling worker returns promptly on Stop; a capped, daemon I/O worker owns
    the underlying request until completion or socket timeout.
    """
    def __init__(self, settings: AISettings) -> None:
        self.settings = settings
        self._continuations: OrderedDict[tuple, dict] = OrderedDict()
        self._lock = Lock()

    def _outbound(self, messages: Sequence[dict]) -> list:
        result = []
        with self._lock:
            for m in messages:
                if m.get("role") == "assistant" and (calls := m.get("tool_calls")):
                    opaque = self._continuations.get(_call_key(calls), {})
                    if opaque:
                        m = dict(m)
                        if "reasoning_content" in opaque:
                            m["reasoning_content"] = opaque["reasoning_content"]
                        signatures = opaque.get("signatures", {})
                        if signatures:
                            m["tool_calls"] = [
                                {**call, "extra_content": {"google": {"thought_signature": signatures[call["id"]]}}}
                                if call["id"] in signatures else call for call in calls
                            ]
                result.append(m)
        return result

    def complete(self, messages: Sequence[dict], tools: Sequence[dict] | None = None,
                 *, cancel: Event | None = None) -> dict:
        if cancel is not None and cancel.is_set():
            raise LLMError("cancelled")
        endpoint = _endpoint(self.settings)
        try:
            payload = {"model": self.settings.model, "messages": self._outbound(messages), "stream": False}
            if tools:
                payload["tools"] = list(tools)
            data = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError, RecursionError, KeyError, AttributeError):
            raise LLMError("invalid_request") from None
        if len(data) > _MAX_BYTES:
            raise LLMError("too_large")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.settings.api_key:
            headers["Authorization"] = "Bearer " + self.settings.api_key
        request = Request(endpoint, data=data, headers=headers, method="POST")
        stop, done = Event(), Event()
        deadline = monotonic() + self.settings.timeout
        result: dict = {}

        def check() -> None:
            if stop.is_set() or (cancel is not None and cancel.is_set()):
                raise LLMError("cancelled")
            if monotonic() >= deadline:
                raise LLMError("timeout")

        def exchange() -> None:
            try:
                check()
                with urlopen(request, timeout=self.settings.timeout) as response:
                    chunks = bytearray()
                    while len(chunks) <= _MAX_BYTES:
                        check()
                        part = response.read(min(65536, _MAX_BYTES + 1 - len(chunks)))
                        if not part:
                            break
                        chunks.extend(part)
                    if len(chunks) > _MAX_BYTES:
                        raise LLMError("too_large")
                check()
                result["answer"] = _parse_assistant(json.loads(chunks.decode("utf-8")))
            except HTTPError as err:
                with err:
                    try:
                        result["error"] = _classify_http(err, bool(tools))
                    except (OSError, HTTPException):
                        result["error"] = "http"
            except LLMError as err:
                result["error"] = err.code
            except TimeoutError:
                result["error"] = "timeout"
            except URLError as err:
                result["error"] = "timeout" if isinstance(err.reason, TimeoutError) else "network"
            except (OSError, HTTPException):
                result["error"] = "network"
            except (ValueError, RecursionError, TypeError):
                result["error"] = "invalid_response"
            finally:
                _HTTP_SLOTS.release()
                done.set()

        if not _HTTP_SLOTS.acquire(blocking=False):
            raise LLMError("busy")
        try:
            Thread(target=exchange, name="ESP32CubeMX-AI-HTTP", daemon=True).start()
        except RuntimeError:
            _HTTP_SLOTS.release()
            raise LLMError("busy") from None
        try:
            while not done.is_set():
                check()
                done.wait(max(0, min(0.05, deadline - monotonic())))
            check()
        finally:
            stop.set()
        if "error" in result:
            raise LLMError(result["error"])
        public, opaque = result["answer"]
        if opaque:
            with self._lock:
                self._continuations[_call_key(public["tool_calls"])] = opaque
                while len(self._continuations) > 16:
                    self._continuations.popitem(last=False)
        return public
