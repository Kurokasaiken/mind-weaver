#!/usr/bin/env python3
"""Provider dispatch abstraction for the public portfolio edition.

The module exposes one `call_model()` interface across two transport families:

- OpenAI-compatible REST APIs, plus Anthropic's Messages API.
- Browser-session providers through the local web-adapter/browser-runtime layer.

Only non-secret endpoint metadata is stored here. Credentials are read from the
process environment or a repository-local `.env` file and are never written by
this module.
"""

import os
import sys
import time
from pathlib import Path
from typing import Dict, List, Tuple

import requests
from dotenv import load_dotenv

# Load .env so API keys are available to callers of this module.
# Resolution order: MW_ENV env var → repository-root .env.
_env_candidates = [
    os.environ.get("MW_ENV"),
    str(Path(__file__).resolve().parent.parent / ".env"),
]
for _p in _env_candidates:
    if _p and Path(_p).is_file():
        load_dotenv(_p)
        break

try:
    from web_adapters import get_adapter
    WEB_ADAPTERS_AVAILABLE = True
except ImportError:
    WEB_ADAPTERS_AVAILABLE = False


PROVIDERS = {
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "api_key_env": ["OPENROUTER_API_KEY"],
        "models": ["openrouter/free"],
        "transport": "api",
        "privacy_tier": "no-private",
    },
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "api_key_env": ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
        "models": ["gemini-2.5-flash"],
        "transport": "api",
    },
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "api_key_env": ["GROQ_API_KEY"],
        "models": ["openai/gpt-oss-120b"],
        "transport": "api",
    },
    "anthropic": {
        "base_url": "https://api.anthropic.com/v1",
        "api_key_env": ["ANTHROPIC_API_KEY"],
        "models": ["claude-haiku-4-5-20251001"],
        "transport": "api",
    },
    # Browser-session providers. These entries contain no credentials; session
    # material, when an operator explicitly creates it, lives under gitignored
    # .mw/providers/.
    "chatgpt": {
        "transport": "web",
        "session_path": ".mw/providers/sessions/chatgpt.yaml",
        "models": ["web-default"],
    },
    "claude": {
        "transport": "web",
        "session_path": ".mw/providers/sessions/claude.yaml",
        "models": ["web-default"],
    },
    "gemini-web": {
        "transport": "web",
        "session_path": ".mw/providers/sessions/gemini.yaml",
        "adapter": "gemini",
        "models": ["web-default"],
    },
    "grok": {
        "transport": "web",
        "session_path": ".mw/providers/sessions/grok.yaml",
        "models": ["web-default"],
    },
    "deepseek": {
        "transport": "web",
        "session_path": ".mw/providers/sessions/deepseek.yaml",
        "models": ["web-default"],
    },
}

_MODELS_CACHE: Dict[str, Tuple[List[str], float]] = {}
_CACHE_TTL_SECONDS = 600


def get_provider_config(provider_name: str) -> Dict:
    if provider_name not in PROVIDERS:
        raise ValueError(f"Unknown provider: {provider_name}")
    return PROVIDERS[provider_name]


def get_provider_api_key(provider_name: str) -> str:
    config = get_provider_config(provider_name)
    env_vars = config.get("api_key_env", [])
    if isinstance(env_vars, str):
        env_vars = [env_vars]

    for env_var in env_vars:
        api_key = os.environ.get(env_var)
        if api_key:
            return api_key
    raise ValueError(
        f"API key not found for {provider_name}: none of {env_vars} set"
    )


def get_base_url(provider_name: str) -> str:
    config = get_provider_config(provider_name)
    env_key = f"{provider_name.upper().replace('-', '_')}_BASE_URL"
    return os.environ.get(env_key) or config["base_url"]


def get_available_providers() -> List[str]:
    available = []
    for provider_name, config in PROVIDERS.items():
        if config.get("transport") != "api":
            continue
        try:
            get_provider_api_key(provider_name)
            available.append(provider_name)
        except (ValueError, KeyError):
            continue
    return available


def _is_cache_fresh(provider_name: str) -> bool:
    cached = _MODELS_CACHE.get(provider_name)
    if not cached:
        return False
    models, timestamp = cached
    return time.time() - timestamp < _CACHE_TTL_SECONDS


def _cache_models(provider_name: str, models: List[str]) -> None:
    _MODELS_CACHE[provider_name] = (models, time.time())


def _fetch_openai_compatible_models(provider_name: str) -> List[str]:
    api_key = get_provider_api_key(provider_name)
    base_url = get_base_url(provider_name)
    headers = {"Authorization": f"Bearer {api_key}"}
    response = requests.get(f"{base_url}/models", headers=headers, timeout=15)
    response.raise_for_status()
    data = response.json()
    models = []
    if "data" in data:
        for model in data["data"]:
            model_id = model.get("id")
            if model_id:
                # Some OpenAI-compatible endpoints prefix IDs with "models/".
                if model_id.startswith("models/"):
                    model_id = model_id[len("models/"):]
                models.append(model_id)
    return models


def _resolve_from_available(
    provider_name: str, preferred: str, available: List[str]
) -> str:
    if not available:
        return preferred
    if preferred in available:
        return preferred

    # The configured `models` list is an allowlist. Fuzzy fallback may not
    # escape it, because provider catalogs can contain models with different
    # cost or privacy properties.
    whitelist = PROVIDERS.get(provider_name, {}).get("models", [])
    if whitelist:
        if preferred in whitelist:
            return preferred
        preferred_lower = preferred.lower().replace("-", "").replace("/", "")
        for allowed in whitelist:
            normalized = allowed.lower().replace("-", "").replace("/", "")
            if preferred_lower in normalized or normalized in preferred_lower:
                return allowed
        return whitelist[0]

    preferred_lower = preferred.lower().replace("-", "").replace("/", "")
    for model in available:
        normalized = model.lower().replace("-", "").replace("/", "")
        if preferred_lower in normalized or normalized in preferred_lower:
            return model
    return available[0]


def _fetch_anthropic_models(api_key: str) -> List[str]:
    headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
    response = requests.get(
        "https://api.anthropic.com/v1/models",
        headers=headers,
        timeout=15,
    )
    if response.status_code == 200:
        data = response.json()
        return [m.get("id") for m in data.get("data", []) if m.get("id")]
    return []


def fetch_available_models(provider_name: str) -> List[str]:
    if _is_cache_fresh(provider_name):
        return _MODELS_CACHE[provider_name][0]

    if provider_name == "anthropic":
        try:
            models = _fetch_anthropic_models(get_provider_api_key(provider_name))
            _cache_models(provider_name, models)
            return models
        except (requests.RequestException, ValueError):
            return get_provider_config(provider_name)["models"]

    try:
        models = _fetch_openai_compatible_models(provider_name)
        _cache_models(provider_name, models)
        return models
    except (requests.RequestException, ValueError):
        return get_provider_config(provider_name)["models"]


def resolve_model(provider_name: str, preferred_model: str) -> str:
    available = fetch_available_models(provider_name)
    resolved = _resolve_from_available(provider_name, preferred_model, available)
    if resolved != preferred_model:
        print(
            f"[{provider_name}] resolve_model: preferred model '{preferred_model}' not found; "
            f"using fallback '{resolved}'",
            file=sys.stderr,
        )
    return resolved


def _call_openai_compatible(
    provider_name: str,
    model: str,
    messages: List[Dict],
    max_tokens: int,
    timeout: int,
) -> Dict:
    api_key = get_provider_api_key(provider_name)
    base_url = get_base_url(provider_name)
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
    }

    backoff_delays = [2, 4, 8, 16]
    last_error = None

    for attempt, delay in enumerate([0] + backoff_delays):
        if delay:
            time.sleep(delay)
        try:
            response = requests.post(
                f"{base_url}/chat/completions",
                headers=headers,
                json=payload,
                timeout=timeout,
            )
            if response.status_code == 429:
                last_error = "rate_limit (429)"
                continue
            response.raise_for_status()
            data = response.json()
            message = data["choices"][0].get("message", {})
            # Some reasoning-oriented endpoints return the final answer in
            # reasoning_content rather than content.
            content = (
                message.get("content")
                or message.get("refusal")
                or message.get("reasoning_content")
                or ""
            )
            return {
                "success": True,
                "provider": provider_name,
                "model": model,
                "content": content,
                "usage": data.get("usage", {}),
            }
        except requests.RequestException as e:
            last_error = str(e)
            continue

    return {
        "success": False,
        "provider": provider_name,
        "model": model,
        "error": last_error or "unknown error after retries",
    }


def _call_anthropic(
    model: str,
    messages: List[Dict],
    max_tokens: int,
    timeout: int,
) -> Dict:
    api_key = get_provider_api_key("anthropic")
    headers = {
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }

    system = None
    anthropic_messages = []
    for msg in messages:
        if msg.get("role") == "system" and system is None:
            system = msg.get("content")
        elif msg.get("role") in ("user", "assistant"):
            anthropic_messages.append({
                "role": msg.get("role"),
                "content": [{"type": "text", "text": msg.get("content", "")}],
            })

    payload = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": anthropic_messages,
    }
    if system:
        payload["system"] = system

    backoff_delays = [2, 4, 8, 16]
    last_error = None

    for attempt, delay in enumerate([0] + backoff_delays):
        if delay:
            time.sleep(delay)
        try:
            response = requests.post(
                "https://api.anthropic.com/v1/messages",
                headers=headers,
                json=payload,
                timeout=timeout,
            )
            if response.status_code == 429:
                last_error = "rate_limit (429)"
                continue
            response.raise_for_status()
            data = response.json()
            content = data["content"][0]["text"]
            return {
                "success": True,
                "provider": "anthropic",
                "model": model,
                "content": content,
                "usage": data.get("usage", {}),
            }
        except requests.RequestException as e:
            last_error = str(e)
            continue

    return {
        "success": False,
        "provider": "anthropic",
        "model": model,
        "error": last_error or "unknown error after retries",
    }


def _call_web_provider(
    provider_name: str,
    model: str,
    messages: List[Dict],
    max_tokens: int,
    timeout: int,
) -> Dict:
    """Call a web-based provider using browser-runtime adapters."""
    if not WEB_ADAPTERS_AVAILABLE:
        return {
            "success": False,
            "provider": provider_name,
            "model": model,
            "error": "web_adapters module not available",
        }

    config = get_provider_config(provider_name)
    session_ref = config.get("session_path", f".mw/providers/sessions/{provider_name}.yaml")
    session_path = Path(session_ref)
    if not session_path.is_absolute():
        session_path = Path(__file__).resolve().parent.parent / session_path

    if not session_path.exists():
        return {
            "success": False,
            "provider": provider_name,
            "model": model,
            "error": f"session file not found: {session_ref}",
        }

    try:
        adapter_factory = get_adapter(config.get("adapter", provider_name))
        adapter = adapter_factory(session_path)

        # Web adapters currently accept a single prompt rather than a typed
        # multi-turn message list.
        user_content = ""
        for msg in messages:
            if msg.get("role") == "user":
                user_content = msg.get("content", "")
                break
        if not user_content:
            user_content = "\n\n".join(
                f"{msg.get('role', '')}: {msg.get('content', '')}" for msg in messages
            )

        result = adapter.execute(prompt=user_content, timeout=timeout, max_retries=2)

        if result.status == "success":
            return {
                "success": True,
                "provider": provider_name,
                "model": model,
                "content": result.text,
                "usage": result.metadata,
            }

        error_msg = result.error or f"web adapter failed with status: {result.status}"
        debug_info = result.metadata.get("debug_artifacts", {})
        if debug_info:
            error_msg += f" | Debug: {debug_info}"
        return {
            "success": False,
            "provider": provider_name,
            "model": model,
            "error": error_msg,
        }
    except Exception as e:
        return {
            "success": False,
            "provider": provider_name,
            "model": model,
            "error": f"web adapter exception: {str(e)}",
        }


def _dispatch(
    provider_name: str,
    model: str,
    messages: List[Dict],
    max_tokens: int,
    timeout: int,
) -> Dict:
    config = get_provider_config(provider_name)
    transport = config.get("transport", "api")

    if transport == "web":
        return _call_web_provider(provider_name, model, messages, max_tokens, timeout)

    try:
        resolved_model = resolve_model(provider_name, model)
        if provider_name == "anthropic":
            return _call_anthropic(resolved_model, messages, max_tokens, timeout)
        return _call_openai_compatible(
            provider_name, resolved_model, messages, max_tokens, timeout
        )
    except ValueError as e:
        return {
            "success": False,
            "provider": provider_name,
            "model": model,
            "error": str(e),
        }


def call_model(
    provider_name: str,
    model: str,
    messages: List[Dict],
    max_tokens: int = 4096,
    timeout: int = 60,
) -> Dict:
    """Dispatch with quota cooldown.

    A provider/model in cooldown is skipped without a probe call. A
    quota-classified failure writes `cooldown_until` to `.mw/quota-state.json`;
    a success clears any stale entry for that provider/model.
    """
    try:
        import quota_state
    except ImportError:
        quota_state = None

    if quota_state is not None:
        remaining = quota_state.cooldown_remaining(provider_name, model)
        if remaining > 0:
            return {
                "success": False,
                "provider": provider_name,
                "model": model,
                "cooldown": True,
                "error": f"cooldown: {int(remaining)}s remaining "
                         f"(see .mw/quota-state.json)",
            }

    result = _dispatch(provider_name, model, messages, max_tokens, timeout)

    if quota_state is not None:
        if result.get("success"):
            quota_state.clear(provider_name, model)
        else:
            kind = quota_state.record_error(
                provider_name, model, str(result.get("error") or "")
            )
            if kind:
                result["cooldown_kind"] = kind
    return result
