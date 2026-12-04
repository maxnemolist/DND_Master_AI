"""OpenAI-compatible client for VEGA API and AionLabs models."""
import json
import logging
import os
import time
from typing import Any, cast

import httpx

logger = logging.getLogger(__name__)
DEFAULT_BASE_URL = "https://api.vega.chat/api/v1"
DEFAULT_MODEL = "aion-labs/aion-3.5-mini"


class AIProviderUnavailableError(RuntimeError):
    """Raised when the configured AI provider cannot be reached or used."""


# Backward-compatible aliases for older RealmAI extensions.
OllamaUnavailableError = AIProviderUnavailableError


class LLMParseError(ValueError):
    """Raised when an LLM response cannot be parsed as JSON."""

    def __init__(self, reason: str, *, raw_response: str, model: str,
                 messages: list[dict[str, Any]]) -> None:
        super().__init__(reason)
        self.reason = reason
        self.raw_response = raw_response
        self.model = model
        self.messages = messages


class AIClient:
    """Shared OpenAI-compatible client; VEGA is the gateway, Aion is the model."""

    DEFAULT_URL = DEFAULT_BASE_URL
    DEFAULT_MODEL = DEFAULT_MODEL
    DEFAULT_TIMEOUT = 180.0
    THINKING_TIMEOUT = 600.0

    def __init__(self, base_url: str | None = None,
                 timeout: float = DEFAULT_TIMEOUT,
                 simulation_mode: bool = False) -> None:
        self._base_url = (
            base_url or os.getenv("VEGA_BASE_URL") or DEFAULT_BASE_URL
        ).strip().rstrip("/")
        self._model = (os.getenv("VEGA_MODEL") or DEFAULT_MODEL).strip()
        self._simulation_mode = simulation_mode
        self._api_key = (
            os.getenv("VEGA_API_KEY")
            or os.getenv("OPENROUTER_API_KEY")
            or os.getenv("OPENAI_API_KEY")
            or ""
        ).strip()
        if not self._api_key:
            raise AIProviderUnavailableError(
                "Не задан API-ключ VEGA. Добавь VEGA_API_KEY в локальный .env."
            )
        # VEGA is reachable directly from the host, while the configured
        # system HTTPS proxy may stall TLS handshakes to api.vega.chat.
        # Bypass environment proxies for this provider client only; VK
        # Long Poll and other requests keep their existing proxy behavior.
        self._client = httpx.Client(
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
            timeout=httpx.Timeout(timeout, connect=15.0),
            trust_env=False,
        )

    def chat_text(self, model: str, messages: list[dict[str, Any]],
                  temperature: float = 0.7,
                  max_tokens: int | None = None,
                  timeout: float | None = None,
                  response_format: dict[str, Any] | None = None,
                  reasoning_effort: str | None = None) -> str:
        """Call Chat Completions and return assistant text."""
        if self._simulation_mode:
            temperature = 0.0
        effective_model = model or self._model
        if effective_model in {"qwen3.5:4b", "qwen3.5:9b"}:
            logger.warning(
                "Ignoring legacy local Ollama model %s; using VEGA model %s",
                effective_model, self._model,
            )
            effective_model = self._model

        payload: dict[str, Any] = {
            "model": effective_model,
            "messages": messages,
            "temperature": temperature,
            "stream": False,
        }
        if max_tokens is not None and max_tokens > 0:
            payload["max_tokens"] = max_tokens
        if response_format is not None:
            payload["response_format"] = response_format

        # Aion 3.5 / 3.5 Mini spend the same max_tokens budget on reasoning
        # first and visible content second. The provider defaults to "high",
        # which can consume small JSON budgets before emitting any content.
        # Use "low" for interactive game turns; advanced users can override
        # this with VEGA_REASONING_EFFORT=high|max in their local .env.
        if effective_model in {"aion-labs/aion-3.5", "aion-labs/aion-3.5-mini"}:
            effort = (
                reasoning_effort
                or os.getenv("VEGA_REASONING_EFFORT")
                or "low"
            ).strip().lower()
            if effort not in {"low", "high", "max"}:
                raise ValueError(
                    "VEGA_REASONING_EFFORT для Aion 3.5 должен быть low, high или max."
                )
            payload["reasoning_effort"] = effort

        request_timeout = httpx.Timeout(
            timeout if timeout is not None else self.DEFAULT_TIMEOUT,
            connect=15.0,
        )
        start = time.monotonic()
        try:
            response = self._client.post(
                f"{self._base_url}/chat/completions",
                json=payload,
                timeout=request_timeout,
            )
            response.raise_for_status()
        except httpx.ConnectError as exc:
            logger.exception("VEGA API connection failed at %s", self._base_url)
            raise AIProviderUnavailableError(
                f"Не удалось подключиться к AI API: {self._base_url}"
            ) from exc
        except httpx.TimeoutException as exc:
            logger.exception("VEGA API timeout at %s", self._base_url)
            raise AIProviderUnavailableError(
                f"Превышено время ожидания ответа AI API: {self._base_url}"
            ) from exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            body = (exc.response.text or "")[:1200]
            logger.error("VEGA API HTTP %s: %s", status, body)
            raise AIProviderUnavailableError(
                f"VEGA API вернул HTTP {status}: {body}"
            ) from exc
        except httpx.HTTPError as exc:
            logger.exception("VEGA API transport error")
            raise AIProviderUnavailableError(
                f"Ошибка соединения с VEGA API: {exc}"
            ) from exc

        elapsed = time.monotonic() - start
        try:
            data = response.json()
        except ValueError as exc:
            raise AIProviderUnavailableError(
                "VEGA API вернул ответ, который не является JSON."
            ) from exc
        choices = data.get("choices") if isinstance(data, dict) else None
        if not isinstance(choices, list) or not choices:
            raise AIProviderUnavailableError(
                f"VEGA API не вернул choices: {str(data)[:1000]}"
            )
        choice = choices[0] if isinstance(choices[0], dict) else {}
        message = choice.get("message", {})
        content = message.get("content", "") if isinstance(message, dict) else ""
        if isinstance(content, list):
            content = "".join(
                str(part.get("text", ""))
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            )
        if not isinstance(content, str):
            content = str(content or "")
        logger.info("AI model=%s time=%.1fs response_chars=%d",
                    effective_model, elapsed, len(content))
        if os.getenv("REALM_LLM_DEBUG"):
            prompt_chars = sum(len(str(m.get("content", ""))) for m in messages)
            logger.debug("AI io model=%s prompt_chars=%d response_chars=%d",
                         effective_model, prompt_chars, len(content))
        if not content.strip():
            raise AIProviderUnavailableError(
                f"Модель {model or self._model} вернула пустой ответ "
                f"(finish_reason={choice.get('finish_reason', 'unknown')})."
            )
        return content

    def chat_json(self, model: str, messages: list[dict[str, Any]],
                  temperature: float = 0.7, think: bool = False,
                  num_predict: int = -1, num_ctx: int = 16384,
                  thinking_budget: int | None = None,
                  keep_alive: str | None = None,
                  timeout: float | None = None,
                  reasoning_effort: str | None = None) -> dict[str, Any]:
        """Call the model in JSON mode and return a parsed object.

        Legacy transport arguments remain accepted for call-site compatibility.
        VEGA uses response_format; Aion 3.5 Mini has built-in reasoning.
        """
        del num_ctx, keep_alive
        max_tokens = num_predict if num_predict > 0 else None
        if max_tokens is None and thinking_budget is not None:
            max_tokens = thinking_budget
        content = self.chat_text(
            model=model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=timeout or (self.THINKING_TIMEOUT if think else None),
            response_format={"type": "json_object"},
            reasoning_effort=reasoning_effort,
        )
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError as exc:
            stripped = content.strip()
            fence = chr(96) * 3
            if stripped.startswith(fence):
                stripped = stripped.split("\n", 1)[-1]
                if stripped.endswith(fence):
                    stripped = stripped[:-3]
                try:
                    parsed = json.loads(stripped.strip())
                except json.JSONDecodeError:
                    parsed = None
            else:
                parsed = None
            if parsed is None:
                raise LLMParseError(
                    f"LLM returned non-JSON content (model={model}): {exc}",
                    raw_response=content, model=model, messages=messages,
                ) from exc
        if not isinstance(parsed, dict):
            raise LLMParseError(
                f"LLM returned {type(parsed).__name__}, expected a JSON object",
                raw_response=content, model=model, messages=messages,
            )
        return cast(dict[str, Any], parsed)


# Backward compatibility for existing RealmAI imports and typed fields.
OllamaClient = AIClient
