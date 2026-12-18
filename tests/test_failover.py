"""
Tests for failover behavior across different error types.
"""

from typing import Any

import pytest
import pytest_asyncio

from core.config import Settings
from core.models import ErrorType, ModelInfo
from providers.base import ProviderResponse, ProviderStream
from core.router import SwarmRouter
from core.storage import Storage


class ControllableProvider:
    """Provider where we can control responses per call."""

    name = "test"

    def __init__(self):
        self.models: list[ModelInfo] = []
        self.model_responses: dict[str, list] = {}
        self.responses: list = []
        self.call_count = 0
        self.last_payload = None

    async def list_models(self) -> list[ModelInfo]:
        return self.models

    async def chat(self, payload: dict[str, Any], stream: bool = False):
        self.call_count += 1
        self.last_payload = payload
        model_id = payload.get("model", "")
        
        if model_id in self.model_responses and self.model_responses[model_id]:
            resp = self.model_responses[model_id].pop(0)
            if isinstance(resp, Exception):
                raise resp
            return resp
        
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

    def classify_error(self, status: int, headers: dict[str, str], body: Any):
        from core.models import ProviderError
        if isinstance(body, dict) and body.get("_error_type"):
            return ProviderError(
                type=ErrorType(body["_error_type"]),
                message=body.get("error", {}).get("message", "test error"),
                provider_wide=body.get("_provider_wide", False),
            )
        return ProviderError(type=ErrorType.UNKNOWN, message="unknown")

    async def key_info(self) -> dict[str, Any]:
        return {}

    async def aclose(self):
        pass


@pytest_asyncio.fixture
async def storage():
    s = Storage(":memory:")
    await s.init()
    try:
        yield s
    finally:
        await s.close()


@pytest_asyncio.fixture
async def router(settings, storage):
    provider = ControllableProvider()
    r = SwarmRouter(providers=[provider], storage=storage, settings=settings)
    yield r
    await r.aclose()


@pytest.fixture
def settings() -> Settings:
    return Settings(
        OPENROUTER_API_KEY="sk-or-test-key-123",
        SWARM_PROVIDERS="openrouter",
        SWARM_HOST="127.0.0.1",
        SWARM_PORT=20180,
        SWARM_CLIENT_API_KEY="test-client",
        SWARM_DB_PATH=":memory:",
        SWARM_MAX_RETRIES=5,
        SWARM_FREE_ONLY=True,
    )


# ---------------------------------------------------------------------------
# Model-level failover tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_model_rate_limit_fails_over(router: SwarmRouter, settings: Settings):
    """Model-level rate limit (429) should fail over to next model."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]
    await router.refresh_models(force=True)
    await router.storage.record_success("test", "model-a", 100.0)
    await router.storage.record_success("test", "model-a", 100.0)

    provider.model_responses = {
        "model-a": [ProviderResponse(status_code=429, body={"_error_type": "RATE_LIMIT_MODEL", "error": {"message": "Rate limited"}})],
        "model-b": [ProviderResponse(status_code=200, body={"id": "1", "choices": [{"message": {"role": "assistant", "content": "Success"}, "finish_reason": "stop"}], "usage": {}})],
    }

    result = await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})
    assert result.model_id == "model-b"


@pytest.mark.asyncio
async def test_model_timeout_fails_over(router: SwarmRouter, settings: Settings):
    """Model timeout should fail over to next model."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]
    await router.refresh_models(force=True)
    await router.storage.record_success("test", "model-a", 100.0)

    from providers.base import ProviderTransportError
    provider.model_responses = {
        "model-a": [ProviderTransportError("timeout", timeout=True)],
        "model-b": [ProviderResponse(status_code=200, body={"id": "1", "choices": [{"message": {"role": "assistant", "content": "Success"}, "finish_reason": "stop"}], "usage": {}})],
    }

    result = await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})
    assert result.model_id == "model-b"


@pytest.mark.asyncio
async def test_model_not_found_fails_over(router: SwarmRouter, settings: Settings):
    """Model not found (404) should fail over to next model."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]
    await router.refresh_models(force=True)
    await router.storage.record_success("test", "model-a", 100.0)

    provider.model_responses = {
        "model-a": [ProviderResponse(status_code=404, body={"_error_type": "MODEL_NOT_FOUND", "error": {"message": "Model not found"}})],
        "model-b": [ProviderResponse(status_code=200, body={"id": "1", "choices": [{"message": {"role": "assistant", "content": "Success"}, "finish_reason": "stop"}], "usage": {}})],
    }

    result = await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})
    assert result.model_id == "model-b"


@pytest.mark.asyncio
async def test_upstream_error_fails_over(router: SwarmRouter, settings: Settings):
    """Upstream 5xx error should fail over to next model."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]
    await router.refresh_models(force=True)
    await router.storage.record_success("test", "model-a", 100.0)

    provider.model_responses = {
        "model-a": [ProviderResponse(status_code=502, body={"_error_type": "UPSTREAM", "error": {"message": "Bad gateway"}})],
        "model-b": [ProviderResponse(status_code=200, body={"id": "1", "choices": [{"message": {"role": "assistant", "content": "Success"}, "finish_reason": "stop"}], "usage": {}})],
    }

    result = await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})
    assert result.model_id == "model-b"


# ---------------------------------------------------------------------------
# Provider-level failover tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_account_rate_limit_skips_provider(router: SwarmRouter, settings: Settings, storage: Storage):
    """Account-level rate limit should cool down provider and skip all its models."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]
    await router.refresh_models(force=True)

    provider.model_responses = {
        "model-a": [ProviderResponse(status_code=429, body={"_error_type": "RATE_LIMIT_ACCOUNT", "error": {"message": "Daily limit exceeded"}, "_provider_wide": True})],
    }

    from core.router import AllModelsFailed
    with pytest.raises(AllModelsFailed) as exc_info:
        await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})

    # Should have tried model-a and failed with RATE_LIMIT_ACCOUNT
    failures = exc_info.value.failures
    assert len(failures) == 1
    assert failures[0]["error_type"] == "RATE_LIMIT_ACCOUNT"
    assert failures[0]["namespaced_id"] == "test/model-a"

    # Provider should be in cooldown
    status = await storage.get_provider_status("test")
    assert status.cooldown_until is not None
    assert status.disabled is False


@pytest.mark.asyncio
async def test_auth_error_disables_provider(router: SwarmRouter, settings: Settings, storage: Storage):
    """Auth error (401) should disable the provider."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]
    await router.refresh_models(force=True)

    provider.model_responses = {
        "model-a": [ProviderResponse(status_code=401, body={"_error_type": "AUTH", "error": {"message": "Invalid API key"}, "_provider_wide": True})],
    }

    from core.router import AllModelsFailed
    with pytest.raises(AllModelsFailed):
        await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})

    # Provider should be disabled
    status = await storage.get_provider_status("test")
    assert status.disabled is True


@pytest.mark.asyncio
async def test_credits_error_disables_provider(router: SwarmRouter, settings: Settings, storage: Storage):
    """Credits error (402) should disable the provider."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]
    await router.refresh_models(force=True)

    provider.model_responses = {
        "model-a": [ProviderResponse(status_code=402, body={"_error_type": "CREDITS", "error": {"message": "Insufficient credits"}, "_provider_wide": True})],
    }

    from core.router import AllModelsFailed
    with pytest.raises(AllModelsFailed):
        await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})

    # Provider should be disabled
    status = await storage.get_provider_status("test")
    assert status.disabled is True


# ---------------------------------------------------------------------------
# Request-level failover tests (context, tools)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_context_length_fails_over_to_larger_model(router: SwarmRouter, settings: Settings):
    """Context length error should retry on model with larger context."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=4096, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=32768, supports_tools=True, is_free=True, is_available=True),
    ]
    await router.refresh_models(force=True)
    await router.storage.record_success("test", "model-a", 100.0)

    provider.model_responses = {
        "model-a": [ProviderResponse(status_code=400, body={"_error_type": "CONTEXT_LENGTH", "error": {"message": "Context too long"}})],
        "model-b": [ProviderResponse(status_code=200, body={"id": "1", "choices": [{"message": {"role": "assistant", "content": "Success"}, "finish_reason": "stop"}], "usage": {}})],
    }

    result = await router.chat({"model": "auto", "messages": [{"role": "user", "content": "x" * 10000}], "max_tokens": 1000})
    assert result.model_id == "model-b"


@pytest.mark.asyncio
async def test_tools_unsupported_fails_over_to_tool_capable(router: SwarmRouter, settings: Settings):
    """Tools unsupported error should retry on tool-capable model."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=False, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]
    await router.refresh_models(force=True)
    await router.storage.record_success("test", "model-a", 100.0)

    provider.model_responses = {
        "model-a": [ProviderResponse(status_code=400, body={"_error_type": "TOOLS_UNSUPPORTED", "error": {"message": "Tools not supported"}})],
        "model-b": [ProviderResponse(status_code=200, body={"id": "1", "choices": [{"message": {"role": "assistant", "content": "Success"}, "finish_reason": "stop"}], "usage": {}})],
    }

    result = await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}], "tools": [{"type": "function", "function": {"name": "test"}}]})
    assert result.model_id == "model-b"


@pytest.mark.asyncio
async def test_bad_request_stops_failover(router: SwarmRouter, settings: Settings):
    """BAD_REQUEST should stop failover immediately."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]
    await router.refresh_models(force=True)
    await router.storage.record_success("test", "model-a", 100.0)

    provider.model_responses = {
        "model-a": [ProviderResponse(status_code=400, body={"_error_type": "BAD_REQUEST", "error": {"message": "Invalid request"}})],
    }

    from core.router import AllModelsFailed
    with pytest.raises(AllModelsFailed) as exc_info:
        await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})

    # Should only have tried model-a
    failures = exc_info.value.failures
    assert len(failures) == 1
    assert failures[0]["error_type"] == "BAD_REQUEST"
    assert failures[0]["namespaced_id"] == "test/model-a"


# ---------------------------------------------------------------------------
# Cooldown behavior tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_model_cooldown_respected(router: SwarmRouter, settings: Settings, storage: Storage):
    """Models in cooldown should be skipped."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]
    await router.refresh_models(force=True)

    # Put model-a in cooldown
    await storage.record_failure("test", "model-a", ErrorType.RATE_LIMIT_MODEL, cooldown_seconds=60)

    provider.model_responses = {
        "model-b": [ProviderResponse(status_code=200, body={"id": "1", "choices": [{"message": {"role": "assistant", "content": "Success"}, "finish_reason": "stop"}], "usage": {}})],
    }

    result = await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})
    assert result.model_id == "model-b"


@pytest.mark.asyncio
async def test_provider_cooldown_respected(router: SwarmRouter, settings: Settings, storage: Storage):
    """Provider in cooldown should be skipped."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]
    await router.refresh_models(force=True)

    # Put provider in cooldown
    await storage.set_provider_status("test", cooldown_seconds=60)

    from core.router import NoModelsAvailable
    with pytest.raises(NoModelsAvailable):
        await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})


# ---------------------------------------------------------------------------
# Max retries test
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_max_retries_limits_failover(router: SwarmRouter, settings: Settings):
    """Max retries should limit failover attempts."""
    settings.swarm_max_retries = 2

    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ModelInfo(provider="test", model_id="model-c", context_length=8192, supports_tools=True, is_free=True, is_available=True),
    ]
    await router.refresh_models(force=True)
    await router.storage.record_success("test", "model-a", 100.0)
    await router.storage.record_success("test", "model-b", 100.0)

    provider.model_responses = {
        "model-a": [ProviderResponse(status_code=500, body={"_error_type": "UPSTREAM", "error": {"message": "Error 1"}})],
        "model-b": [ProviderResponse(status_code=500, body={"_error_type": "UPSTREAM", "error": {"message": "Error 2"}})],
        "model-c": [ProviderResponse(status_code=500, body={"_error_type": "UPSTREAM", "error": {"message": "Error 3"}})],
    }

    from core.router import AllModelsFailed
    with pytest.raises(AllModelsFailed) as exc_info:
        await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})

    # Should have tried exactly 2 models (max_retries)
    assert len(exc_info.value.failures) == 2


# ---------------------------------------------------------------------------
# Streaming failover tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stream_failover_on_http_error(router: SwarmRouter, settings: Settings):
    """Stream failover should work for HTTP errors before first byte."""
    provider = router.providers["test"]
    provider.models = [
        ModelInfo(provider="test", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True, supports_streaming=True),
        ModelInfo(provider="test", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True, supports_streaming=True),
    ]
    await router.refresh_models(force=True)
    await router.storage.record_success("test", "model-a", 100.0)

    async def failing_stream():
        yield b'data: {"error": {"message": "Rate limited"}}\n\n'

    async def success_stream():
        yield b'data: {"choices":[{"delta":{"content":"OK"}}]}\n\n'
        yield b"data: [DONE]\n\n"

    from unittest.mock import AsyncMock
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