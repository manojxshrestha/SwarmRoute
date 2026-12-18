"""
Tests for the SwarmRouter: selection, ranking, failover logic.
"""

import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

from core.config import Settings
from core.models import ErrorType, ModelInfo, ProviderError
from providers.base import Provider, ProviderResponse, ProviderStream
from core.router import AllModelsFailed, NoModelsAvailable, SwarmRouter
from core.storage import Storage


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def settings() -> Settings:
    return Settings(
        OPENROUTER_API_KEY="sk-or-test-key-123",
        SWARM_PROVIDERS="openrouter",
        SWARM_HOST="127.0.0.1",
        SWARM_PORT=20180,
        SWARM_CLIENT_API_KEY="test-client",
        SWARM_DB_PATH=":memory:",
        SWARM_MAX_RETRIES=3,
        SWARM_FREE_ONLY=True,
    )


@pytest_asyncio.fixture
async def storage() -> Any:
    s = Storage(":memory:")
    await s.init()
    try:
        yield s
    finally:
        await s.close()


class ControllableProvider(Provider):
    """Provider where we can control responses per call."""

    name = "test"

    def __init__(self):
        super().__init__()
        self.models: list[ModelInfo] = []
        self.responses: list[ProviderResponse | ProviderStream | Exception] = []
        self.model_responses: dict[str, list[ProviderResponse | ProviderStream | Exception]] = {}
        self.call_count = 0
        self.last_payload = None

    async def list_models(self) -> list[ModelInfo]:
        return self.models

    async def chat(self, payload: dict[str, Any], stream: bool = False) -> ProviderResponse | ProviderStream:
        self.call_count += 1
        self.last_payload = payload
        model_id = payload.get("model", "")
        
        # Check for model-specific responses first
        if model_id in self.model_responses and self.model_responses[model_id]:
            resp = self.model_responses[model_id].pop(0)
            if isinstance(resp, Exception):
                raise resp
            return resp
        
        # Fall back to global responses
        if not self.responses:
            return ProviderResponse(
                status_code=200,
                body={
                    "id": "test",
                    "choices": [{"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                },
            )
        resp = self.responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp

    def classify_error(self, status: int, headers: dict[str, str], body: Any) -> ProviderError:
        if isinstance(body, dict) and body.get("_error_type"):
            return ProviderError(
                type=ErrorType(body["_error_type"]),
                message=body.get("error", {}).get("message", "test error"),
                provider_wide=body.get("_provider_wide", False),
            )
        return ProviderError(type=ErrorType.UNKNOWN, message="unknown")

    async def key_info(self) -> dict[str, Any]:
        return {}


@pytest_asyncio.fixture
async def router(settings, storage) -> Any:
    provider = ControllableProvider()
    r = SwarmRouter(providers=[provider], storage=storage, settings=settings)
    yield r
    await r.aclose()


# ---------------------------------------------------------------------------
# Model selection tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_select_models_auto_mode(router: SwarmRouter, settings: Settings):
    """AUTO mode returns all compatible models ranked."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=32768, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-c", context_length=4096, supports_tools=False, is_free=True, is_available=True),
    ]
    await router.refresh_models(force=True)

    ranked = await router.select_models({"model": "auto"})

    assert len(ranked) == 3
    # model-b has larger context so ranks higher (context_bonus)
    assert ranked[0].model.model_id == "model-b"
    assert ranked[1].model.model_id == "model-a"
    # model-c has no tools so ranks last
    assert ranked[2].model.model_id == "model-c"


@pytest.mark.asyncio
async def test_select_models_filters_tools(router: SwarmRouter, settings: Settings):
    """Models without tool support are excluded when tools are required."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=32768, supports_tools=False, is_free=True, is_available=True),
    ]

    ranked = await router.select_models({"model": "auto", "tools": [{"type": "function", "function": {"name": "test"}}]})

    assert len(ranked) == 1
    assert ranked[0].model.model_id == "model-a"


@pytest.mark.asyncio
async def test_select_models_filters_context(router: SwarmRouter, settings: Settings):
    """Models with insufficient context are excluded."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=32768, supports_tools=True, is_free=True, is_available=True),
    ]

    # Request requiring 10000 tokens
    ranked = await router.select_models({"model": "auto", "max_tokens": 10000, "messages": [{"role": "user", "content": "x" * 4000}]})

    assert len(ranked) == 1
    assert ranked[0].model.model_id == "model-b"


@pytest.mark.asyncio
async def test_select_models_skips_cooling(router: SwarmRouter, storage: Storage, settings: Settings):
    """Models in cooldown are excluded from selection."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]

    # Put model-a in cooldown
    await storage.record_failure("test", "model-a", ErrorType.RATE_LIMIT_MODEL, cooldown_seconds=60)

    ranked = await router.select_models({"model": "auto"})

    assert len(ranked) == 1
    assert ranked[0].model.model_id == "model-b"


@pytest.mark.asyncio
async def test_select_models_explicit_model_first(router: SwarmRouter, settings: Settings):
    """Explicitly requested model is tried first."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]

    ranked = await router.select_models({"model": "test/model-b"})

    assert ranked[0].model.model_id == "model-b"


@pytest.mark.asyncio
async def test_select_models_raw_openrouter_id(router: SwarmRouter, settings: Settings):
    """Raw OpenRouter model ID (without provider prefix) is resolved."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]

    ranked = await router.select_models({"model": "model-a"})

    assert len(ranked) == 1
    assert ranked[0].model.model_id == "model-a"


# ---------------------------------------------------------------------------
# PINNED mode tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pinned_mode_respects_order(router: SwarmRouter, settings: Settings, storage: Storage):
    """PINNED mode uses models in configured order."""
    settings.swarm_mode = "pinned"
    settings.swarm_preferred_models = "test/model-b,test/model-a,test/model-c"

    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-c", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]

    ranked = await router.select_models({"model": "auto"})

    assert len(ranked) == 3
    assert ranked[0].model.model_id == "model-b"
    assert ranked[1].model.model_id == "model-a"
    assert ranked[2].model.model_id == "model-c"


@pytest.mark.asyncio
async def test_pinned_mode_skips_unavailable(router: SwarmRouter, settings: Settings, storage: Storage):
    """PINNED mode skips cooling/unavailable models but keeps order."""
    settings.swarm_mode = "pinned"
    settings.swarm_preferred_models = "test/model-a,test/model-b,test/model-c"

    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-c", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]

    # Put model-a in cooldown
    await storage.record_failure("test", "model-a", ErrorType.RATE_LIMIT_MODEL, cooldown_seconds=60)

    ranked = await router.select_models({"model": "auto"})

    assert len(ranked) == 2
    assert ranked[0].model.model_id == "model-b"
    assert ranked[1].model.model_id == "model-c"


# ---------------------------------------------------------------------------
# Non-streaming chat tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chat_success_first_try(router: SwarmRouter, settings: Settings):
    """Successful response on first attempt returns ChatResult."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]
    provider.responses = [
        ProviderResponse(
            status_code=200,
            body={
                "id": "chatcmpl-1",
                "choices": [{"message": {"role": "assistant", "content": "Hello"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
            },
        )
    ]

    result = await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})

    assert result.provider == "test"
    assert result.model_id == "model-a"
    assert result.response["choices"][0]["message"]["content"] == "Hello"


@pytest.mark.asyncio
async def test_chat_failover_on_model_rate_limit(router: SwarmRouter, settings: Settings, storage: Storage):
    """Model-level rate limit triggers failover to next model."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]
    provider.responses = [
        ProviderResponse(status_code=429, body={"_error_type": "RATE_LIMIT_MODEL", "error": {"message": "Rate limited"}}),
        ProviderResponse(
            status_code=200,
            body={
                "id": "chatcmpl-2",
                "choices": [{"message": {"role": "assistant", "content": "Success"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
            },
        ),
    ]

    result = await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})

    assert result.model_id == "model-b"
    assert result.response["choices"][0]["message"]["content"] == "Success"
    # model-a should be in cooldown
    stats = await storage.get_stats("test", "model-a")
    assert stats.is_cooling_down()


@pytest.mark.asyncio
async def test_chat_failover_on_context_length(router: SwarmRouter, settings: Settings):
    """Context length error triggers retry on larger model."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=4096, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=32768, supports_tools=True, is_free=True, is_available=True),
    ]
    await router.refresh_models(force=True)
    # Give model-a better stats so it ranks higher and gets tried first
    await router.storage.record_success("test", "model-a", 100.0)
    await router.storage.record_success("test", "model-a", 100.0)
    await router.storage.record_success("test", "model-a", 100.0)
    # Use model-specific responses
    provider.model_responses = {
        "model-a": [ProviderResponse(status_code=400, body={"_error_type": "CONTEXT_LENGTH", "error": {"message": "Context too long"}})],
        "model-b": [ProviderResponse(status_code=200, body={"id": "chatcmpl-3", "choices": [{"message": {"role": "assistant", "content": "Success"}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10}})],
    }

    result = await router.chat(
        {"model": "auto", "messages": [{"role": "user", "content": "x" * 10000}], "max_tokens": 1000}
    )
    assert result.model_id == "model-b"

    assert result.model_id == "model-b"


@pytest.mark.asyncio
async def test_chat_failover_on_tools_unsupported(router: SwarmRouter, settings: Settings):
    """Tools unsupported error triggers retry on tool-capable model."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=False, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]
    await router.refresh_models(force=True)
    # Give model-a better stats so it ranks higher and gets tried first
    await router.storage.record_success("test", "model-a", 100.0)
    await router.storage.record_success("test", "model-a", 100.0)
    await router.storage.record_success("test", "model-a", 100.0)
    # Use model-specific responses
    provider.model_responses = {
        "model-a": [ProviderResponse(status_code=400, body={"_error_type": "TOOLS_UNSUPPORTED", "error": {"message": "Tools not supported"}})],
        "model-b": [ProviderResponse(status_code=200, body={"id": "chatcmpl-4", "choices": [{"message": {"role": "assistant", "content": "Success"}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10}})],
    }

    result = await router.chat(
        {"model": "auto", "messages": [{"role": "user", "content": "Hi"}], "tools": [{"type": "function", "function": {"name": "test"}}]}
    )
    assert result.model_id == "model-b"

    assert result.model_id == "model-b"


@pytest.mark.asyncio
async def test_chat_stops_on_bad_request(router: SwarmRouter, settings: Settings):
    """BAD_REQUEST stops failover immediately."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]
    provider.responses = [
        ProviderResponse(status_code=400, body={"_error_type": "BAD_REQUEST", "error": {"message": "Invalid request"}}),
    ]

    with pytest.raises(AllModelsFailed) as exc_info:
        await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})

    assert exc_info.value.failures[0]["error_type"] == "BAD_REQUEST"
    # Only one attempt should have been made
    assert provider.call_count == 1


@pytest.mark.asyncio
async def test_chat_no_models_available(router: SwarmRouter, settings: Settings):
    """No compatible models raises NoModelsAvailable."""
    provider = router.providers["test"]
    provider.models = []

    with pytest.raises(NoModelsAvailable):
        await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})


@pytest.mark.asyncio
async def test_chat_explicit_model_not_found(router: SwarmRouter, settings: Settings):
    """Explicit model not in discovery raises NoModelsAvailable."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]

    with pytest.raises(NoModelsAvailable):
        await router.chat({"model": "test/nonexistent", "messages": [{"role": "user", "content": "Hi"}]})


# ---------------------------------------------------------------------------
# Provider cooldown tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_provider_cooldown_on_auth_error(router: SwarmRouter, settings: Settings, storage: Storage):
    """AUTH error disables the provider."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]
    provider.responses = [
        ProviderResponse(status_code=401, body={"_error_type": "AUTH", "error": {"message": "Invalid key"}, "_provider_wide": True}),
    ]

    with pytest.raises(AllModelsFailed):
        await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})

    status = await storage.get_provider_status("test")
    assert status.disabled is True


@pytest.mark.asyncio
async def test_provider_cooldown_on_credits_error(router: SwarmRouter, settings: Settings, storage: Storage):
    """CREDITS error disables the provider."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]
    provider.responses = [
        ProviderResponse(status_code=402, body={"_error_type": "CREDITS", "error": {"message": "No credits"}, "_provider_wide": True}),
    ]

    with pytest.raises(AllModelsFailed):
        await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})

    status = await storage.get_provider_status("test")
    assert status.disabled is True


@pytest.mark.asyncio
async def test_provider_cooldown_on_account_rate_limit(router: SwarmRouter, settings: Settings, storage: Storage):
    """RATE_LIMIT_ACCOUNT cools down the provider."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]
    provider.responses = [
        ProviderResponse(status_code=429, body={"_error_type": "RATE_LIMIT_ACCOUNT", "error": {"message": "Daily limit"}, "_provider_wide": True}),
    ]

    with pytest.raises(AllModelsFailed):
        await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})

    status = await storage.get_provider_status("test")
    assert status.cooldown_until is not None
    assert status.disabled is False


# ---------------------------------------------------------------------------
# SWARM mode tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_swarm_mode_races_models(router: SwarmRouter, settings: Settings):
    """SWARM mode races multiple models and returns first success."""
    settings.swarm_mode = "swarm"
    settings.swarm_swarm_size = 2

    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-c", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]
    await router.refresh_models(force=True)
    # model-b succeeds, model-a fails - use model-specific responses
    provider.model_responses = {
        "model-a": [ProviderResponse(status_code=500, body={"_error_type": "UPSTREAM", "error": {"message": "Server error"}})],
        "model-b": [ProviderResponse(status_code=200, body={"id": "1", "choices": [{"message": {"role": "assistant", "content": "B wins"}, "finish_reason": "stop"}], "usage": {}})],
    }

    result = await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})

    assert result.model_id == "model-b"
    assert result.response["choices"][0]["message"]["content"] == "B wins"


# ---------------------------------------------------------------------------
# Streaming tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stream_chat_success(router: SwarmRouter, settings: Settings):
    """Streaming chat returns selected model and chunk iterator."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True, supports_streaming=True),
    ]

    async def stream_chunks():
        yield b'data: {"choices":[{"delta":{"content":"Hello"}}]}\n\n'
        yield b'data: {"choices":[{"delta":{"content":" world"}}]}\n\n'
        yield b"data: [DONE]\n\n"

    provider.responses = [
        ProviderStream(status_code=200, headers={}, chunks=stream_chunks(), close=AsyncMock()),
    ]

    model_id, upstream = await router.stream_chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}], "stream": True})

    assert model_id == "test/model-a"
    chunks = []
    async for chunk in upstream:
        chunks.append(chunk)
    assert len(chunks) == 3


@pytest.mark.asyncio
async def test_stream_chat_failover_before_first_byte(router: SwarmRouter, settings: Settings):
    """Stream failover works if upstream fails with HTTP error before first byte."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True, supports_streaming=True),
        ModelInfo(provider="test", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True, supports_streaming=True),
    ]
    await router.refresh_models(force=True)
    # Give model-a better stats so it ranks higher and gets tried first
    await router.storage.record_success("test", "model-a", 100.0)
    await router.storage.record_success("test", "model-a", 100.0)
    await router.storage.record_success("test", "model-a", 100.0)

    async def failing_stream():
        yield b'data: {"error": {"message": "Rate limited"}}\n\n'

    async def success_stream():
        yield b'data: {"choices":[{"delta":{"content":"OK"}}]}\n\n'
        yield b"data: [DONE]\n\n"

    # Use HTTP 429 for failing stream so stream.ok is False and failover triggers
    provider.model_responses = {
        "model-a": [ProviderStream(status_code=429, headers={}, chunks=failing_stream(), close=AsyncMock())],
        "model-b": [ProviderStream(status_code=200, headers={}, chunks=success_stream(), close=AsyncMock())],
    }

    model_id, upstream = await router.stream_chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}], "stream": True})

    assert model_id == "test/model-b"
    chunks = []
    async for chunk in upstream:
        chunks.append(chunk)
    assert b"OK" in chunks[0]


# ---------------------------------------------------------------------------
# Retry limit tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_max_retries_respected(router: SwarmRouter, settings: Settings):
    """Max retries limits failover attempts."""
    settings.swarm_max_retries = 2

    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-c", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]
    provider.responses = [
        ProviderResponse(status_code=500, body={"_error_type": "UPSTREAM", "error": {"message": "Error 1"}}),
        ProviderResponse(status_code=500, body={"_error_type": "UPSTREAM", "error": {"message": "Error 2"}}),
        ProviderResponse(status_code=500, body={"_error_type": "UPSTREAM", "error": {"message": "Error 3"}}),
    ]

    with pytest.raises(AllModelsFailed) as exc_info:
        await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})

    # Should have tried exactly 2 models (max_retries)
    assert len(exc_info.value.failures) == 2