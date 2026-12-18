"""
Shared SwarmRoute data models.

Provider-specific code may keep raw upstream metadata, but the router, storage
and API layer should work only with these normalized records.
"""

from __future__ import annotations

import time
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, computed_field, field_validator


class SelectionMode(StrEnum):
    AUTO = "auto"
    PINNED = "pinned"
    SWARM = "swarm"


class ErrorType(StrEnum):
    RATE_LIMIT_MODEL = "RATE_LIMIT_MODEL"
    RATE_LIMIT_ACCOUNT = "RATE_LIMIT_ACCOUNT"
    AUTH = "AUTH"
    CREDITS = "CREDITS"
    MODEL_NOT_FOUND = "MODEL_NOT_FOUND"
    CONTEXT_LENGTH = "CONTEXT_LENGTH"
    TOOLS_UNSUPPORTED = "TOOLS_UNSUPPORTED"
    UPSTREAM = "UPSTREAM"
    TIMEOUT = "TIMEOUT"
    BAD_REQUEST = "BAD_REQUEST"
    UNKNOWN = "UNKNOWN"


MODEL_COOLDOWN_ERRORS: set[ErrorType] = {
    ErrorType.RATE_LIMIT_MODEL,
    ErrorType.MODEL_NOT_FOUND,
    ErrorType.CONTEXT_LENGTH,
    ErrorType.TOOLS_UNSUPPORTED,
    ErrorType.UPSTREAM,
    ErrorType.TIMEOUT,
    ErrorType.UNKNOWN,
}

PROVIDER_COOLDOWN_ERRORS: set[ErrorType] = {
    ErrorType.RATE_LIMIT_ACCOUNT,
    ErrorType.AUTH,
    ErrorType.CREDITS,
}


class ProviderError(BaseModel):
    """
    Normalized provider error.

    Only provider implementations should inspect raw upstream error bodies.
    The router acts on this record only.
    """

    type: ErrorType
    message: str = ""
    retry_after_seconds: int | None = None
    provider_wide: bool = False
    raw: Any | None = None

    @field_validator("retry_after_seconds")
    @classmethod
    def _positive_retry_after(cls, value: int | None) -> int | None:
        if value is None:
            return None
        return max(1, int(value))


class ModelInfo(BaseModel):
    """
    Provider-aware model metadata.

    `model_id` is the provider-native ID. `namespaced_id` is what SwarmRoute
    exposes to clients and uses internally for selection.
    """

    provider: str
    model_id: str
    display_name: str | None = None
    context_length: int | None = None
    supports_tools: bool = False
    supports_streaming: bool = True
    is_free: bool = False
    is_available: bool = True
    # Relative quality hint (0..1) used to rank unknown models in `auto` mode.
    quality_score: float = Field(default=0.0, ge=0.0, le=1.0)
    raw: dict[str, Any] = Field(default_factory=dict, exclude=True)

    @field_validator("provider")
    @classmethod
    def _provider_lower(cls, value: str) -> str:
        value = value.strip().lower()
        if not value:
            raise ValueError("provider must not be empty")
        if "/" in value:
            raise ValueError("provider must not contain '/'")
        return value

    @field_validator("model_id")
    @classmethod
    def _model_id_non_empty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("model_id must not be empty")
        return value

    @field_validator("context_length")
    @classmethod
    def _context_positive(cls, value: int | None) -> int | None:
        if value is None:
            return None
        return max(1, int(value))

    @computed_field
    @property
    def namespaced_id(self) -> str:
        return namespaced_model_id(self.provider, self.model_id)

    def compatible_with(self, req: "RequestRequirements") -> bool:
        if not self.is_available:
            return False
        if req.requires_tools and not self.supports_tools:
            return False
        if req.requires_streaming and not self.supports_streaming:
            return False
        if req.required_context_tokens and self.context_length:
            return self.context_length >= req.required_context_tokens
        return True


class ModelStats(BaseModel):
    provider: str
    model_id: str
    success_count: int = 0
    failure_count: int = 0
    average_latency_ms: float | None = None
    last_success_at: float | None = None
    last_failure_at: float | None = None
    model_cooldown_until: float | None = None
    last_error_type: ErrorType | None = None

    @computed_field
    @property
    def namespaced_id(self) -> str:
        return namespaced_model_id(self.provider, self.model_id)

    @property
    def total_count(self) -> int:
        return self.success_count + self.failure_count

    @property
    def success_rate_smoothed(self) -> float:
        # Laplace smoothing so unknown models start neutral, not at 0%.
        return (self.success_count + 1) / (self.total_count + 2)

    def is_cooling_down(self, now: float | None = None) -> bool:
        if not self.model_cooldown_until:
            return False
        return self.model_cooldown_until > (now or time.time())


class ProviderStatus(BaseModel):
    provider: str
    cooldown_until: float | None = None
    disabled: bool = False
    last_error_type: ErrorType | None = None
    last_error_message: str | None = None

    def is_cooling_down(self, now: float | None = None) -> bool:
        if not self.cooldown_until:
            return False
        return self.cooldown_until > (now or time.time())

    @property
    def available(self) -> bool:
        return not self.disabled and not self.is_cooling_down()


class ChatResult(BaseModel):
    provider: str
    model_id: str
    response: dict[str, Any]
    latency_ms: float

    @computed_field
    @property
    def namespaced_id(self) -> str:
        return namespaced_model_id(self.provider, self.model_id)


class RankedModel(BaseModel):
    model: ModelInfo
    stats: ModelStats
    score: float


class RequestRequirements(BaseModel):
    requires_tools: bool = False
    requires_streaming: bool = False
    required_context_tokens: int | None = None


class SelectionTrace(BaseModel):
    requested_model: str
    candidates_seen: int = 0
    candidates_compatible: int = 0
    skipped: list[dict[str, str]] = Field(default_factory=list)


class CompletionFailure(BaseModel):
    provider: str
    model_id: str
    error_type: ErrorType
    message: str = ""
    status_code: int | None = None

    @computed_field
    @property
    def namespaced_id(self) -> str:
        return namespaced_model_id(self.provider, self.model_id)


def namespaced_model_id(provider: str, model_id: str) -> str:
    provider = provider.strip().lower()
    model_id = model_id.strip()
    if not provider or not model_id:
        raise ValueError("provider and model_id are required")
    return f"{provider}/{model_id}"


KNOWN_PROVIDER_PREFIXES: frozenset[str] = frozenset(
    {"openrouter", "requesty", "gemini", "groq", "cloudflare", "vaaya", "zabio"}
)


def infer_model_quality(model_id: str) -> float:
    """
    Best-effort quality hint for `auto` ranking among free models.

    Providers use this when they have no explicit quality metadata. The router
    still prefers measured reliability/latency once stats exist; this only
    separates unknown models so weaker tiny/free models are not picked first.
    """
    mid = model_id.strip().lower()
    if not mid:
        return 0.5

    # Gemini Flash / Flash-Lite families available on the free tier.
    if "gemini-3.8-flash" in mid:
        return 0.97
    if "gemini-3.7-flash" in mid:
        return 0.96
    if "gemini-3.6-flash" in mid:
        return 0.95
    if "gemini-3.5-flash-lite" in mid:
        return 0.93
    if "gemini-3.5-flash" in mid:
        return 0.95
    if "gemini-flash-lite-latest" in mid:
        return 0.91
    if "gemini-flash-latest" in mid:
        return 0.92
    if "gemini-3.1-flash-lite" in mid:
        return 0.9
    if "gemini-3-flash" in mid:
        return 0.9
    if "gemini-2.5-flash-lite" in mid:
        return 0.83
    if "gemini-2.5-flash" in mid:
        return 0.87

    # Strong open/free coding + reasoning families.
    if "nemotron-3-ultra" in mid:
        return 0.94
    if "nemotron-3.5-lightning" in mid:
        return 0.88
    if "nemotron-3-nano" in mid:
        return 0.7
    if (
        "deepseek-v4.1-flash" in mid
        or "deepseek-v4-flash" in mid
        or "deepseek-flash" in mid
    ):
        return 0.87
    if "deepseek-v4-pro" in mid or "deepseek-v3" in mid or "deepseek-chat" in mid:
        return 0.86
    if "glm-5" in mid:
        return 0.9
    if "glm-4.7" in mid:
        return 0.8
    if "gpt-oss-120b" in mid:
        return 0.86
    if "gpt-oss-20b" in mid:
        return 0.72
    if "qwen3.8-27b" in mid or "qwen3.5-27b" in mid or "qwen3-coder" in mid:
        return 0.86
    if "qwen3.5-9b" in mid:
        return 0.68
    if "qwen2.5-coder-32b" in mid:
        return 0.72
    if "qwen" in mid:
        return 0.78
    if "gemma-4-31b" in mid:
        return 0.78
    if "gemma-4-26b" in mid:
        return 0.74
    if "llama-3.3-70b" in mid or "llama-3.1-70b" in mid:
        return 0.8
    if "llama-4-scout" in mid:
        return 0.76
    if "llama-3.2-11b" in mid:
        return 0.45
    if "mistral-small" in mid:
        return 0.72
    if "mistral-7b" in mid:
        return 0.35
    if "granite" in mid:
        return 0.55
    if "sea-lion" in mid:
        return 0.5
    if "allam" in mid:
        return 0.42
    if "safeguard" in mid:
        return 0.35
    if "vaaya/free" in mid:
        return 0.9
    if "openrouter/free" in mid:
        return 0.88
    return 0.5


def split_namespaced_model_id(value: str, default_provider: str = "openrouter") -> tuple[str, str]:
    """
    Parse model references.

    Accepted:
      auto
      swarm
      openrouter/qwen/qwen3-coder:free
      qwen/qwen3-coder:free       -> openrouter/qwen/qwen3-coder:free
      groq/openai/gpt-oss-120b    -> groq/openai/gpt-oss-120b

    Because model IDs themselves may contain '/', this treats references that
    start with a known provider prefix as namespaced and everything else as a
    legacy raw OpenRouter model ID.
    """
    value = value.strip()
    if not value:
        raise ValueError("model reference must not be empty")
    if value in {"auto", "swarm"}:
        return ("swarmroute", value)

    prefix = value.split("/", 1)[0].lower()
    if prefix in KNOWN_PROVIDER_PREFIXES and "/" in value:
        provider, model_id = value.split("/", 1)
        return provider.lower(), model_id

    return default_provider, value


def normalize_model_reference(value: str, default_provider: str = "openrouter") -> str:
    if value in {"auto", "swarm"}:
        return value
    provider, model_id = split_namespaced_model_id(value, default_provider=default_provider)
    return namespaced_model_id(provider, model_id)


def estimate_required_context_tokens(body: dict[str, Any]) -> int | None:
    """
    Lightweight context estimate without tokenization dependencies.

    This is deliberately conservative enough to avoid obviously bad choices, but
    not strict enough to reject valid requests just because tokenization differs.
    """
    messages = body.get("messages") or []
    chars = 0

    for msg in messages:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if isinstance(content, str):
            chars += len(content)
        elif isinstance(content, list):
            # OpenAI multimodal content is often a list of text/image parts.
            for part in content:
                if isinstance(part, dict):
                    chars += len(str(part.get("text") or part.get("image_url") or ""))
                else:
                    chars += len(str(part))
        elif content is not None:
            chars += len(str(content))

    for key in ("tools", "functions", "response_format"):
        if key in body and body[key] is not None:
            chars += len(str(body[key]))

    prompt_tokens_estimate = max(1, chars // 4)
    max_tokens = body.get("max_tokens")
    try:
        max_output_tokens = int(max_tokens) if max_tokens is not None else 0
    except (TypeError, ValueError):
        max_output_tokens = 0

    return prompt_tokens_estimate + max_output_tokens


def request_requirements(body: dict[str, Any]) -> RequestRequirements:
    return RequestRequirements(
        requires_tools=bool(body.get("tools") or body.get("functions")),
        requires_streaming=bool(body.get("stream")),
        required_context_tokens=estimate_required_context_tokens(body),
    )


def openai_model_object(model_id: str, owned_by: str = "swarmroute") -> dict[str, Any]:
    """Reusable OpenAI-compatible /v1/models shape."""
    return {
        "id": model_id,
        "object": "model",
        "created": 0,
        "owned_by": owned_by,
    }


def is_provider_level_error(error_type: ErrorType) -> bool:
    return error_type in PROVIDER_COOLDOWN_ERRORS


def is_model_level_error(error_type: ErrorType) -> bool:
    return error_type in MODEL_COOLDOWN_ERRORS


def should_retry_error(error_type: ErrorType) -> bool:
    if error_type == ErrorType.BAD_REQUEST:
        return False
    return error_type in MODEL_COOLDOWN_ERRORS or error_type in PROVIDER_COOLDOWN_ERRORS
