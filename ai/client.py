"""Local Ollama client using the native /api/chat endpoint."""

import json
import logging
import os
import time
from typing import Any, cast

import httpx

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "http://localhost:11434"
DEFAULT_MODEL = "qwen3.5:4b"
_THINKING_TOKEN_CAP = 4096
_DEFAULT_KEEP_ALIVE = "10m"


class AIProviderUnavailableError(RuntimeError):
    """Raised when the local Ollama server cannot be reached or used."""


# Backward-compatible name used throughout the RealmAI engine.
OllamaUnavailableError = AIProviderUnavailableError


class LLMParseError(ValueError):
    """Raised when an LLM response is empty or cannot be parsed as JSON."""

    def __init__(
        self,
        reason: str,
        *,
        raw_response: str,
        model: str,
        messages: list[dict[str, Any]],
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.raw_response = raw_response
        self.model = model
        self.messages = messages


class AIClient:
    """Shared HTTP client for local Ollama inference."""

    DEFAULT_URL = DEFAULT_BASE_URL
    DEFAULT_MODEL = DEFAULT_MODEL
    DEFAULT_TIMEOUT = 120.0
    THINKING_TIMEOUT = 600.0

    def __init__(
        self,
        base_url: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        simulation_mode: bool = False,
    ) -> None:
        self._base_url = (
            base_url or os.getenv("OLLAMA_HOST") or DEFAULT_BASE_URL
        ).strip().rstrip("/")
        self._model = (os.getenv("OLLAMA_MODEL") or DEFAULT_MODEL).strip()
        self._simulation_mode = simulation_mode
        self._keep_alive = (
            os.getenv("OLLAMA_KEEP_ALIVE") or _DEFAULT_KEEP_ALIVE
        ).strip()
        # localhost must bypass system HTTP proxies. No API key is needed.
        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout, connect=10.0),
            trust_env=False,
        )

    def _post_chat(
        self,
        payload: dict[str, Any],
        messages: list[dict[str, Any]],
        model: str,
        timeout: float | None,
        think: bool,
    ) -> tuple[str, dict[str, Any]]:
        request_timeout = (
            httpx.Timeout(timeout, connect=10.0) if timeout is not None else None
        )
        start = time.monotonic()
        try:
            response = self._client.post(
                f"{self._base_url}/api/chat",
                json=payload,
                timeout=request_timeout,
            )
            response.raise_for_status()
        except httpx.ConnectError as exc:
            logger.exception("Ollama connection failed at %s", self._base_url)
            raise AIProviderUnavailableError(
                f"Не удалось подключиться к Ollama: {self._base_url}. "
                "Проверь, что Ollama запущен."
            ) from exc
        except httpx.TimeoutException as exc:
            logger.exception("Ollama request timed out at %s", self._base_url)
            raise AIProviderUnavailableError(
                f"Превышено время ожидания локальной модели Ollama: {model}"
            ) from exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            body = (exc.response.text or "")[:1000]
            logger.error("Ollama HTTP %s: %s", status, body)
            raise AIProviderUnavailableError(
                f"Ollama вернул HTTP {status}: {body}"
            ) from exc
        except httpx.HTTPError as exc:
            logger.exception("Ollama transport error")
            raise AIProviderUnavailableError(
                f"Ошибка соединения с Ollama: {exc}"
            ) from exc

        try:
            data = response.json()
        except ValueError as exc:
            raise AIProviderUnavailableError(
                "Ollama вернул ответ, который не является JSON."
            ) from exc
        if not isinstance(data, dict):
            raise AIProviderUnavailableError("Ollama вернул неожиданный формат ответа.")

        message = data.get("message", {})
        if not isinstance(message, dict):
            message = {}
        content = message.get("content", "")
        if not isinstance(content, str):
            content = str(content or "")
        thinking = message.get("thinking", "")
        elapsed = time.monotonic() - start

        logger.info(
            "OLLAMA model=%s think=%s time=%.1fs done=%s prompt_tok=%s gen_tok=%s "
            "response_chars=%d thinking_chars=%d",
            model,
            think,
            elapsed,
            data.get("done_reason", "unknown"),
            data.get("prompt_eval_count", 0),
            data.get("eval_count", 0),
            len(content),
            len(thinking) if isinstance(thinking, str) else 0,
        )
        if os.getenv("REALM_LLM_DEBUG"):
            prompt_chars = sum(len(str(item.get("content", ""))) for item in messages)
            logger.debug(
                "OLLAMA io model=%s prompt_chars=%d response_chars=%d",
                model,
                prompt_chars,
                len(content),
            )
        return content, data

    @staticmethod
    def _parse_json(
        content: str,
        *,
        model: str,
        messages: list[dict[str, Any]],
        done_reason: str,
    ) -> dict[str, Any]:
        stripped = content.strip()
        fence = chr(96) * 3
        if stripped.startswith(fence):
            stripped = stripped.split("\n", 1)[-1]
            if stripped.endswith(fence):
                stripped = stripped[:-3]
            stripped = stripped.strip()

        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise LLMParseError(
                f"LLM вернула невалидный JSON (model={model}, done={done_reason}): {exc}",
                raw_response=content,
                model=model,
                messages=messages,
            ) from exc
        if not isinstance(parsed, dict):
            raise LLMParseError(
                f"LLM вернула {type(parsed).__name__}, ожидался JSON-объект",
                raw_response=content,
                model=model,
                messages=messages,
            )
        return cast(dict[str, Any], parsed)

    def chat_text(
        self,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float = 0.7,
        max_tokens: int | None = None,
        timeout: float | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> str:
        """Call Ollama and return assistant text."""
        if self._simulation_mode:
            temperature = 0.0
        effective_model = model or self._model
        payload: dict[str, Any] = {
            "model": effective_model,
            "messages": messages,
            "think": False,
            "stream": False,
            "keep_alive": self._keep_alive,
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens if max_tokens is not None and max_tokens > 0 else -1,
                "num_ctx": 16384,
            },
        }
        if response_format is not None:
            payload["format"] = "json"

        content, data = self._post_chat(
            payload, messages, effective_model, timeout, think=False,
        )
        if not content.strip():
            raise LLMParseError(
                f"LLM returned empty content (model={effective_model}, "
                f"done={data.get('done_reason', 'unknown')})",
                raw_response=content,
                model=effective_model,
                messages=messages,
            )
        return content

    def chat_json(
        self,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float = 0.7,
        think: bool = False,
        num_predict: int = -1,
        num_ctx: int = 16384,
        thinking_budget: int | None = None,
        keep_alive: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Call Ollama /api/chat in JSON mode and return a parsed object."""
        if self._simulation_mode:
            temperature = 0.0
        effective_model = model or self._model

        effective_num_predict = num_predict
        if think and num_predict == -1:
            effective_num_predict = (
                thinking_budget
                if thinking_budget is not None
                else _THINKING_TOKEN_CAP
            )

        payload: dict[str, Any] = {
            "model": effective_model,
            "messages": messages,
            "format": "json",
            "think": think,
            "stream": False,
            "keep_alive": keep_alive or self._keep_alive,
            "options": {
                "temperature": temperature,
                "num_predict": effective_num_predict,
                "num_ctx": num_ctx,
            },
        }

        request_timeout = timeout
        if request_timeout is None and think:
            request_timeout = self.THINKING_TIMEOUT

        content, data = self._post_chat(
            payload,
            messages,
            effective_model,
            request_timeout,
            think=think,
        )
        if not content.strip():
            raise LLMParseError(
                f"LLM returned empty content (model={effective_model}, "
                f"think={think}, done={data.get('done_reason', 'unknown')})",
                raw_response=content,
                model=effective_model,
                messages=messages,
            )
        return self._parse_json(
            content,
            model=effective_model,
            messages=messages,
            done_reason=str(data.get("done_reason", "unknown")),
        )


# Backward compatibility for existing RealmAI imports and typed fields.
OllamaClient = AIClient