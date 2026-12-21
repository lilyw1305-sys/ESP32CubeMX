"""User-editable starting points, not a hard-coded list of available models."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ProviderPreset:
    id: str
    label: str
    base_url: str
    model: str
    requires_key: bool = True


PROVIDERS = {preset.id: preset for preset in (
    ProviderPreset("deepseek", "DeepSeek", "https://api.deepseek.com", "deepseek-flash"),
    ProviderPreset("qwen", "通义千问 / DashScope（北京）", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus"),
    ProviderPreset("kimi", "Kimi（月之暗面）", "https://api.moonshot.cn/v1", "kimi-k3.1-pro"),
    ProviderPreset("glm", "智谱 GLM", "https://open.bigmodel.cn/api/paas/v4", "glm-4.7-flash"),
    ProviderPreset("ollama", "Ollama（本机）", "http://127.0.0.1:11434/v1", "qwen3:8b", False),
    ProviderPreset("openai", "OpenAI", "https://api.openai.com/v1", "gpt-5.4-mini"),
    ProviderPreset("gemini", "Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai/", "gemini-helium"),
    # No guesses for a custom service: require a deliberate endpoint and model.
    ProviderPreset("custom", "自定义（OpenAI 兼容）", "", "", False),
)}
CLI_PROVIDERS = ("gemini-cli", "codex-cli")
