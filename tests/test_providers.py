"""
Tests for the OpenRouter provider.
"""

import json
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from core.config import Settings
from core.models import ErrorType, ModelInfo
from providers.openrouter import OpenRouterProvider, _is_free, _redact_key_info, _supports_tools


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def provider_settings() -> Settings:
    """Settings with a test OpenRouter key."""
    return Settings(
        OPENROUTER_API_KEY="sk-or-test-key-123",
        SWARM_PROVIDERS="openrouter",
        SWARM_HOST="127.0.0.1",
        SWARM_PORT=20180,
        SWARM_CLIENT_API_KEY="test-client",
        SWARM_DB_PATH=":memory:",
    )


@pytest.fixture
def provider(provider_settings: Settings) -> OpenRouterProvider:
    """OpenRouterProvider with a mocked HTTP client."""
    p = OpenRouterProvider.from_settings(provider_settings)
    # Replace the clients list with mocks
    mock_client = AsyncMock(spec=httpx.AsyncClient)
    p.clients = [mock_client]
    p._owns_clients = False  # Don't try to close the mock
    return p


# ---------------------------------------------------------------------------
# Model discovery tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_models_parses_response(provider: OpenRouterProvider):
    """Discovered models are normalized to ModelInfo records."""
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "data": [
            {
                "id": "openrouter/auto",
                "name": "Auto Router",
                "context_length": 128000,
                "supported_parameters": ["tools", "tool_choice", "stream"],
                "pricing": {"prompt": "0", "completion": "0"},
                "architecture": {"capabilities": ["tools"]},
            },
            {
                "id": "qwen/qwen3-coder:free",
                "name": "Qwen3 Coder (Free)",
                "context_length": 32768,
                "supported_parameters": ["stream"],
                "pricing": {"prompt": "0", "completion": "0"},
            },
            {
                "id": "anthropic/claude-3.5-sonnet",
                "name": "Claude 3.5 Sonnet",
                "context_length": 200000,
                "supported_parameters": ["tools", "tool_choice", "stream"],
                "pricing": {"prompt": "3", "completion": "15"},
            },
        ]
    }
    provider.current_client.get = AsyncMock(return_value=mock_response)

    models = await provider.list_models()

    assert len(models) == 3
    # Check first model (auto)
    assert models[0].provider == "openrouter"
    assert models[0].model_id == "openrouter/auto"
    assert models[0].context_length == 128000
    assert models[0].supports_tools is True
    assert models[0].is_free is True
    # Check second model (qwen free)
    assert models[1].model_id == "qwen/qwen3-coder:free"
    assert models[1].is_free is True
    # Check third model (claude paid)
    assert models[2].model_id == "anthropic/claude-3.5-sonnet"
    assert models[2].is_free is False
    assert models[2].supports_tools is True


@pytest.mark.asyncio
async def test_list_models_handles_timeout(provider: OpenRouterProvider):
    """Timeout during discovery raises ProviderTransportError with timeout=True."""
    provider.current_client.get = AsyncMock(side_effect=httpx.TimeoutException("timeout"))

    from providers.base import ProviderTransportError

    with pytest.raises(ProviderTransportError) as exc_info:
        await provider.list_models()

    assert exc_info.value.timeout is True


@pytest.mark.asyncio
async def test_list_models_handles_http_error(provider: OpenRouterProvider):
    """HTTP error during discovery raises ProviderTransportError."""
    provider.current_client.get = AsyncMock(side_effect=httpx.HTTPError("connection failed"))

    from providers.base import ProviderTransportError

    with pytest.raises(ProviderTransportError) as exc_info:
        await provider.list_models()

    assert exc_info.value.timeout is False


# ---------------------------------------------------------------------------
# Chat tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chat_non_streaming_success(provider: OpenRouterProvider):
    """Non-streaming chat returns ProviderResponse with parsed body."""
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "id": "chatcmpl-123",
        "object": "chat.completion",
        "created": 1234567890,
        "model": "qwen/qwen3-coder:free",
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": "Hello!"}, "finish_reason": "stop"}
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }
    provider.current_client.post = AsyncMock(return_value=mock_response)

    response = await provider.chat({"model": "qwen/qwen3-coder:free", "messages": [{"role": "user", "content": "Hi"}]})

    assert response.status_code == 200
    assert response.ok is True
    assert response.body["choices"][0]["message"]["content"] == "Hello!"


@pytest.mark.asyncio
async def test_chat_rejects_namespaced_model_id(provider: OpenRouterProvider):
    """Provider rejects namespaced model IDs to prevent leaks."""
    response = await provider.chat({"model": "openrouter/qwen/qwen3-coder:free", "messages": [{"role": "user", "content": "Hi"}]})

    assert response.status_code == 400
    assert response.body["error"]["message"] == "provider received namespaced model ID"


@pytest.mark.asyncio
async def test_chat_handles_timeout(provider: OpenRouterProvider):
    """Timeout during chat raises ProviderTransportError with timeout=True."""
    provider.current_client.post = AsyncMock(side_effect=httpx.TimeoutException("timeout"))

    from providers.base import ProviderTransportError

    with pytest.raises(ProviderTransportError) as exc_info:
        await provider.chat({"model": "test/model", "messages": [{"role": "user", "content": "Hi"}]})

    assert exc_info.value.timeout is True


# ---------------------------------------------------------------------------
# Streaming tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stream_chat_success(provider: OpenRouterProvider):
    """Streaming chat returns ProviderStream with chunk iterator."""

    async def mock_aiter_raw():
        yield b'data: {"choices":[{"delta":{"content":"Hello"}}]}\n\n'
        yield b'data: {"choices":[{"delta":{"content":" world"}}]}\n\n'
        yield b"data: [DONE]\n\n"

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.headers = {"content-type": "text/event-stream"}
    mock_response.aiter_raw = mock_aiter_raw
    mock_response.aclose = AsyncMock()

    provider.current_client.send = AsyncMock(return_value=mock_response)
    provider.current_client.build_request = MagicMock(return_value=MagicMock())

    stream = await provider.chat({"model": "test/model", "messages": [{"role": "user", "content": "Hi"}]}, stream=True)

    assert stream.status_code == 200
    assert stream.ok is True
    assert stream.chunks is not None

    # Consume the stream
    chunks = []
    async for chunk in stream.chunks:
        chunks.append(chunk)
    await stream.aclose()

    assert len(chunks) == 3
    assert b"Hello" in chunks[0]
    assert b"world" in chunks[1]
    assert b"[DONE]" in chunks[2]


@pytest.mark.asyncio
async def test_stream_chat_upstream_error(provider: OpenRouterProvider):
    """Streaming chat with upstream error returns ProviderStream with error body."""
    mock_response = MagicMock()
    mock_response.status_code = 429
    mock_response.headers = {}
    mock_response.aread = AsyncMock(return_value=b'{"error": {"message": "Rate limited"}}')
    mock_response.aclose = AsyncMock()

    provider.current_client.send = AsyncMock(return_value=mock_response)
    provider.current_client.build_request = MagicMock(return_value=MagicMock())

    stream = await provider.chat({"model": "test/model", "messages": [{"role": "user", "content": "Hi"}]}, stream=True)

    assert stream.status_code == 429
    assert stream.ok is False
    assert stream.chunks is None
    assert stream.body is not None
    assert "Rate limited" in str(stream.body)


# ---------------------------------------------------------------------------
# Error classification tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "status,body,expected_type,provider_wide",
    [
        (401, {"error": {"message": "Invalid API key"}}, ErrorType.AUTH, True),
        (402, {"error": {"message": "Insufficient credits"}}, ErrorType.CREDITS, True),
        (404, {"error": {"message": "Model not found"}}, ErrorType.MODEL_NOT_FOUND, False),
        (
            429,
            {"error": {"message": "Rate limit exceeded for this model"}},
            ErrorType.RATE_LIMIT_MODEL,
            False,
        ),
        (
            429,
            {"error": {"message": "Daily free-models-per-day limit exceeded"}},
            ErrorType.RATE_LIMIT_ACCOUNT,
            True,
        ),
        (
            429,
            {"error": {"code": "rate_limit_exceeded", "metadata": {"raw": "quota exceeded"}}},
            ErrorType.RATE_LIMIT_ACCOUNT,
            True,
        ),
        (500, {"error": {"message": "Internal server error"}}, ErrorType.UPSTREAM, False),
        (503, {"error": {"message": "All providers unavailable"}}, ErrorType.UPSTREAM, True),
        (408, {}, ErrorType.TIMEOUT, False),
    ],
)
def test_classify_error(provider: OpenRouterProvider, status: int, body: dict, expected_type: ErrorType, provider_wide: bool):
    """Error classification maps status codes and messages to normalized types."""
    err = provider.classify_error(status, {}, body)

    assert err.type == expected_type
    assert err.provider_wide == provider_wide


def test_classify_error_free_tier_minute_is_account_wide(provider: OpenRouterProvider):
    """OpenRouter's 20/min free-tier 429 is key-level, not model-level."""
    reset_ms = int((time.time() + 45) * 1000)
    body = {
        "error": {
            "message": "Rate limit exceeded: free-models-per-min",
            "code": 429,
            "metadata": {"limit_source": "openrouter_free_tier_minute"},
        }
    }
    err = provider.classify_error(429, {"X-RateLimit-Reset": str(reset_ms)}, body)

    assert err.type == ErrorType.RATE_LIMIT_ACCOUNT
    assert err.provider_wide is True
    assert err.retry_after_seconds is not None
    assert 43 <= err.retry_after_seconds <= 46


def test_classify_error_free_tier_daily_uses_reset_header(provider: OpenRouterProvider):
    """Daily limit 429 carries retry_after from X-RateLimit-Reset (epoch ms)."""
    reset_ms = int((time.time() + 3600) * 1000)
    body = {
        "error": {
            "message": "Rate limit exceeded: free-models-per-day. Add 10 credits to unlock 1000 free model requests per day",
            "code": 429,
            "metadata": {"limit_source": "openrouter_free_tier_daily"},
        }
    }
    err = provider.classify_error(429, {"x-ratelimit-reset": str(reset_ms)}, body)

    assert err.type == ErrorType.RATE_LIMIT_ACCOUNT
    assert err.retry_after_seconds is not None
    assert 3598 <= err.retry_after_seconds <= 3601


def test_classify_error_provider_model_rate_limit_stays_model_level(provider: OpenRouterProvider):
    """An upstream provider rate limit should fail over to another model."""
    body = {
        "error": {
            "message": "Rate limit exceeded",
            "code": 429,
            "metadata": {"provider_name": "NVIDIA"},
        }
    }
    err = provider.classify_error(429, {}, body)

    assert err.type == ErrorType.RATE_LIMIT_MODEL
    assert err.provider_wide is False


def test_classify_bad_request_context_length(provider: OpenRouterProvider):
    """400 with context length message -> CONTEXT_LENGTH."""
    err = provider.classify_error(400, {}, {"error": {"message": "Context length exceeded, reduce the length"}})

    assert err.type == ErrorType.CONTEXT_LENGTH


def test_classify_bad_request_tools_unsupported(provider: OpenRouterProvider):
    """400 with tools unsupported message -> TOOLS_UNSUPPORTED."""
    err = provider.classify_error(400, {}, {"error": {"message": "Tools are not supported for this model"}})

    assert err.type == ErrorType.TOOLS_UNSUPPORTED


def test_classify_bad_request_model_not_found(provider: OpenRouterProvider):
    """400 with model not found message -> MODEL_NOT_FOUND."""
    err = provider.classify_error(400, {}, {"error": {"message": "No endpoints found for model"}})

    assert err.type == ErrorType.MODEL_NOT_FOUND


def test_classify_bad_request_other(provider: OpenRouterProvider):
    """400 with unrelated message -> BAD_REQUEST."""
    err = provider.classify_error(400, {}, {"error": {"message": "Invalid parameter 'foo'"}})

    assert err.type == ErrorType.BAD_REQUEST


# ---------------------------------------------------------------------------
# Key info tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_key_info_redacts_secrets(provider: OpenRouterProvider):
    """key_info redacts API keys from the response."""
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "data": {
            "label": "Test Key",
            "limit": 1000,
            "usage": 100,
            "key": "sk-or-abcdef123456",
            "authorization": "Bearer sk-or-secret",
        }
    }
    provider.current_client.get = AsyncMock(return_value=mock_response)

    info = await provider.key_info()

    # The response has nested "data" key
    assert "sk-or-***" in json.dumps(info)
    assert "sk-or-abcdef123456" not in json.dumps(info)
    assert info.get("data", {}).get("label") == "Test Key"
    assert info.get("data", {}).get("limit") == 1000
    # The secret-like keys should be redacted
    assert info.get("data", {}).get("key") == "sk-or-***"
    assert info.get("data", {}).get("authorization") == "sk-or-***"


# ---------------------------------------------------------------------------
# Metadata inference tests
# ---------------------------------------------------------------------------


def test_is_free_detects_free_suffix():
    """Models ending with :free are detected as free."""
    item = {"id": "qwen/qwen3-coder:free", "pricing": {"prompt": "1", "completion": "2"}}
    assert _is_free(item) is True


def test_is_free_detects_zero_pricing():
    """Models with zero pricing are detected as free."""
    item = {"id": "some/model", "pricing": {"prompt": "0", "completion": "0"}}
    assert _is_free(item) is True


def test_is_free_rejects_missing_pricing():
    """Missing pricing does not imply free."""
    item = {"id": "some/model", "pricing": {}}
    assert _is_free(item) is False


def test_supports_tools_detects_explicit_metadata():
    """Explicit supported_parameters.tools is respected."""
    item = {"id": "test/model", "supported_parameters": ["tools", "tool_choice", "stream"]}
    assert _supports_tools(item) is True


def test_supports_tools_detects_architecture():
    """Architecture capabilities with 'tool' are respected."""
    item = {"id": "test/model", "architecture": {"capabilities": ["tool_calling", "vision"]}}
    assert _supports_tools(item) is True


def test_supports_tools_fallback_known_families():
    """Known tool-capable model families are detected."""
    for family in ["qwen", "deepseek", "glm", "kimi", "llama-3.1", "mistral"]:
        item = {"id": f"{family}/test-model", "supported_parameters": []}
        assert _supports_tools(item) is True, f"Family {family} should support tools"


def test_supports_tools_unknown_family():
    """Unknown families without metadata default to False."""
    item = {"id": "unknown/model-xyz", "supported_parameters": []}
    assert _supports_tools(item) is False


# ---------------------------------------------------------------------------
# Redaction tests
# ---------------------------------------------------------------------------


def test_redact_key_info_nested():
    """Redaction works on nested dicts and lists."""
    body = {
        "data": {
            "key": "sk-or-secret123",
            "nested": {"authorization": "Bearer sk-or-another456"},
            "list": ["sk-or-inlist789", "normal"],
        }
    }
    result = _redact_key_info(body)

    assert result["data"]["key"] == "sk-or-***"
    assert result["data"]["nested"]["authorization"] == "sk-or-***"
    assert result["data"]["list"][0] == "sk-or-***"
    assert result["data"]["list"][1] == "normal"


def test_redact_key_info_preserves_useful_fields():
    """Limit/usage fields are preserved."""
    body = {"data": {"label": "Test", "limit": 100, "usage": 50, "key": "sk-or-secret"}}
    result = _redact_key_info(body)

    assert result["data"]["label"] == "Test"
    assert result["data"]["limit"] == 100
    assert result["data"]["usage"] == 50