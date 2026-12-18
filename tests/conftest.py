"""
Shared pytest fixtures for SwarmRoute tests.
"""

import os
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from core.config import Settings, get_settings, reset_settings_cache
from core.models import ErrorType, ModelInfo, ProviderError
from providers.base import Provider, ProviderResponse, ProviderStream, ProviderTransportError
from core.router import SwarmRouter
from core.storage import Storage


# ---------------------------------------------------------------------------
# Environment / Settings fixtures
# ---------------------------------------------------------------------------


_PROVIDER_ENV_PREFIXES = (
    "OPENROUTER_API_KEY",
    "REQUESTY_API_KEY",
    "VAAYA_API_KEY",
    "GROQ_API_KEY",
    "GEMINI_API_KEY",
    "CLOUDFLARE_",
    "ZABIO_API_KEY",
)


def _clean_test_env() -> None:
    for key in list(os.environ.keys()):
        if key.startswith("SWARM_") or key.startswith(_PROVIDER_ENV_PREFIXES):
            del os.environ[key]


@pytest.fixture(autouse=True)
def _reset_settings():
    """Ensure settings cache is cleared before and after each test."""
    reset_settings_cache()
    # Clear any test environment variables that might leak from .env/tests.
    _clean_test_env()
    yield
    reset_settings_cache()
    _clean_test_env()


@pytest.fixture
def settings_env():
    """Minimal valid environment for Settings."""
    os.environ["OPENROUTER_API_KEY"] = "sk-or-test-key-123"
    os.environ["SWARM_CLIENT_API_KEY"] = "test-client-key"
    os.environ["SWARM_HOST"] = "127.0.0.1"
    os.environ["SWARM_PORT"] = "20180"
    os.environ["SWARM_MODE"] = "auto"
    os.environ["SWARM_FREE_ONLY"] = "true"
    os.environ["SWARM_MAX_RETRIES"] = "5"
    os.environ["SWARM_SWARM_SIZE"] = "3"
    os.environ["SWARM_MODEL_COOLDOWN_SECONDS"] = "60"
    os.environ["SWARM_PROVIDER_COOLDOWN_SECONDS"] = "300"
    os.environ["SWARM_MAX_COOLDOWN_SECONDS"] = "3600"
    os.environ["SWARM_MODEL_REFRESH_SECONDS"] = "3600"
    os.environ["SWARM_REQUEST_TIMEOUT_SECONDS"] = "120"
    os.environ["SWARM_CONNECT_TIMEOUT_SECONDS"] = "10"
    os.environ["SWARM_STREAM_IDLE_TIMEOUT_SECONDS"] = "90"
    os.environ["SWARM_DB_PATH"] = ":memory:"
    os.environ["SWARM_LOG_LEVEL"] = "DEBUG"
    yield
    reset_settings_cache()


@pytest.fixture
def settings(settings_env) -> Settings:
    """Valid Settings instance."""
    return get_settings()


# ---------------------------------------------------------------------------
# Storage fixtures
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def storage() -> AsyncIterator[Storage]:
    """In-memory SQLite storage for tests."""
    s = Storage(":memory:")
    await s.init()
    try:
        yield s
    finally:
        await s.close()


# ---------------------------------------------------------------------------
# Fake provider for testing
# ---------------------------------------------------------------------------


class FakeProvider(Provider):
    """Controllable fake provider for router tests."""

    name = "fake"

    def __init__(
        self,
        models: list[ModelInfo] | None = None,
        chat_response: ProviderResponse | ProviderStream | None = None,
        chat_exception: Exception | None = None,
        key_info_data: dict[str, Any] | None = None,
        classify_error_result: ProviderError | None = None,
    ):
        super().__init__()
        self._models = models or []
        self._chat_response = chat_response
        self._chat_exception = chat_exception
        self._key_info_data = key_info_data or {}
        self._classify_error_result = classify_error_result
        self.chat_calls: list[dict[str, Any]] = []
        self.list_models_calls = 0

    async def list_models(self) -> list[ModelInfo]:
        self.list_models_calls += 1
        return self._models

    async def chat(self, payload: dict[str, Any], stream: bool = False) -> ProviderResponse | ProviderStream:
        self.chat_calls.append({"payload": payload, "stream": stream})
        if self._chat_exception:
            raise self._chat_exception
        if self._chat_response:
            return self._chat_response
        # Default success response
        if stream:
            return ProviderStream(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                chunks=self._fake_sse_stream(),
            )
        return ProviderResponse(
            status_code=200,
            headers={"content-type": "application/json"},
            body={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 1234567890,
                "model": payload.get("model", "fake/model"),
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": "Hello!"}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    async def _fake_sse_stream(self) -> AsyncIterator[bytes]:
        yield b'data: {"id":"test","choices":[{"delta":{"content":"Hello"},"index":0}]}\n\n'
        yield b'data: {"id":"test","choices":[{"delta":{"content":" world"},"index":0}]}\n\n'
        yield b"data: [DONE]\n\n"

    def classify_error(self, status: int, headers: dict[str, str], body: Any) -> ProviderError:
        if self._classify_error_result:
            return self._classify_error_result
        return ProviderError(type=ErrorType.UNKNOWN, message=f"Error {status}")

    async def key_info(self) -> dict[str, Any]:
        return self._key_info_data

    async def aclose(self) -> None:
        pass


# ---------------------------------------------------------------------------
# Router fixtures
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def router(settings, storage) -> AsyncIterator[SwarmRouter]:
    """Router with a single fake provider."""
    fake = FakeProvider()
    r = SwarmRouter(providers=[fake], storage=storage, settings=settings)
    yield r
    await r.aclose()


@pytest_asyncio.fixture
async def router_with_models(settings, storage) -> AsyncIterator[SwarmRouter]:
    """Router with fake provider returning known models."""
    models = [
        ModelInfo(
            provider="fake",
            model_id="model-a",
            display_name="Model A",
            context_length=8192,
            supports_tools=True,
            supports_streaming=True,
            is_free=True,
            is_available=True,
        ),
        ModelInfo(
            provider="fake",
            model_id="model-b",
            display_name="Model B",
            context_length=32768,
            supports_tools=True,
            supports_streaming=True,
            is_free=False,
            is_available=True,
        ),
        ModelInfo(
            provider="fake",
            model_id="model-c",
            display_name="Model C",
            context_length=4096,
            supports_tools=False,
            supports_streaming=True,
            is_free=True,
            is_available=True,
        ),
    ]
    fake = FakeProvider(models=models)
    r = SwarmRouter(providers=[fake], storage=storage, settings=settings)
    yield r
    await r.aclose()


# ---------------------------------------------------------------------------
# API test fixtures
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def app(settings):
    """FastAPI app for API testing."""
    from core.swarmroute import app as fastapi_app, build_router

    # Create a test router with fake provider
    from providers.base import Provider, ProviderResponse, ProviderStream

    class TestProvider(Provider):
        name = "openrouter"

        def __init__(self):
            super().__init__()

        async def list_models(self) -> list[ModelInfo]:
            return [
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

        async def chat(self, payload: dict[str, Any], stream: bool = False) -> ProviderResponse | ProviderStream:
            if stream:
                return ProviderStream(
                    status_code=200,
                    headers={"content-type": "text/event-stream"},
                    chunks=self._test_stream(),
                )
            return ProviderResponse(
                status_code=200,
                headers={"content-type": "application/json"},
                body={
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "created": 1234567890,
                    "model": payload.get("model", "test/model"),
                    "choices": [
                        {"index": 0, "message": {"role": "assistant", "content": "Test response"}, "finish_reason": "stop"}
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                },
            )

        async def _test_stream(self):
            yield b'data: {"id":"test","choices":[{"delta":{"content":"Test"},"index":0}]}\n\n'
            yield b'data: {"id":"test","choices":[{"delta":{"content":" response"},"index":0}]}\n\n'
            yield b"data: [DONE]\n\n"

        def classify_error(self, status: int, headers: dict[str, str], body: Any) -> ProviderError:
            return ProviderError(type=ErrorType.UNKNOWN, message=f"Error {status}")

        async def key_info(self) -> dict[str, Any]:
            return {"data": {"label": "Test", "limit": 100, "usage": 10}}

    test_provider = TestProvider()
    test_router = SwarmRouter(
        providers=[test_provider],
        storage=Storage(":memory:"),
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
async def client(app) -> AsyncIterator[AsyncClient]:
    """HTTP client for API testing."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac