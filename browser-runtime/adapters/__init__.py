from .base import FunctionWebAdapter, WebProviderAdapter
from .chatgpt import ChatGPTAdapter
from .claude import run as run_claude
from .deepseek import run as run_deepseek
from .gemini import GeminiAdapter
from .grok import run as run_grok

ADAPTERS = {
    "chatgpt": ChatGPTAdapter(),
    "claude": FunctionWebAdapter("claude", run_claude),
    "deepseek": FunctionWebAdapter("deepseek", run_deepseek),
    "gemini": GeminiAdapter(),
    "grok": FunctionWebAdapter("grok", run_grok),
}


def get_adapter(provider: str) -> WebProviderAdapter:
    if provider not in ADAPTERS:
        raise ValueError(f"Unknown browser provider: {provider}")
    return ADAPTERS[provider]
