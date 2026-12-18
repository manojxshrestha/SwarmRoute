"""
OpenRouter provider implementation with multi-key rotation.

This is the only real provider SwarmRoute ships with today. All OpenRouter-
specific details live here so the router never parses OpenRouter URLs, keys,
metadata quirks or error bodies.

Multi-key rotation:
- Keys are tried in priority order (OPENROUTER_API_KEY_1, _2, _3...)
- On account-level errors (RATE_LIMIT_ACCOUNT, CREDITS, AUTH), the key is
  cooled down and the next key is tried
- Model-level errors stay on the same key (different model)
- Per-key cooldowns tracked in storage
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
from typing import Any

import httpx

from core.config import Settings
from core.models import ErrorType, ModelInfo, ProviderError, infer_model_quality
from providers.base import (
    Provider,
    ProviderResponse,
    ProviderStream,
    ProviderTransportError,
    extract_error_message,
    parse_json_bytes,
    parse_retry_after,
)

log = logging.getLogger("swarmroute.providers.openrouter")


class OpenRouterProvider(Provider):
    name = "openrouter"

    def __init__(
        self,
        api_keys: list[str],
        request_timeout_seconds: float = 120.0,
        connect_timeout_seconds: float = 10.0,
        clients: list[httpx.AsyncClient] | None = None,
    ) -> None:
        if not api_keys:
            raise ValueError("At least one OpenRouter API key is required")

        # Validate and clean keys
        self.api_keys = [k.strip() for k in api_keys if k and k.strip()]
        if not self.api_keys:
            raise ValueError("No valid OpenRouter API keys provided")

        self.base_url = "https://openrouter.ai/api/v1"
        self._owns_clients = clients is None

        # Create one client per key
        if self._owns_clients:
            self.clients = [
                httpx.AsyncClient(
                    timeout=httpx.Timeout(
                        timeout=request_timeout_seconds,
                        connect=connect_timeout_seconds,
                        read=request_timeout_seconds,
                        write=connect_timeout_seconds,
                    ),
                    headers={
                        "Authorization": f"Bearer {key}",
                        "HTTP-Referer": "http://127.0.0.1",
                        "X-Title": "SwarmRoute",
                    },
                )
                for key in self.api_keys
            ]
        else:
            if len(clients) != len(self.api_keys):
                raise ValueError("Number of clients must match number of keys")
            self.clients = clients

        # Current key index (rotates on account-level errors)
        self._current_key_index = 0
        # Track which keys are in cooldown (key_index -> cooldown_until timestamp)
        self._key_cooldowns: dict[int, float] = {}

    @classmethod
    def from_settings(cls, settings: Settings) -> "OpenRouterProvider":
        keys = settings.openrouter_keys
        if not keys:
            raise ValueError("No OpenRouter API keys configured")
        return cls(
            api_keys=keys,
            request_timeout_seconds=settings.swarm_request_timeout_seconds,
            connect_timeout_seconds=settings.swarm_connect_timeout_seconds,
        )

    @property
    def current_key(self) -> str:
        return self.api_keys[self._current_key_index]

    @property
    def current_client(self) -> httpx.AsyncClient:
        return self.clients[self._current_key_index]

    @property
    def current_key_index(self) -> int:
        return self._current_key_index

    @property
    def key_rotation_limit(self) -> int:
        return len(self.api_keys)

    def rotate_key(self, failed_key_index: int | None = None) -> bool:
        """
        Select the next usable key, avoiding the key that just failed.

        Starting from the failed key (rather than the currently selected key)
        makes concurrent requests safe: another request may already have moved
        the pool forward while this request was still using the failed key.

        Returns True if a usable key was selected, False if all are cooling.
        """
        if len(self.api_keys) <= 1:
            return False

        now = time.time()
        # Another request may already have moved to a healthy key; keep it
        # instead of rotating again for a stale error.
        if (
            failed_key_index is not None
            and self._current_key_index != failed_key_index
            and self._key_cooldowns.get(self._current_key_index, 0) <= now
        ):
            return True

        start = self._current_key_index if failed_key_index is None else failed_key_index
        exclude = start

        for offset in range(1, len(self.api_keys) + 1):
            next_idx = (start + offset) % len(self.api_keys)
            if next_idx == exclude:
                continue
            if self._key_cooldowns.get(next_idx, 0) <= now:
                self._current_key_index = next_idx
                log.info("Rotated to OpenRouter key #%d", next_idx + 1)
                return True

        return False  # All keys are in cooldown

    def set_key_cooldown(self, key_index: int, seconds: float) -> None:
        """
        No-op: intentionally do NOT set a timed cooldown on the failed key.
        
        Rotation logic in rotate_key() already skips the failed key for this cycle
        (via the `exclude` parameter). By not setting a persistent cooldown, the key
        becomes eligible again on the next full rotation cycle, allowing natural
        "cooling" as other keys are used in between.
        """
        pass  # Key will be skipped for this rotation only; no persistent cooldown

    def key_rotation_wait_seconds(self) -> float | None:
        """Seconds until the earliest cooled-down key becomes usable again."""
        now = time.time()
        waits = [until - now for until in self._key_cooldowns.values() if until > now]
        if not waits:
            return None
        if len(waits) < len(self.api_keys):
            return 0.0  # At least one key is already usable; no provider wait needed.
        return max(1.0, min(waits))

    def clear_key_cooldown(self, key_index: int) -> None:
        """Clear cooldown for a specific key."""
        self._key_cooldowns.pop(key_index, None)

    async def aclose(self) -> None:
        if self._owns_clients:
            for client in self.clients:
                await client.aclose()

    # ------------------------------------------------------------------
    # Discovery (uses current key)
    # ------------------------------------------------------------------

    async def list_models(self) -> list[ModelInfo]:
        try:
            response = await self.current_client.get(f"{self.base_url}/models")
        except httpx.TimeoutException as exc:
            raise ProviderTransportError(f"OpenRouter model discovery timed out: {exc}", timeout=True) from exc
        except httpx.HTTPError as exc:
            raise ProviderTransportError(f"OpenRouter model discovery failed: {exc}") from exc

        body = _safe_json(response)
        if response.status_code >= 400:
            err = self.classify_error(response.status_code, dict(response.headers), body or response.text)
            raise RuntimeError(f"OpenRouter model discovery failed: {err.type}: {err.message}")

        data = body.get("data", []) if isinstance(body, dict) else []
        models: list[ModelInfo] = []

        for item in data:
            if not isinstance(item, dict):
                continue

            model_id = item.get("id")
            if not isinstance(model_id, str) or not model_id.strip():
                continue

            models.append(
                ModelInfo(
                    provider=self.name,
                    model_id=model_id,
                    display_name=_display_name(item, model_id),
                    context_length=_context_length(item),
                    supports_tools=_supports_tools(item),
                    supports_streaming=_supports_streaming(item),
                    is_free=_is_free(item),
                    is_available=True,
                    quality_score=infer_model_quality(model_id),
                    raw=item,
                )
            )

        # Free first, then larger context, then stable lexical order.
        models.sort(key=lambda m: (not m.is_free, -(m.context_length or 0), m.model_id))
        return models

    # ------------------------------------------------------------------
    # Chat
    # ------------------------------------------------------------------

    async def chat(self, payload: dict[str, Any], stream: bool = False) -> ProviderResponse | ProviderStream:
        # The router passes provider-native model IDs here. Do not accept a
        # namespaced ID silently because that would leak routing concerns into
        # provider code.
        model = payload.get("model")
        if not isinstance(model, str) or not model:
            return ProviderResponse(400, body={"error": {"message": "payload.model is required"}})
        if model.startswith("openrouter/"):
            return ProviderResponse(400, body={"error": {"message": "provider received namespaced model ID"}})

        if stream:
            return await self._stream_chat(payload)
        return await self._chat_once(payload)

    async def _chat_once(self, payload: dict[str, Any]) -> ProviderResponse:
        try:
            response = await self.current_client.post(f"{self.base_url}/chat/completions", json=payload)
        except httpx.TimeoutException as exc:
            raise ProviderTransportError(f"OpenRouter chat timed out: {exc}", timeout=True) from exc
        except httpx.HTTPError as exc:
            raise ProviderTransportError(f"OpenRouter chat failed: {exc}") from exc

        body = _safe_json(response)
        return ProviderResponse(
            status_code=response.status_code,
            headers=dict(response.headers),
            body=body if isinstance(body, dict) else None,
            text=response.text if not isinstance(body, dict) else None,
        )

    async def _stream_chat(self, payload: dict[str, Any]) -> ProviderStream:
        try:
            request = self.current_client.build_request("POST", f"{self.base_url}/chat/completions", json=payload)
            response = await self.current_client.send(request, stream=True)
        except httpx.TimeoutException as exc:
            raise ProviderTransportError(f"OpenRouter stream timed out before response: {exc}", timeout=True) from exc
        except httpx.HTTPError as exc:
            raise ProviderTransportError(f"OpenRouter stream failed before response: {exc}") from exc

        if response.status_code >= 400:
            raw = await response.aread()
            await response.aclose()
            body = parse_json_bytes(raw)
            return ProviderStream(
                status_code=response.status_code,
                headers=dict(response.headers),
                chunks=None,
                body=body,
                text=None if body else raw.decode("utf-8", errors="replace"),
            )

        # HTTP 200 is not always enough. Some upstreams send SSE error data as
        # the first event. The router can only fail over before bytes are sent to
        # the client, so we do not try to pre-read here. We relay untouched and
        # document mid-stream limitations.
        return ProviderStream(
            status_code=response.status_code,
            headers=dict(response.headers),
            chunks=response.aiter_raw(),
            close=response.aclose,
        )

    # ------------------------------------------------------------------
    # Error classification
    # ------------------------------------------------------------------

    def classify_error(self, status: int, headers: dict[str, str], body: Any) -> ProviderError:
        message = extract_error_message(body)
        lowered = message.lower()
        retry_after = parse_retry_after(headers)
        if status == 429 and retry_after is None:
            # OpenRouter often omits Retry-After and only sends the reset time.
            retry_after = _rate_limit_reset_seconds(headers)

        if status == 401:
            return ProviderError(
                type=ErrorType.AUTH,
                message=message or "OpenRouter authentication failed",
                provider_wide=True,
                raw=body,
            )

        if status == 402:
            return ProviderError(
                type=ErrorType.CREDITS,
                message=message or "OpenRouter credits exhausted",
                provider_wide=True,
                raw=body,
            )

        if status == 404:
            return ProviderError(
                type=ErrorType.MODEL_NOT_FOUND,
                message=message or "OpenRouter model not found",
                raw=body,
            )

        if status in {408}:
            return ProviderError(
                type=ErrorType.TIMEOUT,
                message=message or "OpenRouter request timed out",
                retry_after_seconds=retry_after,
                raw=body,
            )

        if status == 400:
            return self._classify_bad_request(message, body)

        if status == 429:
            if _looks_account_wide_rate_limit(lowered, body):
                return ProviderError(
                    type=ErrorType.RATE_LIMIT_ACCOUNT,
                    message=message or "OpenRouter account-level rate limit",
                    retry_after_seconds=retry_after,
                    provider_wide=True,
                    raw=body,
                )
            return ProviderError(
                type=ErrorType.RATE_LIMIT_MODEL,
                message=message or "OpenRouter model/provider rate limit",
                retry_after_seconds=retry_after,
                raw=body,
            )

        if status in {500, 502, 503, 504}:
            provider_wide = _looks_provider_wide_outage(lowered)
            return ProviderError(
                type=ErrorType.UPSTREAM,
                message=message or f"OpenRouter upstream error {status}",
                retry_after_seconds=retry_after,
                provider_wide=provider_wide,
                raw=body,
            )

        if isinstance(body, dict) and body.get("error") and status == 200:
            # Rare but real through aggregator APIs.
            if "tool" in lowered or "function" in lowered:
                typ = ErrorType.TOOLS_UNSUPPORTED
            elif "context" in lowered or "token" in lowered:
                typ = ErrorType.CONTEXT_LENGTH
            else:
                typ = ErrorType.UNKNOWN
            return ProviderError(type=typ, message=message, raw=body)

        if status >= 400:
            return ProviderError(
                type=ErrorType.UNKNOWN,
                message=message or f"OpenRouter error {status}",
                retry_after_seconds=retry_after,
                raw=body,
            )

        return ProviderError(type=ErrorType.UNKNOWN, message=message, raw=body)

    def _classify_bad_request(self, message: str, body: Any) -> ProviderError:
        lowered = message.lower()

        context_patterns = [
            "context length",
            "context window",
            "maximum context",
            "max context",
            "too many tokens",
            "tokens exceed",
            "input is too long",
            "prompt is too long",
            "reduce the length",
        ]
        if any(p in lowered for p in context_patterns):
            return ProviderError(type=ErrorType.CONTEXT_LENGTH, message=message, raw=body)

        tool_patterns = [
            "tools are not supported",
            "tool calls are not supported",
            "tool_choice",
            "function calling",
            "functions are not supported",
            "does not support tools",
            "unsupported parameter: tools",
            "unsupported_parameter",
        ]
        if any(p in lowered for p in tool_patterns):
            return ProviderError(type=ErrorType.TOOLS_UNSUPPORTED, message=message, raw=body)

        model_patterns = [
            "no endpoints found",
            "model not found",
            "not a valid model",
            "model is unavailable",
            "provider returned error",
        ]
        if any(p in lowered for p in model_patterns):
            return ProviderError(type=ErrorType.MODEL_NOT_FOUND, message=message, raw=body)

        return ProviderError(type=ErrorType.BAD_REQUEST, message=message or "Bad request", raw=body)

    # ------------------------------------------------------------------
    # Key info (uses current key)
    # ------------------------------------------------------------------

    async def key_info(self) -> dict[str, Any]:
        try:
            response = await self.current_client.get(f"{self.base_url}/key")
        except httpx.TimeoutException as exc:
            raise ProviderTransportError(f"OpenRouter key info timed out: {exc}", timeout=True) from exc
        except httpx.HTTPError as exc:
            raise ProviderTransportError(f"OpenRouter key info failed: {exc}") from exc

        body = _safe_json(response)
        if isinstance(body, dict):
            return _redact_key_info(body)
        return {"status_code": response.status_code}


# ---------------------------------------------------------------------------
# Metadata inference
# ---------------------------------------------------------------------------


def _display_name(item: dict[str, Any], model_id: str) -> str:
    name = item.get("name")
    return str(name) if name else model_id


def _context_length(item: dict[str, Any]) -> int | None:
    for key in ("context_length", "contextLength", "max_context_length"):
        value = item.get(key)
        if value is not None:
            try:
                return int(value)
            except (TypeError, ValueError):
                return None
    top_provider = item.get("top_provider")
    if isinstance(top_provider, dict):
        value = top_provider.get("context_length") or top_provider.get("max_completion_tokens")
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None
    return None


def _supports_tools(item: dict[str, Any]) -> bool:
    params = item.get("supported_parameters") or []
    if isinstance(params, list):
        normalized = {str(p).lower() for p in params}
        if {"tools", "tool_choice"} & normalized:
            return True

    architecture = item.get("architecture") or {}
    if isinstance(architecture, dict):
        # OpenRouter sometimes surfaces capability hints here.
        capabilities = architecture.get("capabilities") or architecture.get("modality") or []
        if isinstance(capabilities, list) and any("tool" in str(c).lower() for c in capabilities):
            return True

    # Conservative defaults for known current tool-capable families. This is a
    # fallback only; explicit metadata wins.
    model_id = str(item.get("id", "")).lower()
    known_tool_families = [
        "qwen",
        "deepseek",
        "glm",
        "kimi",
        "llama-3.1",
        "llama-3.3",
        "gpt-oss",
        "mistral",
        "mixtral",
    ]
    return any(f in model_id for f in known_tool_families)


def _supports_streaming(item: dict[str, Any]) -> bool:
    params = item.get("supported_parameters") or []
    if isinstance(params, list) and "stream" in {str(p).lower() for p in params}:
        return True
    # OpenRouter chat-completions models generally stream; mark false only if
    # metadata explicitly says so.
    value = item.get("supports_streaming")
    if isinstance(value, bool):
        return value
    return True


def _is_free(item: dict[str, Any]) -> bool:
    model_id = str(item.get("id", ""))
    if model_id.endswith(":free") or model_id == "openrouter/free":
        return True

    pricing = item.get("pricing") or {}
    if not isinstance(pricing, dict):
        return False

    prompt = _price_as_float(pricing.get("prompt"))
    completion = _price_as_float(pricing.get("completion"))
    request = _price_as_float(pricing.get("request"))

    # Missing pricing is not proof of free. Zero pricing is.
    values = [v for v in (prompt, completion, request) if v is not None]
    return bool(values) and all(v == 0 for v in values)


def _price_as_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Error heuristics
# ---------------------------------------------------------------------------


def _looks_account_wide_rate_limit(lowered_message: str, body: Any) -> bool:
    # Account/key-wide OpenRouter failures. Model-specific 429s usually mention
    # a provider/model being rate limited or overloaded without quota/account text.
    account_patterns = [
        "free-models-per-day",
        "free-models-per-min",
        "free-models-per-hour",
        "free model requests",
        "free model limit",
        "daily limit",
        "quota",
        "account limit",
        "account-level",
        "key limit",
        "rate limit for this key",
        "credits",
        "insufficient credit",
        "insufficient funds",
        "usage limit",
        "billing",
        "payment",
    ]
    if any(p in lowered_message for p in account_patterns):
        return True

    # Look at common structured fields too, but only inside this provider file.
    if isinstance(body, dict):
        error = body.get("error")
        code = ""
        metadata = {}
        if isinstance(error, dict):
            code = str(error.get("code") or "").lower()
            metadata = error.get("metadata") if isinstance(error.get("metadata"), dict) else {}
        limit_source = str(metadata.get("limit_source") or "").lower()
        if any(p in limit_source for p in ("free_tier", "account", "api_key", "key_")):
            return True
        if code in {"rate_limit_exceeded", "insufficient_quota", "insufficient_credits"}:
            raw = str(metadata.get("raw") or "").lower()
            if any(p in raw for p in account_patterns):
                return True

    return False


def _rate_limit_reset_seconds(headers: dict[str, str]) -> int | None:
    """Seconds until X-RateLimit-Reset (epoch ms, epoch seconds, or delay)."""
    raw_value: str | None = None
    for key, value in headers.items():
        if key.lower() in {"x-ratelimit-reset", "ratelimit-reset"}:
            raw_value = value
            break
    if raw_value is None:
        return None
    try:
        raw = float(str(raw_value).strip())
    except (TypeError, ValueError):
        return None

    now = time.time()
    if raw > 1e11:  # epoch milliseconds
        seconds = raw / 1000.0 - now
    elif raw > 1e9:  # epoch seconds
        seconds = raw - now
    else:  # already a relative delay
        seconds = raw
    if seconds <= 0:
        return None
    return max(1, int(math.ceil(seconds)))


def _looks_provider_wide_outage(lowered_message: str) -> bool:
    patterns = [
        "all providers are unavailable",
        "all providers unavailable",
        "no endpoints available",
        "no upstream providers",
        "openrouter is temporarily unavailable",
        "service unavailable",
    ]
    return any(p in lowered_message for p in patterns)


# ---------------------------------------------------------------------------
# JSON and redaction
# ---------------------------------------------------------------------------


def _safe_json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except json.JSONDecodeError:
        return None


def _redact_key_info(body: dict[str, Any]) -> dict[str, Any]:
    """
    Preserve useful limit fields but strip anything that could be a secret.

    OpenRouter's /key shape can change; this function recursively redacts
    secret-like values while leaving quota/usage fields intact.
    """

    def clean(value: Any) -> Any:
        if isinstance(value, dict):
            out = {}
            for k, v in value.items():
                key = str(k).lower()
                # Redact values of secret-like keys, but keep the key itself
                if any(secret in key for secret in ("key", "token", "secret", "authorization")):
                    out[k] = "sk-or-***"
                else:
                    out[k] = clean(v)
            return out
        if isinstance(value, list):
            return [clean(v) for v in value]
        if isinstance(value, str) and re.search(r"sk-or-[a-zA-Z0-9_-]{8,}", value):
            return "sk-or-***"
        return value

    return clean(body)