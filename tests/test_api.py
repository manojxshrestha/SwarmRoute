"""
Tests for the FastAPI endpoints.
"""

from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from unittest.mock import AsyncMock

from core.config import Settings, get_settings, reset_settings_cache
from core.models import ModelInfo
from providers.base import Provider, ProviderResponse, ProviderStream
from core.router import SwarmRouter
from core.storage import Storage


class MockProvider(Provider):
    """Mock provider for API tests."""

    name = "openrouter"

    def __init__(self):
        super().__init__()
        self._models = [
            ModelInfo(
                provider="openrouter",
                model_id="test/model",
                display_name="Test Model",
                context_length=8192,
                supports_tools=True,
                supports_streaming=True,
                is_free=True,
                is_available=True,
            )
        ]
        self.chat_response = None
        self.stream_response = None

    async def list_models(self) -> list[ModelInfo]:
        return self._models

    async def chat(self, payload: dict[str, Any], stream: bool = False):
        if stream and self.stream_response:
            return self.stream_response
        if not stream and self.chat_response:
            return self.chat_response
        if stream:
            async def default_stream():
                yield b'data: {"choices":[{"delta":{"content":"Test"}}]}\n\n'
                yield b"data: [DONE]\n\n"
            return ProviderStream(status_code=200, headers={}, chunks=default_stream(), close=AsyncMock())
        return ProviderResponse(
            status_code=200,
            body={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 1234567890,
                "model": payload.get("model", "test/model"),
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "Test response"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    def classify_error(self, status: int, headers: dict[str, str], body: Any):
        from core.models import ProviderError, ErrorType
        return ProviderError(type=ErrorType.UNKNOWN, message=f"Error {status}")

    async def key_info(self) -> dict[str, Any]:
        return {"data": {"label": "Test Key", "limit": 100, "usage": 10, "limit_remaining": 90, "is_free_tier": True}}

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
async def mock_provider():
    return MockProvider()


@pytest_asyncio.fixture
async def app(settings, mock_provider, storage):
    """FastAPI app for API testing."""
    from core.swarmroute import app as fastapi_app

    test_router = SwarmRouter(
        providers=[mock_provider],
        storage=storage,
        settings=settings,
    )
    await test_router.storage.init()

    # Override app state
    fastapi_app.state.router = test_router
    fastapi_app.state.settings = settings

    yield fastapi_app

    await test_router.aclose()
    await test_router.storage.close()


@pytest_asyncio.fixture
async def client(app):
    """HTTP client for API testing."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture
def settings() -> Settings:
    return Settings(
        OPENROUTER_API_KEY="sk-or-test-key-123",
        SWARM_PROVIDERS="openrouter",
        SWARM_HOST="127.0.0.1",
        SWARM_PORT=20180,
        SWARM_CLIENT_API_KEY="test-client-key",
        SWARM_DB_PATH=":memory:",
        SWARM_MAX_RETRIES=5,
        SWARM_FREE_ONLY=True,
    )


# ---------------------------------------------------------------------------
# Health endpoint tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_health_endpoint(client: AsyncClient):
    """GET /health should return status ok and provider info."""
    response = await client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert "providers" in data
    assert "openrouter" in data["providers"]
    assert data["providers"]["openrouter"]["available"] is True


@pytest.mark.asyncio
async def test_health_no_auth_required(client: AsyncClient):
    """GET /health should not require authentication."""
    response = await client.get("/health")
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# Models endpoint tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_models_endpoint(client: AsyncClient):
    """GET /v1/models should return OpenAI-compatible model list."""
    response = await client.get("/v1/models", headers={"Authorization": "Bearer test-client-key"})
    assert response.status_code == 200
    data = response.json()
    assert data["object"] == "list"
    assert "data" in data
    models = data["data"]
    model_ids = [m["id"] for m in models]
    assert "auto" in model_ids
    assert "swarm" in model_ids
    assert "openrouter/test/model" in model_ids


@pytest.mark.asyncio
async def test_models_requires_auth_when_configured(client: AsyncClient):
    """GET /v1/models should require auth when client key is configured."""
    response = await client.get("/v1/models")  # No auth header
    assert response.status_code == 401


# ---------------------------------------------------------------------------
# Chat completions endpoint tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chat_completions_non_streaming(client: AsyncClient):
    """POST /v1/chat/completions should work for non-streaming."""
    response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-client-key"},
        json={
            "model": "auto",
            "messages": [{"role": "user", "content": "Hello"}],
            "stream": False,
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert "choices" in data
    assert data["choices"][0]["message"]["role"] == "assistant"
    assert "X-SwarmRoute-Model" in response.headers


@pytest.mark.asyncio
async def test_chat_completions_streaming(client: AsyncClient):
    """POST /v1/chat/completions should work for streaming."""
    response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-client-key"},
        json={
            "model": "auto",
            "messages": [{"role": "user", "content": "Hello"}],
            "stream": True,
        },
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/event-stream; charset=utf-8"
    assert "X-SwarmRoute-Model" in response.headers


@pytest.mark.asyncio
async def test_chat_completions_invalid_json(client: AsyncClient):
    """Invalid JSON should return 400."""
    response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-client-key", "Content-Type": "application/json"},
        content=b"not valid json",
    )
    assert response.status_code == 400


@pytest.mark.asyncio
async def test_chat_completions_empty_messages(client: AsyncClient):
    """Empty messages should return 400."""
    response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-client-key"},
        json={"model": "auto", "messages": []},
    )
    assert response.status_code == 400


@pytest.mark.asyncio
async def test_chat_completions_missing_role(client: AsyncClient):
    """Messages without role should return 400."""
    response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-client-key"},
        json={"model": "auto", "messages": [{"content": "Hello"}]},
    )
    assert response.status_code == 400


@pytest.mark.asyncio
async def test_chat_completions_tool_calling(client: AsyncClient):
    """Tool calling should be passed through."""
    response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-client-key"},
        json={
            "model": "auto",
            "messages": [{"role": "user", "content": "What's the weather?"}],
            "tools": [{"type": "function", "function": {"name": "get_weather", "parameters": {}}}],
            "stream": False,
        },
    )
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_chat_completions_multiple_tool_calls(client: AsyncClient):
    """Multiple tool calls should be handled."""
    response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-client-key"},
        json={
            "model": "auto",
            "messages": [{"role": "user", "content": "Do stuff"}],
            "tools": [
                {"type": "function", "function": {"name": "tool1", "parameters": {}}},
                {"type": "function", "function": {"name": "tool2", "parameters": {}}},
            ],
            "stream": False,
        },
    )
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# Key info endpoint tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_key_info_endpoint(client: AsyncClient):
    """GET /v1/key should return provider key info."""
    response = await client.get("/v1/key", headers={"Authorization": "Bearer test-client-key"})
    assert response.status_code == 200
    data = response.json()
    assert "openrouter" in data
    assert "label" in data["openrouter"]
    assert "limit" in data["openrouter"]


@pytest.mark.asyncio
async def test_key_info_requires_auth(client: AsyncClient):
    """GET /v1/key should require auth."""
    response = await client.get("/v1/key")
    assert response.status_code == 401


# ---------------------------------------------------------------------------
# Error response format tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_error_response_format(client: AsyncClient):
    """Error responses should follow OpenAI format."""
    response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-client-key"},
        json={"model": "auto", "messages": []},
    )
    assert response.status_code == 400
    data = response.json()
    assert "error" in data
    assert "message" in data["error"]
    assert "type" in data["error"]


# ---------------------------------------------------------------------------
# Authentication tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_valid_client_key_works(client: AsyncClient):
    """Valid client key should allow access."""
    response = await client.get("/v1/models", headers={"Authorization": "Bearer test-client-key"})
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_invalid_client_key_rejected(client: AsyncClient):
    """Invalid client key should be rejected."""
    response = await client.get("/v1/models", headers={"Authorization": "Bearer wrong-key"})
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_missing_auth_header_rejected(client: AsyncClient):
    """Missing auth header should be rejected when client auth is enabled."""
    response = await client.get("/v1/models")
    assert response.status_code == 401


# ---------------------------------------------------------------------------
# Model selection tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_explicit_model_selection(client: AsyncClient):
    """Explicit model selection should work."""
    response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-client-key"},
        json={
            "model": "openrouter/test/model",
            "messages": [{"role": "user", "content": "Hello"}],
            "stream": False,
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["model"] == "openrouter/test/model"


@pytest.mark.asyncio
async def test_raw_openrouter_model_id(client: AsyncClient):
    """Raw OpenRouter model ID (without provider prefix) should be resolved."""
    response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-client-key"},
        json={
            "model": "test/model",
            "messages": [{"role": "user", "content": "Hello"}],
            "stream": False,
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["model"] == "openrouter/test/model"


# ---------------------------------------------------------------------------
# Headers tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_response_headers(client: AsyncClient):
    """Response should include X-SwarmRoute-Model and latency headers."""
    response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-client-key"},
        json={"model": "auto", "messages": [{"role": "user", "content": "Hi"}], "stream": False},
    )
    assert response.status_code == 200
    assert "X-SwarmRoute-Model" in response.headers
    assert "X-SwarmRoute-Latency-Ms" in response.headers


@pytest.mark.asyncio
async def test_streaming_headers(client: AsyncClient):
    """Streaming response should have correct headers."""
    response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer test-client-key"},
        json={"model": "auto", "messages": [{"role": "user", "content": "Hi"}], "stream": True},
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/event-stream; charset=utf-8"
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["connection"] == "keep-alive"
    assert response.headers["x-accel-buffering"] == "no"
    assert "X-SwarmRoute-Model" in response.headers