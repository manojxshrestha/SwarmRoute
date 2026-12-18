"""
Shared OpenAI-compatible provider base.

Requesty, Vaaya, Groq, Gemini's OpenAI endpoint, Cloudflare Workers AI and
Zabio all expose `/chat/completions` in the same wire format. This base keeps
HTTP, streaming and error-normalization logic in one place; each provider
module only owns discovery/filtering and any provider-specific quirks.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

import httpx

from core.config import Settings
from core.models import ErrorType, ProviderError
from providers.base import (
    Provider,
    ProviderResponse,
    ProviderStream,
    ProviderTransportError,
    extract_error_message,
    parse_json_bytes,
    parse_retry_after,
)


class OpenAICompatibleProvider(Provider):
    """Single-key OpenAI-compatible provider."""

    default_base_url: str = ""

    def __init__(
        self,
        api_key: str,
        base_url: str | None = None,
        request_timeout_seconds: float = 120.0,
        connect_timeout_seconds: float = 10.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        key = (api_key or "").strip()
        if not key:
            raise ValueError(f"{self.name} API key is required")
        self.api_key = key
        self.base_url = (base_url or self.default_base_url).rstrip("/")
        if not self.base_url:
            raise ValueError(f"{self.name} base URL is required")

        self._owns_client = client is None
        if client is not None:
            self.client = client
        else:
            self.client = httpx.AsyncClient(
                timeout=httpx.Timeout(
                    timeout=request_timeout_seconds,
                    connect=connect_timeout_seconds,
                    read=request_timeout_seconds,
                    write=connect_timeout_seconds,
                ),
                headers=self.default_headers(),
            )

    def default_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "User-Agent": "SwarmRoute/0.2",
        }

    @classmethod
    def from_settings(cls, settings: Settings) -> "OpenAICompatibleProvider":
        key = settings.api_key_for(cls.name)
        if not key:
            raise ValueError(f"{cls.name} API key is not configured")
        return cls(
            api_key=key,
            request_timeout_seconds=settings.swarm_request_timeout_seconds,
            connect_timeout_seconds=settings.swarm_connect_timeout_seconds,
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self.client.aclose()

    # ------------------------------------------------------------------
    # Shared HTTP helpers
    # ------------------------------------------------------------------

    async def _discover_json(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        use_default_auth: bool = True,
    ) -> Any:
        try:
            if not use_default_auth:
                request = self.client.build_request("GET", url)
                request.headers.pop("authorization", None)
                for key, value in (headers or {}).items():
                    request.headers[key] = value
                response = await self.client.send(request)
            elif headers:
                response = await self.client.get(url, headers=headers)
            else:
                response = await self.client.get(url)
        except httpx.TimeoutException as exc:
            raise ProviderTransportError(f"{self.name} model discovery timed out: {exc}", timeout=True) from exc
        except httpx.HTTPError as exc:
            raise ProviderTransportError(f"{self.name} model discovery failed: {exc}") from exc

        body = _safe_json(response)
        if response.status_code >= 400:
            err = self.classify_error(
                response.status_code,
                dict(response.headers),
                body if body is not None else response.text,
            )
            raise RuntimeError(f"{self.name} model discovery failed: {err.type}: {err.message}")

        if not isinstance(body, (dict, list)):
            raise RuntimeError(f"{self.name} model discovery returned invalid JSON")
        if isinstance(body, dict) and body.get("error"):
            err = self.classify_error(200, dict(response.headers), body)
            raise RuntimeError(f"{self.name} model discovery failed: {err.type}: {err.message}")
        return body

    # ------------------------------------------------------------------
    # Chat
    # ------------------------------------------------------------------

    async def chat(self, payload: dict[str, Any], stream: bool = False) -> ProviderResponse | ProviderStream:
        model = payload.get("model")
        if not isinstance(model, str) or not model.strip():
            return ProviderResponse(400, body={"error": {"message": "payload.model is required"}})

        if stream:
            return await self._stream_chat(payload)
        return await self._chat_once(payload)

    async def _chat_once(self, payload: dict[str, Any]) -> ProviderResponse:
        try:
            response = await self.client.post(f"{self.base_url}/chat/completions", json=payload)
        except httpx.TimeoutException as exc:
            raise ProviderTransportError(f"{self.name} chat timed out: {exc}", timeout=True) from exc
        except httpx.HTTPError as exc:
            raise ProviderTransportError(f"{self.name} chat failed: {exc}") from exc

        body = _safe_json(response)
        return ProviderResponse(
            status_code=response.status_code,
            headers=dict(response.headers),
            body=body if isinstance(body, dict) else None,
            text=response.text if not isinstance(body, dict) else None,
        )

    async def _stream_chat(self, payload: dict[str, Any]) -> ProviderStream:
        try:
            request = self.client.build_request("POST", f"{self.base_url}/chat/completions", json=payload)
            response = await self.client.send(request, stream=True)
        except httpx.TimeoutException as exc:
            raise ProviderTransportError(f"{self.name} stream timed out before response: {exc}", timeout=True) from exc
        except httpx.HTTPError as exc:
            raise ProviderTransportError(f"{self.name} stream failed before response: {exc}") from exc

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
        retry_after = _retry_after_seconds(headers, body)

        if status == 401:
            return ProviderError(
                type=ErrorType.AUTH,
                message=message or f"{self.name} authentication failed",
                provider_wide=True,
                raw=body,
            )

        if status == 402:
            return ProviderError(
                type=ErrorType.CREDITS,
                message=message or f"{self.name} credits exhausted",
                provider_wide=True,
                raw=body,
            )

        if status == 403:
            if any(
                p in lowered
                for p in (
                    "model",
                    "not available",
                    "not enabled",
                    "paid",
                    "plan",
                    "free tier",
                    "entitlement",
                    "does not exist",
                )
            ):
                return ProviderError(
                    type=ErrorType.MODEL_NOT_FOUND,
                    message=message or f"{self.name} model access denied",
                    raw=body,
                )
            return ProviderError(
                type=ErrorType.AUTH,
                message=message or f"{self.name} authorization failed",
                provider_wide=True,
                raw=body,
            )

        if status == 404:
            return ProviderError(
                type=ErrorType.MODEL_NOT_FOUND,
                message=message or f"{self.name} model not found",
                raw=body,
            )

        if status == 408:
            return ProviderError(
                type=ErrorType.TIMEOUT,
                message=message or f"{self.name} request timed out",
                retry_after_seconds=retry_after,
                raw=body,
            )

        if status == 413:
            return ProviderError(
                type=ErrorType.CONTEXT_LENGTH,
                message=message or f"{self.name} request too large",
                raw=body,
            )

        if status == 400:
            if _looks_like_auth_message(lowered):
                return ProviderError(
                    type=ErrorType.AUTH,
                    message=message or f"{self.name} authentication failed",
                    provider_wide=True,
                    raw=body,
                )
            return self._classify_bad_request(message, body)

        if status == 429:
            if self._rate_limit_is_account_wide(lowered, body):
                return ProviderError(
                    type=ErrorType.RATE_LIMIT_ACCOUNT,
                    message=message or f"{self.name} account rate limit",
                    retry_after_seconds=retry_after,
                    provider_wide=True,
                    raw=body,
                )
            return ProviderError(
                type=ErrorType.RATE_LIMIT_MODEL,
                message=message or f"{self.name} model rate limit",
                retry_after_seconds=retry_after,
                raw=body,
            )

        if status in {500, 502, 503, 504}:
            return ProviderError(
                type=ErrorType.UPSTREAM,
                message=message or f"{self.name} upstream error {status}",
                retry_after_seconds=retry_after,
                provider_wide=_looks_provider_wide_outage(lowered),
                raw=body,
            )

        if isinstance(body, dict) and body.get("error") and status == 200:
            if "tool" in lowered or "function" in lowered:
                typ = ErrorType.TOOLS_UNSUPPORTED
            elif "context" in lowered or "token" in lowered or "too long" in lowered:
                typ = ErrorType.CONTEXT_LENGTH
            else:
                typ = ErrorType.UNKNOWN
            return ProviderError(type=typ, message=message, raw=body)

        if status >= 400:
            return ProviderError(
                type=ErrorType.UNKNOWN,
                message=message or f"{self.name} error {status}",
                retry_after_seconds=retry_after,
                raw=body,
            )

        return ProviderError(type=ErrorType.UNKNOWN, message=message, raw=body)

    def _rate_limit_is_account_wide(self, lowered_message: str, body: Any) -> bool:
        account_patterns = (
            "free-models-per-day",
            "free-models-per-min",
            "free-models-per-hour",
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
            "resource_exhausted",
            "organization",
            "plan limit",
        )
        if any(p in lowered_message for p in account_patterns):
            return True
        if isinstance(body, dict):
            err = body.get("error")
            if isinstance(err, dict):
                code = str(err.get("code") or err.get("status") or "").lower()
                if code in {"insufficient_quota", "insufficient_credits", "resource_exhausted"}:
                    return True
        return False

    def _classify_bad_request(self, message: str, body: Any) -> ProviderError:
        lowered = message.lower()

        context_patterns = (
            "context length",
            "context window",
            "maximum context",
            "max context",
            "too many tokens",
            "tokens exceed",
            "input is too long",
            "prompt is too long",
            "reduce the length",
            "maximum number of tokens",
            "token limit",
        )
        if any(p in lowered for p in context_patterns):
            return ProviderError(type=ErrorType.CONTEXT_LENGTH, message=message, raw=body)

        tool_patterns = (
            "tools are not supported",
            "tool calls are not supported",
            "tool calling is not supported",
            "tool calling unsupported",
            "tool_choice",
            "function calling",
            "functions are not supported",
            "does not support tools",
            "unsupported parameter: tools",
            "unsupported_parameter",
        )
        if any(p in lowered for p in tool_patterns):
            return ProviderError(type=ErrorType.TOOLS_UNSUPPORTED, message=message, raw=body)

        model_patterns = (
            "no endpoints found",
            "model not found",
            "model_not_found",
            "not a valid model",
            "invalid model",
            "unknown model",
            "no such model",
            "model is unavailable",
            "does not exist",
            "provider returned error",
        )
        if any(p in lowered for p in model_patterns):
            return ProviderError(type=ErrorType.MODEL_NOT_FOUND, message=message, raw=body)

        return ProviderError(type=ErrorType.BAD_REQUEST, message=message or "Bad request", raw=body)

    async def key_info(self) -> dict[str, Any]:
        # These providers do not expose an OpenRouter-style /key endpoint.
        return {"data": {"label": f"{self.name} (free models only)", "is_free_tier": True}}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _safe_json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except (json.JSONDecodeError, ValueError):
        return None


def _looks_like_auth_message(lowered_message: str) -> bool:
    patterns = (
        "api key not valid",
        "api key is invalid",
        "invalid api key",
        "missing api key",
        "api key expired",
        "incorrect api key",
        "authentication failed",
        "unauthorized",
        "unauthenticated",
        "permission denied",
    )
    return any(p in lowered_message for p in patterns)


def _looks_provider_wide_outage(lowered_message: str) -> bool:
    patterns = (
        "all providers are unavailable",
        "all providers unavailable",
        "no endpoints available",
        "no upstream providers",
        "service unavailable",
        "temporarily unavailable",
    )
    return any(p in lowered_message for p in patterns)


def _retry_after_seconds(headers: dict[str, str], body: Any) -> int | None:
    base = parse_retry_after(headers)
    if base is not None:
        return base

    normalized = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    for key in ("retry-after", "x-ratelimit-reset-requests", "x-ratelimit-reset-tokens"):
        value = normalized.get(key)
        if value:
            parsed = _parse_delay(value)
            if parsed is not None:
                return parsed

    if isinstance(body, dict):
        delay = _find_retry_delay(body)
        if delay is not None:
            return _parse_delay(delay)
    return None


def _find_retry_delay(value: Any) -> str | None:
    if isinstance(value, dict):
        for key in ("retryDelay", "retry_after", "retry_after_seconds"):
            raw = value.get(key)
            if isinstance(raw, (str, int, float)):
                return str(raw)
        for nested in value.values():
            found = _find_retry_delay(nested)
            if found is not None:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _find_retry_delay(item)
            if found is not None:
                return found
    return None


_DURATION_TOKEN = re.compile(r"(\d+(?:\.\d+)?)(ms|s|m|h)", re.IGNORECASE)


def _parse_delay(value: str) -> int | None:
    """Parse delay-seconds or Go-style durations like '2m59.5s'."""
    raw = str(value).strip().strip('"')
    if not raw:
        return None
    try:
        seconds = float(raw)
        return max(1, int(math.ceil(seconds))) if seconds > 0 else None
    except ValueError:
        pass

    matches = _DURATION_TOKEN.findall(raw)
    if not matches:
        return None
    total = 0.0
    for amount, unit in matches:
        number = float(amount)
        unit = unit.lower()
        if unit == "ms":
            total += number / 1000.0
        elif unit == "s":
            total += number
        elif unit == "m":
            total += number * 60.0
        elif unit == "h":
            total += number * 3600.0
    if total <= 0:
        return None
    return max(1, int(math.ceil(total)))
