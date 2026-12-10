"""Provider catalog and secure API-key storage."""
from __future__ import annotations

import json
import os
import re
from typing import Any

import keyring


KEYRING_SERVICE = "voice-assistant.llm-provider"
PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "openai": {"label": "OpenAI", "base_url": "https://api.openai.com/v1"},
    "anthropic": {"label": "Anthropic", "base_url": "https://api.anthropic.com"},
    "openrouter": {"label": "OpenRouter", "base_url": "https://openrouter.ai/api/v1"},
    "deepseek": {"label": "DeepSeek", "base_url": "https://api.deepseek.com/v1"},
    "groq": {"label": "Groq", "base_url": "https://api.groq.com/openai/v1"},
    "together": {"label": "Together AI", "base_url": "https://api.together.xyz/v1"},
    "mistral": {"label": "Mistral", "base_url": "https://api.mistral.ai/v1"},
    "gemini": {"label": "Google Gemini (OpenAI-compatible)", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai"},
    "custom": {"label": "Custom OpenAI-compatible endpoint", "base_url": ""},
}


def list_provider_presets() -> list[dict[str, str]]:
    return [
        {"id": provider_id, **details}
        for provider_id, details in PROVIDER_PRESETS.items()
    ]


def _profile_account(provider: str, profile_id: str = "default") -> str:
    if provider not in PROVIDER_PRESETS:
        raise ValueError(f"Unknown provider: {provider}")
    profile_id = profile_id.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", profile_id):
        raise ValueError("Profile ID must contain 1-40 lowercase letters, digits, '_' or '-'")
    return f"{provider}:{profile_id}"


def list_provider_profiles(provider: str) -> list[dict[str, str]]:
    account = f"profiles:{provider}"
    try:
        raw = keyring.get_password(KEYRING_SERVICE, account)
        profiles = json.loads(raw) if raw else []
    except Exception:
        profiles = []
    if not isinstance(profiles, list):
        profiles = []
    return [
        {"id": item["id"], "label": item.get("label", item["id"])}
        for item in profiles
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    ]


def save_provider_profile(provider: str, profile_id: str, api_key: str, label: str | None = None) -> None:
    profile_id = profile_id.strip().lower()
    account = _profile_account(provider, profile_id)
    value = api_key.strip()
    if not value:
        raise ValueError("API key must not be empty")
    try:
        keyring.set_password(KEYRING_SERVICE, account, value)
        profiles = list_provider_profiles(provider)
        item = next((p for p in profiles if p["id"] == profile_id), None)
        if item is None:
            profiles.append({"id": profile_id, "label": (label or profile_id).strip()[:80]})
        elif label:
            item["label"] = label.strip()[:80]
        keyring.set_password(KEYRING_SERVICE, f"profiles:{provider}", json.dumps(profiles))
    except Exception as exc:
        raise RuntimeError("Could not store the API profile in the operating system credential store") from exc


def save_provider_api_key(provider: str, api_key: str, profile_id: str = "default") -> None:
    if provider not in PROVIDER_PRESETS:
        raise ValueError(f"Unknown provider: {provider}")
    value = api_key.strip()
    if not value:
        raise ValueError("API key must not be empty")
    try:
        keyring.set_password(KEYRING_SERVICE, _profile_account(provider, profile_id), value)
    except Exception as exc:
        raise RuntimeError(
            "Could not store the API key in the operating system credential store"
        ) from exc


def get_provider_api_key(provider: str, profile_id: str = "default") -> str:
    """Read from OS credential storage, then allow an environment fallback."""
    try:
        stored = keyring.get_password(KEYRING_SERVICE, _profile_account(provider, profile_id))
    except Exception:
        stored = None
    if stored:
        return stored
    return os.environ.get("ASSISTANT_LLM_API_KEY", "").strip()


def delete_provider_api_key(provider: str, profile_id: str = "default") -> None:
    try:
        keyring.delete_password(KEYRING_SERVICE, _profile_account(provider, profile_id))
    except keyring.errors.PasswordDeleteError:
        return
    except Exception as exc:
        raise RuntimeError("Could not remove the API key from the credential store") from exc


def delete_provider_profile(provider: str, profile_id: str) -> None:
    profile_id = profile_id.strip().lower()
    if profile_id == "default":
        raise ValueError("The default profile cannot be deleted; remove or replace its key instead")
    delete_provider_api_key(provider, profile_id)
    profiles = [p for p in list_provider_profiles(provider) if p["id"] != profile_id]
    try:
        keyring.set_password(KEYRING_SERVICE, f"profiles:{provider}", json.dumps(profiles))
    except Exception as exc:
        raise RuntimeError("Could not update provider profile metadata") from exc


def provider_connection_status(provider: str, profile_id: str = "default") -> dict[str, Any]:
    configured = bool(get_provider_api_key(provider, profile_id))
    return {
        "provider": provider,
        "configured": configured,
        "credential_source": "keyring_or_environment" if configured else None,
    }


def build_response_engine(settings: dict[str, Any]):
    """Construct the selected provider without exposing credentials in settings."""
    from .ollama_engine import OllamaResponseEngine
    from .provider_engine import OpenAICompatibleResponseEngine
    from .anthropic_engine import AnthropicResponseEngine

    provider = str(settings.get("provider", os.environ.get("ASSISTANT_LLM_PROVIDER", "ollama"))).casefold()
    model = str(settings.get("model", os.environ.get("ASSISTANT_MODEL", "llama3.2")))
    lang = str(settings.get("lang", "ru"))
    timeout = float(settings.get("timeout", os.environ.get("ASSISTANT_LLM_TIMEOUT_S", "120")))

    if provider == "ollama":
        return OllamaResponseEngine(
            model=model,
            base_url=str(settings.get("base_url") or os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434")),
            timeout=timeout,
            lang=lang,
        )

    preset = PROVIDER_PRESETS.get(provider)
    if preset is None:
        raise ValueError(f"Unsupported LLM provider: {provider}")
    base_url = str(settings.get("base_url") or preset["base_url"])
    api_key = get_provider_api_key(provider, str(settings.get("profile_id", "default")))
    if not api_key and provider != "custom":
        raise ValueError(f"No API key configured for provider '{provider}'. Add it in LLM settings.")
    if provider == "anthropic":
        return AnthropicResponseEngine(
            model=model,
            base_url=base_url,
            api_key=api_key,
            timeout=timeout,
            lang=lang,
        )
    return OpenAICompatibleResponseEngine(
        provider=provider,
        model=model,
        base_url=base_url,
        api_key=api_key,
        timeout=timeout,
        lang=lang,
    )
