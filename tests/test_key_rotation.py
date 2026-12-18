"""
Regression tests for multi-key rotation.

A key-level error (rate limit, auth, credits) must cool the failed key and
retry the SAME model on the next key. It must not silently switch models, fail
explicit-model requests, skip the retry in streaming/swarm paths, or loop
forever when no usable key remains.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from core.config import Settings
from core.models import ErrorType, ModelInfo, ProviderError
from providers.base import Provider, ProviderResponse, ProviderStream
from providers.openrouter import OpenRouterProvider
from core.router import AllModelsFailed, SwarmRouter
from core.storage import Storage


# ---------------------------------------------------------------------------
# Fixtures and fake provider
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
        SWARM_MAX_RETRIES=5,
        SWARM_FREE_ONLY=True,
        SWARM_MODEL_COOLDOWN_SECONDS=60,
        SWARM_PROVIDER_COOLDOWN_SECONDS=300,
    )


@pytest_asyncio.fixture
async def storage() -> AsyncIterator[Storage]:
    s = Storage(":memory:")
    await s.init()
    try:
        yield s
    finally:
        await s.close()


@pytest_asyncio.fixture
async def router_factory(settings: Settings, storage: Storage) -> AsyncIterator[Any]:
    routers: list[SwarmRouter] = []

    def _factory(provider: Provider, settings_override: Settings | None = None) -> SwarmRouter:
        router = SwarmRouter(
            providers=[provider],
            storage=storage,
            settings=settings_override or settings,
        )
        routers.append(router)
        return router

    yield _factory

    for router in routers:
        await router.aclose()


def make_model(model_id: str, context_length: int = 8192) -> ModelInfo:
    return ModelInfo(
        provider="keyed",
        model_id=model_id,
        display_name=model_id,
        context_length=context_length,
        supports_tools=True,
        supports_streaming=True,
        is_free=True,
        is_available=True,
    )


class KeyedProvider(Provider):
    """Fake multi-key provider with per-key failures."""

    name = "keyed"

    def __init__(
        self,
        models: list[ModelInfo],
        api_keys: list[str] | None = None,
        fail_keys: set[int] | None = None,
        fail_status: int = 429,
        always_rotate: bool = False,
        key_wait_seconds: float | None = None,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__()
        self._models = models
        self.api_keys = api_keys or ["key-1", "key-2"]
        self.fail_keys = fail_keys or set()
        self.fail_status = fail_status
        self.always_rotate = always_rotate
        self.key_wait_seconds = key_wait_seconds
        self.retry_after_seconds = retry_after_seconds
        self._current_key_index = 0
        self._key_cooldowns: dict[int, float] = {}
        self.calls: list[tuple[int, str, bool]] = []
        self.cooldowns: list[tuple[int, float]] = []

    @property
    def current_key_index(self) -> int:
        return self._current_key_index

    @property
    def key_rotation_limit(self) -> int:
        return len(self.api_keys)

    def key_rotation_wait_seconds(self) -> float | None:
        return self.key_wait_seconds

    def set_key_cooldown(self, key_index: int, seconds: float) -> None:
        self._key_cooldowns[key_index] = time.time() + seconds
        self.cooldowns.append((key_index, seconds))

    def rotate_key(self, failed_key_index: int | None = None) -> bool:
        if self.always_rotate:
            return True
        if len(self.api_keys) <= 1:
            return False

        now = time.time()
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
                return True
        return False

    async def list_models(self) -> list[ModelInfo]:
        return self._models

    async def chat(self, payload: dict[str, Any], stream: bool = False) -> ProviderResponse | ProviderStream:
        key_index = self._current_key_index
        model_id = payload["model"]
        self.calls.append((key_index, model_id, stream))

        if key_index in self.fail_keys:
            error = {"error": {"message": f"key {key_index} failed with {self.fail_status}"}}
            if stream:
                return ProviderStream(
                    status_code=self.fail_status,
                    headers={},
                    chunks=None,
                    body=error,
                )
            return ProviderResponse(status_code=self.fail_status, headers={}, body=error)

        if stream:
            return ProviderStream(
                status_code=200,
                headers={"content-type": "text/event-stream"},
                chunks=self._stream_chunks(),
            )
        return ProviderResponse(
            status_code=200,
            headers={"content-type": "application/json"},
            body={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": f"ok-key-{key_index}"},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    async def _stream_chunks(self) -> AsyncIterator[bytes]:
        yield b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
        yield b"data: [DONE]\n\n"

    def classify_error(self, status: int, headers: dict[str, str], body: Any) -> ProviderError:
        if status == 401:
            return ProviderError(
                type=ErrorType.AUTH,
                message="authentication failed",
                provider_wide=True,
                retry_after_seconds=self.retry_after_seconds,
            )
        if status == 402:
            return ProviderError(
                type=ErrorType.CREDITS,
                message="credits exhausted",
                provider_wide=True,
                retry_after_seconds=self.retry_after_seconds,
            )
        if status == 429:
            return ProviderError(
                type=ErrorType.RATE_LIMIT_ACCOUNT,
                message="account rate limited",
                provider_wide=True,
                retry_after_seconds=self.retry_after_seconds,
            )
        return ProviderError(type=ErrorType.UNKNOWN, message=f"unexpected status {status}")

    async def key_info(self) -> dict[str, Any]:
        return {}


# ---------------------------------------------------------------------------
# Retry the same model after key rotation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("error_status", [429, 401, 402])
async def test_account_error_retries_same_model_on_next_key(
    router_factory: Any,
    storage: Storage,
    error_status: int,
) -> None:
    provider = KeyedProvider(
        models=[make_model("model-a", 32768), make_model("model-b")],
        fail_keys={0},
        fail_status=error_status,
    )
    router = router_factory(provider)
    await router.refresh_models(force=True)

    result = await router.chat({"model": "auto", "messages": [{"role": "user", "content": "hi"}]})

    assert result.model_id == "model-a"
    assert provider.calls == [(0, "model-a", False), (1, "model-a", False)]
    assert provider.cooldowns and provider.cooldowns[0][0] == 0

    stats = await storage.get_stats("keyed", "model-a")
    assert stats.success_count == 1
    assert stats.failure_count == 0


@pytest.mark.asyncio
async def test_explicit_model_retries_after_key_rotation(
    router_factory: Any,
    storage: Storage,
) -> None:
    provider = KeyedProvider(models=[make_model("model-a")], fail_keys={0})
    router = router_factory(provider)
    await router.refresh_models(force=True)

    result = await router.chat(
        {"model": "keyed/model-a", "messages": [{"role": "user", "content": "hi"}]}
    )

    assert result.model_id == "model-a"
    assert provider.calls == [(0, "model-a", False), (1, "model-a", False)]
    stats = await storage.get_stats("keyed", "model-a")
    assert stats.success_count == 1
    assert stats.failure_count == 0


@pytest.mark.asyncio
async def test_stream_retries_same_model_after_key_rotation(
    router_factory: Any,
    storage: Storage,
) -> None:
    provider = KeyedProvider(models=[make_model("model-a")], fail_keys={0})
    router = router_factory(provider)
    await router.refresh_models(force=True)

    selected, iterator = await router.stream_chat(
        {"model": "keyed/model-a", "stream": True, "messages": [{"role": "user", "content": "hi"}]}
    )
    chunks = b"".join([chunk async for chunk in iterator])

    assert selected == "keyed/model-a"
    assert provider.calls == [(0, "model-a", True), (1, "model-a", True)]
    assert b'"content":"ok"' in chunks
    stats = await storage.get_stats("keyed", "model-a")
    assert stats.success_count == 1
    assert stats.failure_count == 0


@pytest.mark.asyncio
async def test_swarm_mode_retries_same_model_after_key_rotation(
    router_factory: Any,
    storage: Storage,
    settings: Settings,
) -> None:
    provider = KeyedProvider(models=[make_model("model-a")], fail_keys={0})
    swarm_settings = settings.model_copy(update={"swarm_mode": "swarm", "swarm_swarm_size": 1})
    router = router_factory(provider, settings_override=swarm_settings)
    await router.refresh_models(force=True)

    result = await router.chat({"model": "auto", "messages": [{"role": "user", "content": "hi"}]})

    assert result.model_id == "model-a"
    assert provider.calls == [(0, "model-a", False), (1, "model-a", False)]


# ---------------------------------------------------------------------------
# Exhaustion and bounded retries
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_all_keys_exhausted_cools_provider_and_stops(
    router_factory: Any,
    storage: Storage,
) -> None:
    provider = KeyedProvider(models=[make_model("model-a")], fail_keys={0, 1})
    router = router_factory(provider)
    await router.refresh_models(force=True)

    with pytest.raises(AllModelsFailed) as exc_info:
        await router.chat({"model": "auto", "messages": [{"role": "user", "content": "hi"}]})

    assert [call[0] for call in provider.calls] == [0, 1]
    assert [cooled[0] for cooled in provider.cooldowns] == [0, 1]
    assert exc_info.value.failures[0]["error_type"] == "RATE_LIMIT_ACCOUNT"

    status = await storage.get_provider_status("keyed")
    assert status.is_cooling_down()
    assert status.disabled is False
    stats = await storage.get_stats("keyed", "model-a")
    assert stats.failure_count == 1


@pytest.mark.asyncio
async def test_provider_cooldown_aligns_with_key_cooldown_when_provided(
    router_factory: Any,
    storage: Storage,
) -> None:
    provider = KeyedProvider(
        models=[make_model("model-a")],
        fail_keys={0, 1},
        key_wait_seconds=45.0,
    )
    router = router_factory(provider)
    await router.refresh_models(force=True)

    with pytest.raises(AllModelsFailed):
        await router.chat({"model": "auto", "messages": [{"role": "user", "content": "hi"}]})

    status = await storage.get_provider_status("keyed")
    assert status.cooldown_until is not None
    remaining = status.cooldown_until - time.time()
    assert 40 <= remaining <= 46


@pytest.mark.asyncio
async def test_rate_limited_provider_returns_429_not_503(router_factory: Any) -> None:
    """Once cooling down from rate limits, requests get 429 + Retry-After, not a 503 burst."""
    from core.swarmroute import app as fastapi_app

    provider = KeyedProvider(models=[make_model("model-a")], fail_keys={0, 1})
    router = router_factory(provider)
    await router.refresh_models(force=True)

    fastapi_app.state.router = router
    fastapi_app.state.settings = router.settings

    body = {"model": "auto", "messages": [{"role": "user", "content": "hi"}]}
    headers = {"Authorization": "Bearer test-client"}
    async with AsyncClient(transport=ASGITransport(app=fastapi_app), base_url="http://test") as client:
        first = await client.post("/v1/chat/completions", json=body, headers=headers)
        second = await client.post("/v1/chat/completions", json=body, headers=headers)

    assert first.status_code == 429
    assert second.status_code == 429
    assert int(second.headers["Retry-After"]) >= 1
    assert second.json()["error"]["type"] == "rate_limit_error"


@pytest.mark.asyncio
async def test_single_key_provider_does_not_loop(router_factory: Any, storage: Storage) -> None:
    provider = KeyedProvider(
        models=[make_model("model-a")],
        api_keys=["only-key"],
        fail_keys={0},
    )
    router = router_factory(provider)
    await router.refresh_models(force=True)

    with pytest.raises(AllModelsFailed):
        await router.chat({"model": "auto", "messages": [{"role": "user", "content": "hi"}]})

    assert len(provider.calls) == 1
    status = await storage.get_provider_status("keyed")
    assert status.is_cooling_down()


@pytest.mark.asyncio
async def test_rotation_budget_bounds_always_rotating_provider(
    router_factory: Any,
    storage: Storage,
) -> None:
    provider = KeyedProvider(
        models=[make_model("model-a")],
        api_keys=["key-1", "key-2"],
        fail_keys={0},
        always_rotate=True,
    )
    router = router_factory(provider)
    await router.refresh_models(force=True)

    with pytest.raises(AllModelsFailed):
        await router.chat({"model": "auto", "messages": [{"role": "user", "content": "hi"}]})

    # 1 initial attempt + at most `key_rotation_limit` (2) retries.
    assert len(provider.calls) == 3


@pytest.mark.asyncio
async def test_stream_all_keys_exhausted_stops(
    router_factory: Any,
    storage: Storage,
) -> None:
    provider = KeyedProvider(models=[make_model("model-a")], fail_keys={0, 1})
    router = router_factory(provider)
    await router.refresh_models(force=True)

    with pytest.raises(AllModelsFailed):
        await router.stream_chat(
            {"model": "keyed/model-a", "stream": True, "messages": [{"role": "user", "content": "hi"}]}
        )

    assert [call[0] for call in provider.calls] == [0, 1]


# ---------------------------------------------------------------------------
# OpenRouter key-pool behavior
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_openrouter_rotate_key_avoids_failed_key_for_one_cycle() -> None:
    """
    With the new no-persistent-cooldown behavior:
    - rotate_key(failed_key) skips the failed key for THIS rotation only
    - No persistent cooldown is set, so the key becomes eligible again on next cycle
    - If all keys are "failed" in one cycle, rotation still succeeds (no cooldown blocking)
    """
    provider = OpenRouterProvider(api_keys=["k1", "k2", "k3"])
    try:
        # set_key_cooldown is now a no-op
        provider.set_key_cooldown(0, 60)
        assert provider.rotate_key(0) is True
        assert provider.current_key_index == 1

        # Late error from another request still using key 0 reuses already-selected key
        assert provider.rotate_key(0) is True
        assert provider.current_key_index == 1

        # Simulate key 1 failing
        provider.set_key_cooldown(1, 60)
        assert provider.rotate_key(1) is True
        assert provider.current_key_index == 2

        # Simulate key 2 failing - with no persistent cooldowns, rotation still succeeds
        # because keys 0 and 1 are no longer in cooldown (no cooldown was actually set)
        provider.set_key_cooldown(2, 60)
        assert provider.rotate_key(2) is True
        # Rotates back to key 0 (or 1) since no persistent cooldowns exist
        assert provider.current_key_index in {0, 1}
    finally:
        await provider.aclose()


@pytest.mark.asyncio
async def test_openrouter_single_key_never_rotates() -> None:
    provider = OpenRouterProvider(api_keys=["only-key"])
    try:
        assert provider.key_rotation_limit == 1
        provider.set_key_cooldown(0, 60)
        # With single key, rotate_key returns False (no other keys to rotate to)
        assert provider.rotate_key(0) is False
        assert provider.current_key_index == 0
    finally:
        await provider.aclose()
