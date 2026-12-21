"""Provider-scoped settings. The CLI/HTTP core never needs to import Qt."""
from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Protocol

from .providers import CLI_PROVIDERS, PROVIDERS


class SettingsStore(Protocol):
    """Only the subset of QSettings used below; easy to substitute in tests."""
    def value(self, key: str, default: object = None) -> object: ...
    def setValue(self, key: str, value: object) -> None: ...
    def remove(self, key: str) -> None: ...


def _known(provider: str) -> bool:
    return provider in PROVIDERS or provider in CLI_PROVIDERS


@dataclass(frozen=True)
class AISettings:
    provider: str = "deepseek"
    base_url: str = ""
    model: str = ""
    api_key: str = field(default="", repr=False)
    timeout: float = 60.0

    def __post_init__(self) -> None:
        if not _known(self.provider):
            raise ValueError("未识别的 AI 后端。")
        preset = PROVIDERS.get(self.provider)
        if preset:
            if not self.base_url:
                object.__setattr__(self, "base_url", preset.base_url)
            if not self.model:
                object.__setattr__(self, "model", preset.model)
        if isinstance(self.timeout, bool) or not isinstance(self.timeout, (int, float)) or not math.isfinite(self.timeout) or not 0 < self.timeout <= 600:
            raise ValueError("AI 请求超时须大于 0 秒且不超过 600 秒。")


def qt_settings() -> SettingsStore:
    """Explicit desktop adapter. Importing this module does not import PySide6."""
    from PySide6.QtCore import QSettings
    return QSettings("EspressifCommunity", "ESP32CubeMX")


def _endpoint_key(url: str) -> str:
    # Do not reuse stored credentials at a different endpoint (even on one host).
    return url.strip().rstrip("/")


def resolve_settings(settings: AISettings, *, environ: Mapping[str, str] | None = None) -> AISettings:
    """Apply env overrides to an in-memory copy only, never to the store."""
    if settings.provider in CLI_PROVIDERS:
        return settings  # the CLI authenticates itself
    env = os.environ if environ is None else environ
    base = (env.get("ESP32CUBEMX_AI_BASE_URL") or settings.base_url).strip()
    model = (env.get("ESP32CUBEMX_AI_MODEL") or settings.model).strip()
    same_endpoint = _endpoint_key(base) == _endpoint_key(settings.base_url)
    key = env.get("ESP32CUBEMX_AI_KEY", settings.api_key if same_endpoint else "")
    return replace(settings, base_url=base, model=model, api_key=key)


def load_settings(store: SettingsStore | None = None, *, environ: Mapping[str, str] | None = None,
                  provider: str | None = None) -> AISettings:
    """Load one backend; no store => headless preset + env (no Qt or filesystem)."""
    selected = provider if provider is not None else str(store.value("ai/backend", "deepseek") if store is not None else "deepseek")
    if not _known(selected):
        raise ValueError("未识别的 AI 后端。")
    if store is None or selected in CLI_PROVIDERS:
        return resolve_settings(AISettings(provider=selected), environ=environ)
    root = f"ai/providers/{selected}/"
    base = str(store.value(root + "base_url", "") or "")
    model = str(store.value(root + "model", "") or "")
    key = str(store.value(root + "key", "") or "")
    try:
        timeout = float(store.value(root + "timeout", 60.0))
    except (TypeError, ValueError):
        raise ValueError("AI 请求超时无效。") from None
    return resolve_settings(AISettings(selected, base, model, key, timeout), environ=environ)


def save_settings(settings: AISettings, store: SettingsStore, *, remember_key: bool | None = None) -> None:
    """Save only form values. Plaintext key storage is opt-in; environment values are not read here.

    True saves the form key, False deletes it, None leaves it unchanged unless
    the endpoint changed. Use load_settings(..., environ={}) for form editing.
    """
    selected = settings.provider
    store.setValue("ai/backend", selected)
    if selected in CLI_PROVIDERS:
        return
    root = f"ai/providers/{selected}/"
    old_base = str(store.value(root + "base_url", PROVIDERS[selected].base_url) or "")
    if remember_key is False or _endpoint_key(old_base) != _endpoint_key(settings.base_url):
        store.remove(root + "key")
    if remember_key is True:
        if settings.api_key:
            store.setValue(root + "key", settings.api_key)
        else:
            store.remove(root + "key")
    for name in ("base_url", "model", "timeout"):
        store.setValue(root + name, getattr(settings, name))
