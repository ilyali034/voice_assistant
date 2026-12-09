"""Provider catalog and secure API-key storage."""
from __future__ import annotations

import os
from typing import Any

import keyring


KEYRING_SERVICE = "voice-assistant.llm-provider"
PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "openai": {"label": "OpenAI", "base_url": "https://api.openai.com/v1"},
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


def save_provider_api_key(provider: str, api_key: str) -> None:
    if provider not in PROVIDER_PRESETS:
        raise ValueError(f"Unknown provider: {provider}")
    value = api_key.strip()
    if not value:
        raise ValueError("API key must not be empty")
    try:
        keyring.set_password(KEYRING_SERVICE, provider, value)
    except Exception as exc:
        raise RuntimeError(
            "Could not store the API key in the operating system credential store"
        ) from exc


def get_provider_api_key(provider: str) -> str:
    """Read from OS credential storage, then allow an environment fallback."""
    try:
        stored = keyring.get_password(KEYRING_SERVICE, provider)
    except Exception:
        stored = None
    if stored:
        return stored
    return os.environ.get("ASSISTANT_LLM_API_KEY", "").strip()


def delete_provider_api_key(provider: str) -> None:
    try:
        keyring.delete_password(KEYRING_SERVICE, provider)
    except keyring.errors.PasswordDeleteError:
        return
    except Exception as exc:
        raise RuntimeError("Could not remove the API key from the credential store") from exc


def provider_connection_status(provider: str) -> dict[str, Any]:
    configured = bool(get_provider_api_key(provider))
    return {
        "provider": provider,
        "configured": configured,
        "credential_source": "keyring_or_environment" if configured else None,
    }
