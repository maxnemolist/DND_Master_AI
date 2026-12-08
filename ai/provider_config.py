"""Runtime-selectable AI provider configuration.

Non-secret settings live in data/ai_provider.json (ignored by Git).
Provider credentials stay in the local .env file and are never returned
by the admin API or written into the provider configuration JSON.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CONFIG_PATH = DATA_DIR / "ai_provider.json"
ENV_PATH = ROOT / ".env"

PROVIDER_DEFAULTS = {
    "ollama": {
        "label": "Ollama (локально)",
        "base_url": "http://localhost:11434",
        "model": "qwen3.5:4b",
        "key_env": None,
    },
    "vega": {
        "label": "ВЕГА API",
        "base_url": "https://api.vega.chat/api/v1",
        "model": "baidu/ernie-5.5-flash-preview:free",
        "key_env": "VEGA_API_KEY",
    },
    "opencode": {
        "label": "OpenCode (Zen)",
        "base_url": "https://opencode.ai/inference/openai/v1",
        "model": "deepseek-v4.1-flash-free",
        "key_env": "OPENCODE_API_KEY",
    },
    "openai_compatible": {
        "label": "Другой OpenAI-совместимый API",
        "base_url": "",
        "model": "",
        "key_env": "AI_API_KEY",
    },
}

_ALLOWED_PROVIDERS = frozenset(PROVIDER_DEFAULTS)


def _clean_provider(value: object) -> str:
    provider = str(value or "ollama").strip().lower()
    return provider if provider in _ALLOWED_PROVIDERS else "ollama"


def load_provider_settings() -> dict[str, str]:
    """Read public runtime settings. Safe to call before every model request."""
    stored: dict[str, Any] = {}
    try:
        if CONFIG_PATH.exists():
            candidate = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(candidate, dict):
                stored = candidate
    except (OSError, ValueError):
        # A corrupt admin settings file must never stop the VK bot from starting.
        stored = {}

    provider = _clean_provider(stored.get("provider") or os.getenv("AI_PROVIDER"))
    defaults = PROVIDER_DEFAULTS[provider]
    if provider == "vega":
        env_model = os.getenv("AI_MODEL") or os.getenv("VEGA_MODEL", "")
    elif provider == "opencode":
        env_model = os.getenv("AI_MODEL") or os.getenv("OPENCODE_MODEL", "")
    elif provider == "ollama":
        env_model = os.getenv("AI_MODEL") or os.getenv("OLLAMA_MODEL", "")
    else:
        env_model = os.getenv("AI_MODEL", "")
    model = str(stored.get("model") or env_model or defaults["model"]).strip()
    # Aion was only the temporary VEGA placeholder used by the first admin UI.
    # Migrate that untouched default to the ERNIE model verified for this project.
    if provider == "vega" and model == "aion-labs/aion-3.5-mini":
        model = defaults["model"]
    env_base_url = os.getenv("OLLAMA_HOST", "") if provider == "ollama" else ""
    base_url = str(stored.get("base_url") or env_base_url or defaults["base_url"]).strip().rstrip("/")

    return {
        "provider": provider,
        "model": model,
        "base_url": base_url,
        "label": defaults["label"],
        "key_env": str(defaults["key_env"] or ""),
    }


def get_provider_api_key(provider: str | None = None) -> str:
    """Return a provider key from the process environment or local .env."""
    selected = _clean_provider(provider or load_provider_settings()["provider"])
    key_name = PROVIDER_DEFAULTS[selected]["key_env"]
    if not key_name:
        return ""
    try:
        file_value = str(dotenv_values(ENV_PATH).get(key_name) or "").strip()
        if file_value:
            return file_value
    except OSError:
        pass
    return os.getenv(key_name, "").strip()


def has_provider_api_key(provider: str | None = None) -> bool:
    return bool(get_provider_api_key(provider))


def _write_env_value(key: str, value: str) -> None:
    """Update one .env value without disturbing other settings or comments."""
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
        raise ValueError("Недопустимое имя переменной окружения.")
    ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
    replacement = f"{key}={json.dumps(value, ensure_ascii=False)}"
    pattern = re.compile(rf"^\s*{re.escape(key)}\s*=")
    for index, line in enumerate(lines):
        if pattern.match(line):
            lines[index] = replacement
            break
    else:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(replacement)
    ENV_PATH.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    try:
        ENV_PATH.chmod(0o600)
    except OSError:
        pass


def save_provider_settings(
    provider: str,
    model: str,
    base_url: str,
    api_key: str = "",
) -> dict[str, str]:
    """Persist provider/model selection and optionally update its local key."""
    selected = _clean_provider(provider)
    if selected != str(provider or "").strip().lower():
        raise ValueError("Неизвестный провайдер ИИ.")

    model = str(model or "").strip()
    if not model or len(model) > 200:
        raise ValueError("Укажи название модели (не более 200 символов).")

    base_url = str(base_url or "").strip().rstrip("/")
    if selected == "ollama":
        base_url = base_url or PROVIDER_DEFAULTS["ollama"]["base_url"]
    elif selected in ("vega", "opencode"):
        base_url = base_url or PROVIDER_DEFAULTS[selected]["base_url"]

    if selected != "ollama":
        if not re.match(r"^https?://", base_url, flags=re.IGNORECASE):
            raise ValueError("Адрес API должен начинаться с http:// или https://.")
        if len(base_url) > 500:
            raise ValueError("Слишком длинный адрес API.")

    if api_key:
        if "\n" in api_key or "\r" in api_key:
            raise ValueError("Ключ API не должен содержать перевод строки.")
        key_env = PROVIDER_DEFAULTS[selected]["key_env"]
        if key_env:
            _write_env_value(str(key_env), api_key.strip())

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    payload = {"provider": selected, "model": model, "base_url": base_url}
    fd, temp_name = tempfile.mkstemp(prefix="ai_provider_", suffix=".json", dir=DATA_DIR)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temp_name, CONFIG_PATH)
    finally:
        try:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
        except OSError:
            pass
    return load_provider_settings()
