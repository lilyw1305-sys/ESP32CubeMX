"""Offline-only HTTP, compatibility, cancellation, secret-handling and settings tests."""
from dataclasses import replace
from io import BytesIO
import json
import subprocess
import sys
from threading import Event, Thread
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request

import pytest

from esp32cubemx.ai import llm_client
from esp32cubemx.ai.llm_client import LLMError, OpenAICompatibleClient
from esp32cubemx.ai.providers import PROVIDERS
from esp32cubemx.ai.settings import AISettings, load_settings, resolve_settings, save_settings


KEY = "test-only-bearer"
USER = [{"role": "user", "content": "这个 GPIO 在用吗？"}]
TOOL = {"type": "function", "function": {"name": "get_gpio_info", "parameters": {"type": "object"}}}
CALL = {"id": "call1", "type": "function", "function": {"name": "get_gpio_info", "arguments": '{"gpio": 2}'}}


def pack(message, reason="stop"):
    return BytesIO(json.dumps({"choices": [{"message": message, "finish_reason": reason}]}).encode())


def client(**changes):
    return OpenAICompatibleClient(replace(AISettings(api_key=KEY), **changes))


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbid(*args, **kwargs):
        pytest.fail("unexpected network attempt")
    monkeypatch.setattr(llm_client, "urlopen", forbid)


def test_api_round_trip_with_tools_and_private_continuation_metadata(monkeypatch):
    captured = []

    def reply(req, *, timeout):
        captured.append((req, json.loads(req.data)))
        assert req.full_url == "https://api.deepseek.com/chat/completions"
        assert req.get_header("Authorization") == "Bearer " + KEY
        assert req.get_method() == "POST" and timeout == 60
        if len(captured) == 1:
            call = {**CALL, "extra_content": {"google": {"thought_signature": "opaque-signature"}}}
            return pack({"role": "assistant", "content": None, "tool_calls": [call],
                         "reasoning_content": "opaque-continuation"}, "tool_calls")
        return pack({"role": "assistant", "content": "就绪。", "reasoning_content": "not-for-ui"})

    monkeypatch.setattr(llm_client, "urlopen", reply)
    api = client()
    first = api.complete(USER, [TOOL])
    assert first == {"role": "assistant", "content": None, "tool_calls": [CALL]}
    history = USER + [first, {"role": "tool", "tool_call_id": "call1", "content": '{"ok":true}'}]
    assert api.complete(history, [TOOL]) == {"role": "assistant", "content": "就绪。"}
    assert len(captured) == 2 and captured[0][1]["tools"] == [TOOL]
    replay = captured[1][1]["messages"][1]
    assert replay["reasoning_content"] == "opaque-continuation"
    assert replay["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "opaque-signature"
    assert first["tool_calls"] == [CALL] and "reasoning_content" not in first
    assert KEY not in json.dumps(captured[0][1])


@pytest.mark.parametrize("status,detail,expected", [
    (401, "rejected", "auth"), (403, "permission", "auth"), (429, "limit", "rate_limit"),
    (307, "elsewhere", "redirect"), (408, "timeout", "timeout"), (500, "oops", "http"),
    (400, "this model does not support tool use", "unsupported_tools"),
    (422, "unsupported parameter: functions", "unsupported_tools"),
    (400, "本模型不支持工具调用", "unsupported_tools"),
    (400, "malformed JSON schema in tools", "invalid_request"),
])
def test_http_errors_classified_without_leak(monkeypatch, status, detail, expected):
    data = BytesIO(json.dumps({"error": {"message": detail + " " + KEY + " private-project"}},
                             ensure_ascii=False).encode())
    def fail(req, *, timeout):
        raise HTTPError(req.full_url, status, "untrusted " + KEY, {}, data)
    monkeypatch.setattr(llm_client, "urlopen", fail)
    with pytest.raises(LLMError) as error:
        client().complete(USER, [TOOL])
    assert error.value.code == expected
    assert KEY not in str(error.value) and "private-project" not in str(error.value)
    assert data.closed


@pytest.mark.parametrize("error,code", [
    (TimeoutError("raw secret"), "timeout"),
    (URLError(TimeoutError("raw secret")), "timeout"),
    (URLError("network and raw secret"), "network"),
])
def test_network_errors(monkeypatch, error, code):
    def fail(*args, **kwargs):
        raise error
    monkeypatch.setattr(llm_client, "urlopen", fail)
    with pytest.raises(LLMError) as exc:
        client().complete(USER)
    assert exc.value.code == code and "raw secret" not in str(exc.value)


@pytest.mark.parametrize("raw", [
    b"invalid", b"[]", b'{"choices":[]}', b'{"choices":[{"message":{"role":"user","content":"wrong"}}]}',
    b'{"choices":[{"message":{"role":"assistant","content":null,"tool_calls":[{}]}}]}',
    b'{"choices":[{"message":{"role":"assistant","content":"partial"},"finish_reason":"length"}]}',
])
def test_invalid_responses_fail_closed(monkeypatch, raw):
    monkeypatch.setattr(llm_client, "urlopen", lambda *a, **k: BytesIO(raw))
    with pytest.raises(LLMError) as exc:
        client().complete(USER)
    assert exc.value.code == "invalid_response"


def test_size_limit_and_early_cancel_no_request(monkeypatch):
    cancel = Event()
    cancel.set()
    with pytest.raises(LLMError) as exc:
        client().complete(USER, cancel=cancel)
    assert exc.value.code == "cancelled"
    monkeypatch.setattr(llm_client, "_MAX_BYTES", 20)
    with pytest.raises(LLMError) as exc:
        client().complete(USER)
    assert exc.value.code == "too_large"


@pytest.mark.parametrize("cancel_early,expected", [(True, "cancelled"), (False, "timeout")])
def test_stop_or_deadline_while_socket_is_waiting(monkeypatch, cancel_early, expected):
    entered, unblock, finished, cancel, reported = (Event() for _ in range(5))
    def blocked(*args, **kwargs):
        entered.set()
        unblock.wait(3)
        finished.set()
        return pack({"role": "assistant", "content": "late"})
    monkeypatch.setattr(llm_client, "urlopen", blocked)
    errors = []
    def run():
        try:
            client(timeout=2.0 if cancel_early else 0.3).complete(USER, cancel=cancel)
        except LLMError as exc:
            errors.append(exc.code)
        finally:
            reported.set()
    runner = Thread(target=run, daemon=True)
    runner.start()
    try:
        assert entered.wait(1)
        if cancel_early:
            cancel.set()
        assert reported.wait(1.5) and not finished.is_set()
        assert errors == [expected]
    finally:
        unblock.set()
        runner.join(1)


@pytest.mark.parametrize("base", ["https://user:pw@host.invalid", "http://remote.invalid/v1", "ftp://localhost/v1",
                                  "https://host.invalid?key=x", "https://host.invalid/#x", "https://[bad", "file:///tmp/"])
def test_rejects_invalid_endpoint_before_io(base):
    with pytest.raises(LLMError) as exc:
        client(base_url=base).complete(USER)
    assert exc.value.code == "configuration"


def test_local_ollama_never_targets_remote_and_needs_no_key(monkeypatch):
    local = AISettings(provider="ollama")
    with pytest.raises(LLMError) as exc:
        OpenAICompatibleClient(replace(local, base_url="https://remote.invalid/v1")).complete(USER)
    assert exc.value.code == "configuration"
    requests = []
    def capture(req, *, timeout):
        requests.append(req)
        return pack({"role": "assistant", "content": "pong"})
    monkeypatch.setattr(llm_client, "urlopen", capture)
    assert OpenAICompatibleClient(local).complete(USER)["content"] == "pong"
    assert not requests[0].has_header("Authorization")
    assert requests[0].full_url == "http://127.0.0.1:11434/v1/chat/completions"
    assert "tools" not in json.loads(requests[0].data)


def test_urlopen_refuses_redirect_and_loopback_bypasses_proxy(monkeypatch):
    handlers_seen = []
    class RecordingOpener:
        def open(self, request, *, timeout):
            return request.full_url
    def build(*handlers):
        handlers_seen.append(handlers)
        return RecordingOpener()
    # The autouse fixture fences the outward seam; call the original seam,
    # backed by a dummy opener, so no requests leave the process.
    monkeypatch.setattr(llm_client, "build_opener", build)
    for url in ("http://127.0.0.1:11434/v1", "https://api.example.invalid/v1"):
        req = Request(url, b"private-fixture", {"Authorization": "Bearer " + KEY})
        assert URL_OPEN(req, timeout=1) == url
        guard = next(h for h in handlers_seen[-1] if isinstance(h, llm_client._NoRedirect))
        assert guard.redirect_request(req, None, 307, "", {}, "https://elsewhere.invalid/") is None
    assert any(isinstance(h, ProxyHandler) and h.proxies == {} for h in handlers_seen[0])
    assert not any(isinstance(h, ProxyHandler) for h in handlers_seen[1])


URL_OPEN = llm_client.urlopen


class MemorySettings:
    def __init__(self):
        self.data = {}
    def setValue(self, key, value):
        self.data[key] = value
    def value(self, key, default=None):
        return self.data.get(key, default)
    def remove(self, key):
        self.data.pop(key, None)


def test_settings_scope_env_and_plaintext_opt_in():
    store = MemorySettings()
    saved = AISettings("deepseek", "https://trusted.invalid/v1", "from-form", KEY, 30)
    save_settings(saved, store)
    assert KEY not in repr(store.data) and KEY not in repr(saved)
    save_settings(saved, store, remember_key=True)
    assert load_settings(store, environ={}) == saved
    edited = load_settings(store, environ={"ESP32CUBEMX_AI_MODEL": "new-model"})
    assert edited.model == "new-model" and edited.api_key == KEY
    for backend in ("kimi", "ollama"):
        assert load_settings(store, provider=backend, environ={}).api_key == ""
    redirected = {"ESP32CUBEMX_AI_BASE_URL": "https://different.invalid/a"}
    assert load_settings(store, environ=redirected).api_key == ""
    redirected["ESP32CUBEMX_AI_KEY"] = "explicit-env-key"
    assert resolve_settings(saved, environ=redirected).api_key == "explicit-env-key"
    assert "explicit-env-key" not in repr(store.data)
    assert load_settings(store, environ={"ESP32CUBEMX_AI_KEY": ""}).api_key == ""
    save_settings(replace(saved, api_key=""), store)  # no accidental delete on blank
    assert load_settings(store, environ={}).api_key == KEY
    save_settings(replace(saved, base_url="https://new-origin.invalid"), store)
    assert load_settings(store, environ={}).api_key == ""
    save_settings(saved, store, remember_key=True)
    save_settings(saved, store, remember_key=False)
    assert load_settings(store, environ={}).api_key == ""


def test_presets_and_headless_import():
    assert set(PROVIDERS) == {"deepseek", "qwen", "kimi", "glm", "ollama", "openai", "gemini", "custom"}
    assert PROVIDERS["gemini"].base_url == "https://generativelanguage.googleapis.com/v1beta/openai/"
    store = MemorySettings()
    save_settings(AISettings("codex-cli"), store)
    assert load_settings(store, environ={"ESP32CUBEMX_AI_KEY": KEY}).api_key == ""
    proc = subprocess.run([sys.executable, "-c", "import sys; from esp32cubemx.ai.settings import load_settings; "
                           "from esp32cubemx.ai import llm_client; load_settings(environ={}); "
                           "assert not any(k == 'PySide6' or k.startswith('PySide6.') for k in sys.modules)"],
                          capture_output=True, text=True, timeout=10)
    assert proc.returncode == 0, proc.stderr
