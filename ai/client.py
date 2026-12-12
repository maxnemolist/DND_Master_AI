"""Provider-neutral chat client used by the RealmAI engine.

Ollama remains the default. VEGA and other OpenAI-compatible endpoints can be
selected from the local admin panel. Settings are read on every request so a
model/provider switch applies to already-running game sessions.
"""
from __future__ import annotations

import json
import logging
import os
import time
import uuid
from typing import Any, cast

import httpx

from ai.content_policy import ensure_content_policy
from ai.provider_config import get_provider_api_key, load_provider_settings

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "http://localhost:11434"
DEFAULT_MODEL = "qwen3.5:4b"
_THINKING_TOKEN_CAP = 4096
_DEFAULT_KEEP_ALIVE = "10m"

# OpenCode Go routes external clients by a stable session id; reuse one id per
# process so prompt caching works across turns of the same conversation.
_OPENCODE_SESSION_ID = "dnd-master-ai-" + uuid.uuid4().hex[:16]


def _opencode_session_id() -> str:
    return _OPENCODE_SESSION_ID


class AIProviderUnavailableError(RuntimeError):
    """Raised when the selected AI provider cannot be reached or used."""


# Backward-compatible name used throughout the RealmAI engine.
OllamaUnavailableError = AIProviderUnavailableError

# Process-local provider metrics (calls, failures, latency, cache hits).
# The admin panel runs in its own process, so these counters describe the
# process that served recent model calls; they reset on restart.
_AI_METRICS: dict[str, Any] = {
    "calls": 0,
    "failures": 0,
    "cache_hits": 0,
    "total_elapsed_s": 0.0,
    "last_elapsed_s": None,
    "last_provider": None,
    "last_model": None,
    "last_error": None,
}


def get_ai_metrics() -> dict[str, Any]:
    """Snapshot of provider call metrics for this process (panel health)."""
    snapshot = dict(_AI_METRICS)
    calls = int(snapshot.get("calls") or 0)
    snapshot["avg_elapsed_s"] = (
        round(float(snapshot.get("total_elapsed_s") or 0.0) / calls, 3)
        if calls
        else None
    )
    return snapshot


def _record_ai_success(provider: str, model: str, elapsed: float) -> None:
    _AI_METRICS["calls"] = int(_AI_METRICS["calls"]) + 1
    _AI_METRICS["total_elapsed_s"] = float(_AI_METRICS["total_elapsed_s"]) + elapsed
    _AI_METRICS["last_elapsed_s"] = round(elapsed, 3)
    _AI_METRICS["last_provider"] = provider
    _AI_METRICS["last_model"] = model
    _AI_METRICS["last_error"] = None


def _cache_ttl_seconds() -> float:
    try:
        return max(0.0, float(os.getenv("REALM_LLM_CACHE_TTL_SECONDS", "300")))
    except (TypeError, ValueError):
        return 300.0


def _record_ai_failure(provider: str, model: str, elapsed: float, error: str) -> None:
    _AI_METRICS["failures"] = int(_AI_METRICS["failures"]) + 1
    _AI_METRICS["last_elapsed_s"] = round(elapsed, 3)
    _AI_METRICS["last_provider"] = provider
    _AI_METRICS["last_model"] = model
    _AI_METRICS["last_error"] = str(error)[:200]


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
    """Shared HTTP client with runtime provider/model selection."""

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
        # Keep the optional base_url argument for backward compatibility.
        self._base_url = (
            base_url or os.getenv("OLLAMA_HOST") or DEFAULT_BASE_URL
        ).strip().rstrip("/")
        self._model = (os.getenv("OLLAMA_MODEL") or DEFAULT_MODEL).strip()
        self._simulation_mode = simulation_mode
        self._keep_alive = (
            os.getenv("OLLAMA_KEEP_ALIVE") or _DEFAULT_KEEP_ALIVE
        ).strip()
        # Ollama must bypass proxy variables; direct external providers work
        # through the same client and can use a direct network connection.
        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout, connect=10.0),
            trust_env=False,
        )
        # Short-lived identical-request cache (scene/NPC generation retries
        # and prefetches often repeat the same prompt). Bounded + TTL.
        self._cache: dict[str, tuple[float, str, dict[str, Any]]] = {}

    @staticmethod
    def _extract_content(message: object) -> tuple[str, str]:
        if not isinstance(message, dict):
            return "", ""
        raw_content = message.get("content", "")
        if isinstance(raw_content, str):
            content = raw_content
        elif isinstance(raw_content, list):
            pieces = []
            for item in raw_content:
                if isinstance(item, dict):
                    text = item.get("text")
                    if isinstance(text, str) and text:
                        pieces.append(text)
            content = "\n".join(pieces)
        else:
            content = str(raw_content or "")
        reasoning = message.get("thinking") or message.get("reasoning") or message.get("reasoning_content") or ""
        return content, str(reasoning or "")

    def _post_chat(
        self,
        payload: dict[str, Any],
        messages: list[dict[str, Any]],
        model: str,
        timeout: float | None,
        think: bool,
    ) -> tuple[str, dict[str, Any]]:
        """One provider call, plus a single retry when the model burned its
        whole budget on reasoning and returned empty content
        (``done=length`` with zero visible text — seen in live playtests
        with reasoning models on long prompts). The retry doubles the
        token budget (floor 4096) instead of failing the turn."""
        content, data = self._post_chat_once(payload, messages, model, timeout, think)
        if content.strip():
            return content, data
        options = payload.get("options") if isinstance(payload.get("options"), dict) else {}
        current = options.get("num_predict")
        bumped = (
            max(4096, int(current) * 2)
            if isinstance(current, int) and current > 0
            else 4096
        )
        if isinstance(current, int) and bumped <= current:
            return content, data
        finish = ""
        if isinstance(data, dict):
            finish = str(data.get("done_reason") or "")
            if not finish:
                choices = data.get("choices") or []
                if choices and isinstance(choices[0], dict):
                    finish = str(choices[0].get("finish_reason") or "")
        logger.warning(
            "AI returned empty content (done=%s); retrying with num_predict=%s",
            finish or "unknown",
            bumped,
        )
        retry_payload = {**payload, "options": {**options, "num_predict": bumped}}
        return self._post_chat_once(retry_payload, messages, model, timeout, think)

    def _post_chat_once(
        self,
        payload: dict[str, Any],
        messages: list[dict[str, Any]],
        model: str,
        timeout: float | None,
        think: bool,
    ) -> tuple[str, dict[str, Any]]:
        settings = load_provider_settings()
        provider = settings["provider"]
        base_url = settings["base_url"].rstrip("/")
        effective_model = settings["model"] or model or self._model
        # Project content policy: every model call carries the no-erotica
        # instruction as a system message (idempotent).
        messages = ensure_content_policy(messages)
        # An explicit ``timeout=None`` disables every httpx timeout, so a
        # stalled provider would hang the caller forever (the VK Long Poll
        # loop is single-threaded — one frozen request freezes every chat).
        # Fall back to the client's own DEFAULT_TIMEOUT instead.
        request_timeout = (
            httpx.Timeout(timeout, connect=10.0)
            if timeout is not None
            else httpx.USE_CLIENT_DEFAULT
        )
        start = time.monotonic()

        if provider == "ollama":
            endpoint = f"{base_url or self._base_url}/api/chat"
            request_payload: dict[str, Any] = {
                "model": effective_model,
                "messages": messages,
                "think": think,
                "stream": False,
                "keep_alive": self._keep_alive,
                "options": dict(payload.get("options") or {}),
            }
            if payload.get("format") is not None:
                request_payload["format"] = "json"
            headers: dict[str, str] = {}
        else:
            if not base_url:
                _record_ai_failure(provider, effective_model, time.monotonic() - start, "не задан адрес API")
                raise AIProviderUnavailableError(
                    "Для выбранного API не задан адрес сервера."
                )
            endpoint = (
                base_url if base_url.endswith("/chat/completions")
                else f"{base_url}/chat/completions"
            )
            options = payload.get("options") or {}
            request_payload = {
                "model": effective_model,
                "messages": messages,
                "temperature": options.get("temperature", 0.7),
                "stream": False,
            }
            token_limit = options.get("num_predict")
            if isinstance(token_limit, int) and token_limit > 0:
                request_payload["max_tokens"] = token_limit
            if payload.get("format") is not None:
                request_payload["response_format"] = {"type": "json_object"}
            # VEGA routes some reasoning models through OpenRouter. When the
            # application explicitly disables thinking, also disable upstream
            # reasoning so it cannot consume the completion budget before the
            # user-facing content is generated. Preserve provider defaults for
            # calls that explicitly request thinking. Stealth endpoints
            # (stealth/tinsel-alpha) reject effort="none" outright
            # ("Reasoning is mandatory…"), so never send it there — the
            # 400-retry below still covers other mandatory endpoints.
            if provider == "vega" and not think and not str(effective_model).startswith("stealth/"):
                request_payload["reasoning"] = {"effort": "none"}
            headers = {"Content-Type": "application/json"}
            api_key = get_provider_api_key(provider)
            if provider == "vega" and not api_key:
                _record_ai_failure(provider, effective_model, time.monotonic() - start, "нет VEGA_API_KEY")
                raise AIProviderUnavailableError(
                    "Не найден VEGA_API_KEY. Добавь ключ в веб-панели или в .env."
                )
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"
            if provider == "opencode":
                # OpenCode Go rejects external clients that do not present a
                # stable session id and an explicit user agent.
                headers["x-opencode-session"] = _opencode_session_id()
                headers["User-Agent"] = "dnd-master-ai/1.0"
                if not api_key:
                    _record_ai_failure(
                        provider, effective_model, time.monotonic() - start,
                        "нет OPENCODE_API_KEY",
                    )
                    raise AIProviderUnavailableError(
                        "Не найден OPENCODE_API_KEY. Добавь ключ OpenCode в "
                        "веб-панели или в .env."
                    )

        cache_ttl = _cache_ttl_seconds()
        cache_key = ""
        if cache_ttl > 0:
            cache_key = endpoint + "|" + json.dumps(
                request_payload, sort_keys=True, ensure_ascii=False, default=str
            )
            cached = self._cache.get(cache_key)
            if cached and cached[0] > time.monotonic():
                _AI_METRICS["cache_hits"] = int(_AI_METRICS["cache_hits"]) + 1
                logger.debug(
                    "AI cache hit: provider=%s model=%s", provider, effective_model
                )
                return cached[1], dict(cached[2])
            if cached:
                del self._cache[cache_key]

        try:
            response = self._client.post(
                endpoint,
                json=request_payload,
                headers=headers,
                timeout=request_timeout,
            )
            # Some VEGA reasoning endpoints (e.g. stealth/tinsel-alpha)
            # reject reasoning.effort="none" as mandatory-reasoning 400s.
            # Retry once without the reasoning field (and with a token
            # floor, since mandatory reasoning now consumes budget).
            if (
                getattr(response, "status_code", 200) == 400
                and "reasoning" in request_payload
                and "reasoning is mandatory" in (getattr(response, "text", "") or "").casefold()
            ):
                request_payload.pop("reasoning", None)
                limit = request_payload.get("max_tokens")
                if isinstance(limit, int) and limit < 4096:
                    request_payload["max_tokens"] = 4096
                response = self._client.post(
                    endpoint,
                    json=request_payload,
                    headers=headers,
                    timeout=request_timeout,
                )
            response.raise_for_status()
        except httpx.ConnectError as exc:
            _record_ai_failure(provider, effective_model, time.monotonic() - start, str(exc))
            logger.exception("AI provider connection failed: provider=%s url=%s", provider, base_url)
            hint = (
                " Проверь, что Ollama запущен и доступен по указанному адресу."
                if provider == "ollama" else ""
            )
            raise AIProviderUnavailableError(
                f"Не удалось подключиться к провайдеру ИИ ({provider}): {base_url}.{hint}"
            ) from exc
        except httpx.TimeoutException as exc:
            _record_ai_failure(provider, effective_model, time.monotonic() - start, str(exc))
            logger.exception("AI provider request timed out: provider=%s model=%s", provider, effective_model)
            raise AIProviderUnavailableError(
                f"Превышено время ожидания модели {effective_model} ({provider})."
            ) from exc
        except httpx.HTTPStatusError as exc:
            _record_ai_failure(provider, effective_model, time.monotonic() - start, str(exc))
            status = exc.response.status_code
            body = (exc.response.text or "")[:1000]
            logger.error("AI provider HTTP %s (%s): %s", status, provider, body)
            if provider == "ollama":
                message = f"Ollama вернул HTTP {status}: {body}"
            elif status == 401:
                message = f"Провайдер {provider} отклонил API-ключ (HTTP 401)."
            elif status == 402:
                message = f"У провайдера {provider} недостаточно средств (HTTP 402)."
            elif status == 429:
                message = f"Провайдер {provider} ограничил частоту запросов (HTTP 429)."
            else:
                message = f"Провайдер {provider} вернул HTTP {status}: {body}"
            raise AIProviderUnavailableError(message) from exc
        except httpx.HTTPError as exc:
            _record_ai_failure(provider, effective_model, time.monotonic() - start, str(exc))
            logger.exception("AI provider transport error: provider=%s", provider)
            raise AIProviderUnavailableError(
                f"Ошибка соединения с провайдером ИИ ({provider}): {exc}"
            ) from exc

        try:
            data = response.json()
        except ValueError as exc:
            raise AIProviderUnavailableError(
                f"Провайдер {provider} вернул ответ, который не является JSON."
            ) from exc
        if not isinstance(data, dict):
            raise AIProviderUnavailableError(
                f"Провайдер {provider} вернул неожиданный формат ответа."
            )

        if provider == "ollama":
            message = data.get("message", {})
            finish_reason = data.get("done_reason", "unknown")
            prompt_tokens = data.get("prompt_eval_count", 0)
            completion_tokens = data.get("eval_count", 0)
        else:
            choices = data.get("choices") or []
            choice = choices[0] if choices and isinstance(choices[0], dict) else {}
            message = choice.get("message", {})
            finish_reason = choice.get("finish_reason", "unknown")
            usage = data.get("usage") or {}
            prompt_tokens = usage.get("prompt_tokens", 0)
            completion_tokens = usage.get("completion_tokens", 0)

        content, thinking = self._extract_content(message)
        elapsed = time.monotonic() - start
        _record_ai_success(provider, effective_model, elapsed)
        logger.info(
            "AI provider=%s model=%s think=%s time=%.1fs done=%s prompt_tok=%s "
            "gen_tok=%s response_chars=%d thinking_chars=%d",
            provider,
            effective_model,
            think,
            elapsed,
            finish_reason,
            prompt_tokens,
            completion_tokens,
            len(content),
            len(thinking),
        )
        if os.getenv("REALM_LLM_DEBUG"):
            prompt_chars = sum(len(str(item.get("content", ""))) for item in messages)
            logger.debug(
                "AI provider=%s model=%s prompt_chars=%d response_chars=%d",
                provider, effective_model, prompt_chars, len(content),
            )
        if cache_key:
            self._cache[cache_key] = (
                time.monotonic() + cache_ttl, content, dict(data)
            )
            while len(self._cache) > 256:
                self._cache.pop(next(iter(self._cache)))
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
        """Call the selected provider and return assistant text."""
        if self._simulation_mode:
            temperature = 0.0
        effective_model = load_provider_settings()["model"] or model or self._model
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
        if not content.strip() and load_provider_settings()["provider"] != "ollama":
            # Reasoning models occasionally spend the whole token budget
            # before any user-facing content (done=length, empty text).
            # One retry with a doubled budget usually returns content.
            options = payload.setdefault("options", {})
            current = options.get("num_predict")
            options["num_predict"] = max(
                4096, current * 2 if isinstance(current, int) and current > 0 else 4096
            )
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
        """Call the selected provider in JSON mode and return a parsed object."""
        if self._simulation_mode:
            temperature = 0.0
        effective_model = load_provider_settings()["model"] or model or self._model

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
        if not content.strip() and load_provider_settings()["provider"] != "ollama":
            options = payload.setdefault("options", {})
            current = options.get("num_predict")
            options["num_predict"] = max(
                4096, current * 2 if isinstance(current, int) and current > 0 else 4096
            )
            content, data = self._post_chat(
                payload,
                messages,
                effective_model,
                request_timeout,
                think=think,
            )
        if not content.strip():
            finish_reason = data.get("done_reason", "unknown")
            if data.get("choices") and isinstance(data["choices"][0], dict):
                finish_reason = data["choices"][0].get("finish_reason", finish_reason)
            raise LLMParseError(
                f"LLM returned empty content (model={effective_model}, "
                f"think={think}, done={finish_reason})",
                raw_response=content,
                model=effective_model,
                messages=messages,
            )
        finish_reason = data.get("done_reason", "unknown")
        if data.get("choices") and isinstance(data["choices"][0], dict):
            finish_reason = data["choices"][0].get("finish_reason", finish_reason)
        return self._parse_json(
            content,
            model=effective_model,
            messages=messages,
            done_reason=str(finish_reason),
        )


# Backward compatibility for existing RealmAI imports and typed fields.
OllamaClient = AIClient
