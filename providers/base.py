"""
Provider boundary for SwarmRoute.

A provider is the only place that knows upstream URLs, auth headers, response
quirks and error strings. It returns normalized ModelInfo records, plain
ProviderResponse / ProviderStream wrappers, and ProviderError classifications.
The router, storage and API layer depend on this module only.

Rules:
  - A provider normally holds one API key. Multi-key rotation is optional and
    uses the small key-rotation hooks on Provider below.
  - Only classify_error() may inspect raw upstream error bodies.
  - chat() must never raise for an upstream HTTP error; it returns the status
    and body so the router can classify and fail over. It may raise
    ProviderTransportError for network-level failures (DNS, connect, timeout).
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any, AsyncIterator, Awaitable, Callable

from core.models import ErrorType, ModelInfo, ProviderError

CloseFn = Callable[[], Awaitable[None]]


class ProviderTransportError(Exception):
    """
    Network-level failure before any HTTP status was received.

    Providers raise this for connect errors, DNS failures and read timeouts.
    The router treats it as TIMEOUT (if `timeout=True`) or UPSTREAM and cools
    down the model, not the provider.
    """

    def __init__(self, message: str, timeout: bool = False) -> None:
        super().__init__(message)
        self.timeout = timeout

    def to_error(self) -> ProviderError:
        return ProviderError(
            type=ErrorType.TIMEOUT if self.timeout else ErrorType.UPSTREAM,
            message=str(self),
            provider_wide=False,
        )


class ProviderResponse:
    """Non-streaming result. `body` is parsed JSON when available, else None."""

    __slots__ = ("status_code", "headers", "body", "text")

    def __init__(
        self,
        status_code: int,
        headers: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
        text: str | None = None,
    ) -> None:
        self.status_code = status_code
        self.headers = _lower_headers(headers)
        self.body = body
        self.text = text

    @property
    def ok(self) -> bool:
        """
        True only for a usable chat completion.

        Some gateways return HTTP 200 with an `error` object in the body, so a
        2xx status alone is not enough.
        """
        if self.status_code != 200 or not isinstance(self.body, dict):
            return False
        if self.body.get("error"):
            return False
        return bool(self.body.get("choices"))

    def error_payload(self) -> Any:
        """What classify_error() should look at: JSON body if present, else text."""
        return self.body if self.body is not None else self.text


class ProviderStream:
    """
    Streaming result.

    On success: `status_code == 200` and `chunks` yields raw SSE bytes exactly
    as the upstream sent them (the router relays them untouched).
    On failure: `chunks is None` and `body`/`text` hold the upstream error so
    the router can classify it and fail over before anything reaches the client.
    Always call `aclose()` when done, on every path.
    """

    __slots__ = ("status_code", "headers", "chunks", "body", "text", "_close", "_closed")

    def __init__(
        self,
        status_code: int,
        headers: dict[str, str] | None = None,
        chunks: AsyncIterator[bytes] | None = None,
        body: dict[str, Any] | None = None,
        text: str | None = None,
        close: CloseFn | None = None,
    ) -> None:
        self.status_code = status_code
        self.headers = _lower_headers(headers)
        self.chunks = chunks
        self.body = body
        self.text = text
        self._close = close
        self._closed = False

    @property
    def ok(self) -> bool:
        return self.status_code == 200 and self.chunks is not None

    def error_payload(self) -> Any:
        return self.body if self.body is not None else self.text

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._close is not None:
            try:
                await self._close()
            except Exception:
                # Closing a dead upstream connection must never surface to the client.
                pass


class Provider(ABC):
    """
    Minimal provider interface. The four abstract operations plus optional
    multi-key rotation hooks.

    Subclasses set `name` to a lowercase identifier without '/', which becomes
    the namespace prefix in model IDs (e.g. "openrouter/qwen/qwen3-coder:free").
    """

    name: str = ""

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if cls.__dict__.get("name") is not None and cls.name:
            if cls.name != cls.name.lower() or "/" in cls.name:
                raise TypeError(f"Provider name {cls.name!r} must be lowercase and contain no '/'")

    @abstractmethod
    async def list_models(self) -> list[ModelInfo]:
        """
        Discover models and return normalized records with `provider == self.name`.
        Raise on total failure; the router keeps the previous cache in that case.
        """

    @abstractmethod
    async def chat(self, payload: dict[str, Any], stream: bool = False) -> ProviderResponse | ProviderStream:
        """
        Send an OpenAI-style chat completion payload. `payload["model"]` is the
        provider-native model ID (not namespaced). Return a ProviderResponse
        when `stream` is False, a ProviderStream when True. Do not raise for
        HTTP error statuses; raise ProviderTransportError for network failures.
        """

    @abstractmethod
    def classify_error(self, status: int, headers: dict[str, str], body: Any) -> ProviderError:
        """
        Map an upstream failure to a normalized ProviderError. This is the only
        method allowed to read raw upstream error strings. Must set
        `provider_wide=True` for account-level conditions (quota, auth, credits).
        """

    @abstractmethod
    async def key_info(self) -> dict[str, Any]:
        """
        Account/key limit information if the provider supports it, else {}.
        Never include the key itself in the returned dict.
        """

    # ------------------------------------------------------------------
    # Optional multi-key rotation hooks
    # ------------------------------------------------------------------

    @property
    def current_key_index(self) -> int | None:
        """Key that the next `chat()` call will use, or None without a pool.

        Captured by the router before each call so the key that actually
        failed is cooled down, even if another request rotated the pool.
        """
        return None

    @property
    def key_rotation_limit(self) -> int:
        """Maximum same-model retries after rotating keys. 0 disables rotation."""
        return 0

    def set_key_cooldown(self, key_index: int, seconds: float) -> None:
        """Put one key in cooldown. Default is a no-op."""
        return None

    def rotate_key(self, failed_key_index: int | None = None) -> bool:
        """
        Select the next usable key, avoiding the key that just failed.

        Returns True if a usable key was selected. Providers with a single key
        return False by default.
        """
        return False

    def key_rotation_wait_seconds(self) -> float | None:
        """
        Seconds until at least one key is usable again, or None if unknown.

        Used to keep a provider cooldown aligned with the key pool instead of
        applying a longer fixed cooldown than the keys actually need.
        """
        return None

    async def aclose(self) -> None:
        """Release HTTP connections at shutdown. Default is a no-op."""
        return None

    def __repr__(self) -> str:
        return f"<Provider {self.name}>"


# ---------------------------------------------------------------------------
# Small helpers shared by provider implementations
# ---------------------------------------------------------------------------


def _lower_headers(headers: dict[str, str] | None) -> dict[str, str]:
    if not headers:
        return {}
    return {str(k).lower(): str(v) for k, v in headers.items()}


def parse_retry_after(headers: dict[str, str]) -> int | None:
    """Seconds from a Retry-After header (delay-seconds form only), else None."""
    value = _lower_headers(headers).get("retry-after")
    if value is None:
        return None
    try:
        seconds = int(float(value))
    except ValueError:
        return None  # HTTP-date form: ignore and let the router use its default
    return max(1, seconds)


def extract_error_message(body: Any) -> str:
    """
    Best-effort human message from an upstream error body.

    Handles {"error": {"message": ...}}, {"error": "..."}, {"message": ...},
    raw strings, and SSE-wrapped 'data: {...}' error lines.
    """
    if body is None:
        return ""
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    if isinstance(body, str):
        text = body.strip()
        if text.startswith("data:"):
            text = text[5:].strip()
        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            return text
        return extract_error_message(parsed)
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("code") or err.get("type")
            meta = err.get("metadata")
            if isinstance(meta, dict) and meta.get("raw"):
                # OpenRouter nests the upstream provider's message here.
                return f"{msg}: {meta['raw']}" if msg else str(meta["raw"])
            return str(msg) if msg else json.dumps(err)
        if isinstance(err, str):
            return err
        errors = body.get("errors")
        if isinstance(errors, list) and errors:
            # Cloudflare-style list of error objects.
            parts = []
            for item in errors:
                if isinstance(item, dict):
                    msg = item.get("message") or item.get("code")
                    if msg:
                        parts.append(str(msg))
                elif item:
                    parts.append(str(item))
            if parts:
                return "; ".join(parts)
        if body.get("message"):
            return str(body["message"])
        if body.get("detail"):
            return str(body["detail"])
        return json.dumps(body)[:500]
    return str(body)


def parse_json_bytes(raw: bytes) -> dict[str, Any] | None:
    """Parse an error body read from a failed stream, tolerating non-JSON."""
    if not raw:
        return None
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except Exception:
        return {"raw": raw.decode("utf-8", errors="replace")[:1000]}
    return parsed if isinstance(parsed, dict) else {"raw": parsed}
