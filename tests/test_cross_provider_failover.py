"""
Tests for cross-provider failover using a fake second provider.
"""

import pytest
import pytest_asyncio
from typing import Any
from unittest.mock import AsyncMock

from core.config import Settings
from core.models import ErrorType, ModelInfo
from providers.base import Provider, ProviderResponse, ProviderStream, ProviderTransportError
from core.router import SwarmRouter
from core.storage import Storage


class FakeProvider(Provider):
    """Fake provider for cross-provider testing."""

    name = "fake"

    def __init__(self, provider_name: str, models: list[ModelInfo] | None = None, responses: dict[str, list] | None = None):
        super().__init__()
        self.name = provider_name
        self._models = models or []
        self._model_responses = responses or {}
        self._global_responses: list = []
        self.call_count = 0

    async def list_models(self) -> list[ModelInfo]:
        return self._models

    async def chat(self, payload: dict[str, Any], stream: bool = False):
        self.call_count += 1
        model_id = payload.get("model", "")
        
        if model_id in self._model_responses and self._model_responses[model_id]:
            resp = self._model_responses[model_id].pop(0)
            if isinstance(resp, Exception):
                raise resp
            return resp
        
        if not self._global_responses:
            return ProviderResponse(
                status_code=200,
                body={
                    "id": "test",
                    "choices": [{"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                },
            )
        resp = self._global_responses.pop(0)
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
async def two_provider_router(settings, storage):
    """Router with two fake providers."""
    provider1 = FakeProvider(
        "provider1",
        models=[
            ModelInfo(provider="provider1", model_id="model-a", context_length=8192, supports_tools=True, is_free=True, is_available=True),
            ModelInfo(provider="provider1", model_id="model-b", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ],
    )
    provider2 = FakeProvider(
        "provider2",
        models=[
            ModelInfo(provider="provider2", model_id="model-c", context_length=8192, supports_tools=True, is_free=True, is_available=True),
            ModelInfo(provider="provider2", model_id="model-d", context_length=8192, supports_tools=True, is_free=True, is_available=True),
        ],
    )
    r = SwarmRouter(providers=[provider1, provider2], storage=storage, settings=settings)
    yield r
    await r.aclose()


@pytest.fixture
def settings() -> Settings:
    return Settings(
        OPENROUTER_API_KEY="sk-or-test-key-123",
        SWARM_PROVIDERS="provider1,provider2",  # This will be overridden in test
        SWARM_HOST="127.0.0.1",
        SWARM_PORT=20180,
        SWARM_CLIENT_API_KEY="test-client",
        SWARM_DB_PATH=":memory:",
        SWARM_MAX_RETRIES=5,
        SWARM_FREE_ONLY=True,
    )


# ---------------------------------------------------------------------------
# Cross-provider failover tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rate_limit_account_fails_over_to_next_provider(two_provider_router: SwarmRouter, settings: Settings):
    """
    Test that account-level rate limit on first provider causes failover to second provider.
    
    This is the required test from the specification:
    "The first fake provider should return an account-wide rate-limit error. 
    The router must skip every remaining model from that provider and successfully use the second fake provider."
    """
    router = two_provider_router
    await router.refresh_models(force=True)

    # Get the providers
    provider1 = router.providers["provider1"]
    provider2 = router.providers["provider2"]

    # Provider1 returns account-wide rate limit for all its models
    provider1._global_responses = [
        ProviderResponse(
            status_code=429,
            body={"_error_type": "RATE_LIMIT_ACCOUNT", "error": {"message": "Account daily limit exceeded"}, "_provider_wide": True}
        ),
    ]

    # Provider2 succeeds
    provider2._model_responses = {
        "model-c": [ProviderResponse(status_code=200, body={"id": "1", "choices": [{"message": {"role": "assistant", "content": "Success from provider2"}, "finish_reason": "stop"}], "usage": {}})],
    }

    # Give provider1 models better stats so they're tried first
    await router.storage.record_success("provider1", "model-a", 100.0)
    await router.storage.record_success("provider1", "model-a", 100.0)
    await router.storage.record_success("provider1", "model-b", 100.0)

    result = await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})

    # Should have failed over to provider2
    assert result.provider == "provider2"
    assert result.model_id == "model-c"
    assert "Success from provider2" in result.response["choices"][0]["message"]["content"]

    # Provider1 should be in cooldown (not disabled, just cooled down)
    status1 = await router.storage.get_provider_status("provider1")
    assert status1.cooldown_until is not None
    assert status1.disabled is False

    # Provider2 should not be in cooldown
    status2 = await router.storage.get_provider_status("provider2")
    assert status2.cooldown_until is None


@pytest.mark.asyncio
async def test_provider_wide_outage_fails_over_to_next_provider(two_provider_router: SwarmRouter, settings: Settings):
    """Provider-wide outage (503 with provider-wide message) should fail over to next provider."""
    router = two_provider_router
    await router.refresh_models(force=True)

    provider1 = router.providers["provider1"]
    provider2 = router.providers["provider2"]

    # Provider1 returns provider-wide outage
    provider1._global_responses = [
        ProviderResponse(
            status_code=503,
            body={"_error_type": "UPSTREAM", "error": {"message": "All providers unavailable"}, "_provider_wide": True}
        ),
    ]

    provider2._model_responses = {
        "model-c": [ProviderResponse(status_code=200, body={"id": "1", "choices": [{"message": {"role": "assistant", "content": "Success from provider2"}, "finish_reason": "stop"}], "usage": {}})],
    }

    await router.storage.record_success("provider1", "model-a", 100.0)

    result = await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})
    assert result.provider == "provider2"
    assert result.model_id == "model-c"


@pytest.mark.asyncio
async def test_auth_error_on_first_provider_fails_over_to_second(two_provider_router: SwarmRouter, settings: Settings, storage: Storage):
    """Auth error on first provider should disable it and fail over to second provider."""
    router = two_provider_router
    await router.refresh_models(force=True)

    provider1 = router.providers["provider1"]
    provider2 = router.providers["provider2"]

    provider1._global_responses = [
        ProviderResponse(
            status_code=401,
            body={"_error_type": "AUTH", "error": {"message": "Invalid API key"}, "_provider_wide": True}
        ),
    ]

    provider2._model_responses = {
        "model-c": [ProviderResponse(status_code=200, body={"id": "1", "choices": [{"message": {"role": "assistant", "content": "Success from provider2"}, "finish_reason": "stop"}], "usage": {}})],
    }

    await router.storage.record_success("provider1", "model-a", 100.0)

    result = await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})
    assert result.provider == "provider2"

    # Provider1 should be disabled
    status1 = await storage.get_provider_status("provider1")
    assert status1.disabled is True


@pytest.mark.asyncio
async def test_model_level_errors_stay_on_same_provider(two_provider_router: SwarmRouter, settings: Settings):
    """Model-level errors should fail over to other models on the same provider first."""
    router = two_provider_router
    await router.refresh_models(force=True)

    provider1 = router.providers["provider1"]
    provider2 = router.providers["provider2"]

    # Provider1 model-a fails with model-level error, model-b succeeds
    provider1._model_responses = {
        "model-a": [ProviderResponse(status_code=429, body={"_error_type": "RATE_LIMIT_MODEL", "error": {"message": "Model rate limited"}})],
        "model-b": [ProviderResponse(status_code=200, body={"id": "1", "choices": [{"message": {"role": "assistant", "content": "Success from provider1 model-b"}, "finish_reason": "stop"}], "usage": {}})],
    }

    provider2._model_responses = {
        "model-c": [ProviderResponse(status_code=200, body={"id": "1", "choices": [{"message": {"role": "assistant", "content": "Success from provider2"}, "finish_reason": "stop"}], "usage": {}})],
    }

    await router.storage.record_success("provider1", "model-a", 100.0)
    await router.storage.record_success("provider1", "model-b", 100.0)

    result = await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})
    # Should fail over to model-b on same provider, not to provider2
    assert result.provider == "provider1"
    assert result.model_id == "model-b"
    assert "provider1 model-b" in result.response["choices"][0]["message"]["content"]


@pytest.mark.asyncio
async def test_mixed_failures_cross_provider(two_provider_router: SwarmRouter, settings: Settings, storage: Storage):
    """Test mixed failures: model-level on first provider, then provider-level, then success on second."""
    router = two_provider_router
    await router.refresh_models(force=True)

    provider1 = router.providers["provider1"]
    provider2 = router.providers["provider2"]

    # Provider1: model-a fails with model rate limit, model-b fails with account rate limit
    provider1._model_responses = {
        "model-a": [ProviderResponse(status_code=429, body={"_error_type": "RATE_LIMIT_MODEL", "error": {"message": "Model rate limited"}})],
        "model-b": [ProviderResponse(status_code=429, body={"_error_type": "RATE_LIMIT_ACCOUNT", "error": {"message": "Account limit"}, "_provider_wide": True})],
    }

    provider2._model_responses = {
        "model-c": [ProviderResponse(status_code=200, body={"id": "1", "choices": [{"message": {"role": "assistant", "content": "Success from provider2"}, "finish_reason": "stop"}], "usage": {}})],
    }

    await router.storage.record_success("provider1", "model-a", 100.0)
    await router.storage.record_success("provider1", "model-b", 100.0)

    result = await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})
    assert result.provider == "provider2"
    assert result.model_id == "model-c"

    # Provider1 should be in cooldown (not disabled)
    status1 = await storage.get_provider_status("provider1")
    assert status1.cooldown_until is not None
    assert status1.disabled is False


@pytest.mark.asyncio
async def test_provider_cooldown_cleared_after_expiry(two_provider_router: SwarmRouter, settings: Settings, storage: Storage):
    """Provider cooldown should be cleared after expiry, allowing reuse."""
    router = two_provider_router
    await router.refresh_models(force=True)

    provider1 = router.providers["provider1"]
    provider2 = router.providers["provider2"]

    # Put provider1 in cooldown manually
    await storage.set_provider_status("provider1", cooldown_seconds=1)
    
    # Wait for cooldown to expire
    import asyncio
    await asyncio.sleep(1.1)

    # Provider1 should now be available again
    provider1._model_responses = {
        "model-a": [ProviderResponse(status_code=200, body={"id": "1", "choices": [{"message": {"role": "assistant", "content": "Success from provider1 after cooldown"}, "finish_reason": "stop"}], "usage": {}})],
    }

    result = await router.chat({"model": "auto", "messages": [{"role": "user", "content": "Hi"}]})
    assert result.provider == "provider1"
    assert result.model_id == "model-a"