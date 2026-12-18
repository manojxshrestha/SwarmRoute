"""
Tests for the additional free-tier providers, config validation and
quality-aware `auto` ranking.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from core.config import ConfigError, Settings
from core.models import ErrorType, ModelInfo, namespaced_model_id, split_namespaced_model_id
from providers.base import Provider, ProviderResponse
from providers.cloudflare import (
    CloudflareProvider,
    _is_decision_or_safety,
    _properties_map,
    _truthy,
)
from providers.gemini import VERIFIED_FREE_MODEL_IDS as GEMINI_VERIFIED_IDS
from providers.gemini import GeminiProvider
from providers.groq import GroqProvider
from providers.openai_compatible import OpenAICompatibleProvider
from providers.requesty import RequestyProvider, _is_chat_model as requesty_is_chat
from providers.requesty import _is_free_model as requesty_is_free
from providers.vaaya import VaayaProvider, _is_free_model_id as vaaya_is_free_id
from providers.vaaya import _is_non_chat as vaaya_is_non_chat
from providers.zabio import VERIFIED_FREE_MODEL_IDS as ZABIO_VERIFIED_IDS
from providers.zabio import ZabioProvider
from core.router import SwarmRouter
from core.storage import Storage


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _mock_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _json_response(payload: dict[str, Any], status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=payload)


# ---------------------------------------------------------------------------
# Requesty
# ---------------------------------------------------------------------------


def test_requesty_free_and_chat_filters():
    assert requesty_is_free({"id": "a/model", "pricing": [{"input_price": 0, "output_price": 0}]})
    assert not requesty_is_free({"id": "a/model", "pricing": [{"input_price": 1, "output_price": 0}]})
    assert not requesty_is_free({"id": "a/model", "pricing": []})
    assert requesty_is_chat({"api": "chat", "supports_output_text": True})
    assert not requesty_is_chat({"api": "image", "supports_output_text": True})
    assert not requesty_is_chat({"api": "chat", "supports_output_text": False})


@pytest.mark.asyncio
async def test_requesty_list_models_filters_paid_and_non_chat():
    payload = {
        "data": [
            {
                "id": "nvidia/nemotron-3-ultra-550b-a55b",
                "context_window": 1048576,
                "api": "chat",
                "supports_output_text": True,
                "supports_tool_calling": True,
                "pricing": [{"input_price": 0, "output_price": 0}],
            },
            {
                "id": "paid/model",
                "context_window": 128000,
                "api": "chat",
                "supports_output_text": True,
                "pricing": [{"input_price": 0.1, "output_price": 0.2}],
            },
            {
                "id": "free/image",
                "api": "image",
                "supports_output_text": False,
                "pricing": [{"input_price": 0, "output_price": 0}],
            },
        ]
    }

    async def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://router.requesty.ai/v1/models"
        return _json_response(payload)

    client = _mock_client(handler)
    try:
        models = await RequestyProvider(api_key="rqst_test", client=client).list_models()
    finally:
        await client.aclose()

    assert [m.model_id for m in models] == ["nvidia/nemotron-3-ultra-550b-a55b"]
    assert models[0].is_free is True
    assert models[0].supports_tools is True
    assert models[0].context_length == 1048576
    assert models[0].quality_score >= 0.9


# ---------------------------------------------------------------------------
# Vaaya
# ---------------------------------------------------------------------------


def test_vaaya_free_and_chat_filters():
    assert vaaya_is_free_id("vaaya/free")
    assert vaaya_is_free_id("deepseek/deepseek-v4-flash:free")
    assert not vaaya_is_free_id("openrouter/free")
    assert not vaaya_is_free_id("openai/gpt-oss-120b")
    assert vaaya_is_non_chat("kokoro-82m:free")
    assert vaaya_is_non_chat("whisper-large-v3-turbo:free")
    assert not vaaya_is_non_chat("openai/gpt-oss-120b:free")


@pytest.mark.asyncio
async def test_vaaya_list_models_filters_paid_audio_and_openrouter_route():
    payload = {
        "data": [
            {"id": "vaaya/free", "name": "Vaaya Free"},
            {"id": "openai/gpt-oss-120b:free"},
            {"id": "kokoro-82m:free"},
            {"id": "openrouter/free"},
            {"id": "openai/gpt-oss-20b"},
        ]
    }

    async def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://vaaya.ai/api/llm/v1/models"
        return _json_response(payload)

    client = _mock_client(handler)
    try:
        models = await VaayaProvider(api_key="vaay_test", client=client).list_models()
    finally:
        await client.aclose()

    assert [m.model_id for m in models] == ["vaaya/free", "openai/gpt-oss-120b:free"]
    assert all(m.is_free and m.provider == "vaaya" for m in models)


# ---------------------------------------------------------------------------
# Groq
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_groq_list_models_excludes_audio_and_safeguard():
    payload = {
        "data": [
            {"id": "openai/gpt-oss-120b", "active": True, "context_window": 131072},
            {"id": "qwen/qwen3.8-27b", "active": True, "context_window": 131072},
            {"id": "whisper-large-v3", "active": True},
            {"id": "openai/gpt-oss-safeguard-20b", "active": True},
            {"id": "allam-2-7b", "active": False, "context_window": 4096},
        ]
    }

    async def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.groq.com/openai/v1/models"
        return _json_response(payload)

    client = _mock_client(handler)
    try:
        models = await GroqProvider(api_key="gsk_test", client=client).list_models()
    finally:
        await client.aclose()

    ids = [m.model_id for m in models]
    assert ids == ["openai/gpt-oss-120b", "qwen/qwen3.8-27b"]
    assert models[0].supports_tools is True
    assert models[0].is_free is True


# ---------------------------------------------------------------------------
# Gemini
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gemini_list_models_uses_native_key_header_and_filters_free():
    payload = {
        "models": [
            {
                "name": "models/gemini-3.5-flash-lite",
                "displayName": "Gemini 3.5 Flash Lite",
                "supportedGenerationMethods": ["generateContent", "countTokens"],
                "inputTokenLimit": 1048576,
            },
            {
                "name": "models/gemini-2.5-flash",
                "displayName": "Gemini 2.5 Flash",
                "supportedGenerationMethods": ["generateContent"],
                "inputTokenLimit": 1048576,
            },
            {
                "name": "models/gemini-4-pro-preview",
                "displayName": "Gemini 4 Pro",
                "supportedGenerationMethods": ["generateContent"],
                "inputTokenLimit": 2097152,
            },
            {
                "name": "models/gemini-2.5-flash-image",
                "displayName": "Gemini Image",
                "supportedGenerationMethods": ["generateContent"],
                "inputTokenLimit": 32768,
            },
            {
                "name": "models/text-embedding-004",
                "displayName": "Embedding",
                "supportedGenerationMethods": ["embedContent"],
                "inputTokenLimit": 2048,
            },
        ]
    }

    async def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url).startswith("https://generativelanguage.googleapis.com/v1beta/models")
        assert request.headers.get("x-goog-api-key") == "gem_test"
        assert "authorization" not in request.headers
        return _json_response(payload)

    # The default client carries Bearer auth for chat; discovery must strip it.
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        headers={"Authorization": "Bearer gem_test"},
    )
    try:
        models = await GeminiProvider(api_key="gem_test", client=client).list_models()
    finally:
        await client.aclose()

    ids = {m.model_id for m in models}
    assert ids == {m for m in GEMINI_VERIFIED_IDS if m in {"gemini-3.5-flash-lite", "gemini-2.5-flash"}}
    assert all(m.is_free and m.supports_tools and m.provider == "gemini" for m in models)

    provider = GeminiProvider(
        api_key="gem_test",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    try:
        err = provider.classify_error(429, {}, {"error": {"message": "quota exceeded"}})
    finally:
        await provider.client.aclose()
    assert err.type == ErrorType.RATE_LIMIT_ACCOUNT
    assert err.provider_wide is True


# ---------------------------------------------------------------------------
# Cloudflare Workers AI
# ---------------------------------------------------------------------------


def test_cloudflare_property_helpers():
    props = _properties_map(
        {
            "properties": [
                {"property_id": "context_window", "value": 131072},
                {"property_id": "function_calling", "value": True},
                {"property_id": "require_workers_paid", "value": False},
            ]
        }
    )
    assert props["context_window"] == 131072
    assert props["function_calling"] is True
    assert _truthy(props["require_workers_paid"]) is False
    assert _truthy("true") is True
    assert _truthy("false") is False
    assert _is_decision_or_safety("@cf/meta/llama-guard-4-12b")
    assert not _is_decision_or_safety("@cf/openai/gpt-oss-120b")


@pytest.mark.asyncio
async def test_cloudflare_list_models_filters_paid_safety_and_non_chat():
    payload = {
        "result": [
            {
                "name": "@cf/openai/gpt-oss-120b",
                "task": {"name": "Text Generation"},
                "properties": [
                    {"property_id": "context_window", "value": 128000},
                    {"property_id": "function_calling", "value": True},
                    {"property_id": "require_workers_paid", "value": False},
                ],
            },
            {
                "name": "@cf/zai-org/glm-5.3",
                "task": {"name": "Text Generation"},
                "properties": [{"property_id": "require_workers_paid", "value": True}],
            },
            {
                "name": "@cf/meta/llama-guard-4-12b",
                "task": {"name": "Text Generation"},
                "properties": [],
            },
            {
                "name": "@cf/baai/bge-base-en-v1.5",
                "task": {"name": "Text Embeddings"},
                "properties": [],
            },
            {
                "name": "@cf/utter-project/eurollm-9b-it",
                "task": {"name": "Text Generation"},
                "properties": [],
            },
        ]
    }

    async def handler(request: httpx.Request) -> httpx.Response:
        assert "/accounts/acct123/ai/models/search" in str(request.url)
        return _json_response(payload)

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        headers={"Authorization": "Bearer cf_test"},
    )
    try:
        provider = CloudflareProvider(api_key="cf_test", account_id="acct123", client=client)
        models = await provider.list_models()
    finally:
        await client.aclose()
        await provider.aclose()

    assert [m.model_id for m in models] == ["@cf/openai/gpt-oss-120b"]
    assert models[0].is_free is True
    assert models[0].supports_tools is True
    assert models[0].context_length == 128000


@pytest.mark.asyncio
async def test_cloudflare_classifies_403_model_access_as_model_not_found():
    client = httpx.AsyncClient()
    try:
        provider = CloudflareProvider(api_key="cf_test", account_id="acct123", client=client)
        err = provider.classify_error(
            403,
            {},
            {"errors": [{"message": "Model is not available on the free plan"}]},
        )
        assert err.type == ErrorType.MODEL_NOT_FOUND
        assert "free plan" in err.message
    finally:
        await client.aclose()


# ---------------------------------------------------------------------------
# Zabio
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_zabio_list_models_only_verified_free_tier_chat():
    payload = {
        "data": [
            {
                "id": "deepseek-flash@together",
                "zabio": {
                    "kind": "chat",
                    "availability": "available",
                    "free_tier": True,
                    "capabilities": {"context_window": 1000000, "tools": True},
                },
            },
            {
                "id": "qwen3.5-9b",
                "zabio": {
                    "kind": "chat",
                    "availability": "available",
                    "free_tier": True,
                    "capabilities": {"context_window": 262144, "tools": True},
                },
            },
            {
                "id": "gpt-oss-120b",
                "zabio": {
                    "kind": "chat",
                    "availability": "available",
                    "free_tier": True,
                    "capabilities": {"context_window": 131072, "tools": True},
                },
            },
            {
                "id": "paid-model",
                "zabio": {
                    "kind": "chat",
                    "availability": "available",
                    "free_tier": False,
                    "capabilities": {},
                },
            },
        ]
    }

    async def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.zabio.ai/v1/models"
        return _json_response(payload)

    client = _mock_client(handler)
    try:
        provider = ZabioProvider(api_key="zb_test", client=client)
        models = await provider.list_models()
        err = provider.classify_error(429, {}, {"error": {"message": "rate limit"}})
    finally:
        await client.aclose()

    ids = {m.model_id for m in models}
    assert ids == {"deepseek-flash@together", "qwen3.5-9b"}
    assert ids <= ZABIO_VERIFIED_IDS
    assert all(m.is_free and m.provider == "zabio" for m in models)
    assert err.type == ErrorType.RATE_LIMIT_ACCOUNT
    assert err.provider_wide is True


# ---------------------------------------------------------------------------
# Shared OpenAI-compatible behavior
# ---------------------------------------------------------------------------


class _DummyProvider(OpenAICompatibleProvider):
    name = "dummy"
    default_base_url = "https://dummy.example/v1"

    async def list_models(self) -> list[ModelInfo]:
        return []


@pytest.mark.asyncio
async def test_openai_compatible_chat_success_and_error_extraction():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/chat/completions"):
            return _json_response(
                {
                    "choices": [
                        {"index": 0, "message": {"role": "assistant", "content": "OK"}}
                    ]
                }
            )
        return _json_response({"error": {"message": "not found"}}, status=404)

    client = _mock_client(handler)
    provider = _DummyProvider(api_key="test-key", client=client)
    try:
        response = await provider.chat(
            {"model": "dummy-model", "messages": [{"role": "user", "content": "hi"}]}
        )
        assert isinstance(response, ProviderResponse)
        assert response.ok is True
        assert response.body["choices"][0]["message"]["content"] == "OK"

        # Cloudflare-style error list is flattened into a readable message.
        err = provider.classify_error(
            400,
            {},
            {"errors": [{"message": "tool calling unsupported"}]},
        )
        assert err.type == ErrorType.TOOLS_UNSUPPORTED
        assert "tool calling unsupported" in err.message

        err = provider.classify_error(
            429,
            {},
            {"error": {"message": "quota exceeded", "code": "insufficient_quota"}},
        )
        assert err.type == ErrorType.RATE_LIMIT_ACCOUNT
        assert err.provider_wide is True
    finally:
        await client.aclose()
        await provider.aclose()


# ---------------------------------------------------------------------------
# Config validation
# ---------------------------------------------------------------------------


def _base_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "SWARM_PROVIDERS": "requesty,vaaya,groq,gemini,cloudflare,zabio",
        "REQUESTY_API_KEY": "rqst_test",
        "VAAYA_API_KEY": "vaay_test",
        "GROQ_API_KEY": "gsk_test",
        "GEMINI_API_KEY": "gem_test",
        "CLOUDFLARE_API_TOKEN": "cf_test",
        "CLOUDFLARE_ACCOUNT_ID": "acct123",
        "ZABIO_API_KEY": "zb_test",
        "SWARM_HOST": "127.0.0.1",
        "SWARM_CLIENT_API_KEY": "client-key",
        "SWARM_DB_PATH": ":memory:",
    }
    values.update(overrides)
    return Settings(**values)


def test_config_accepts_all_new_providers_and_redacts_secrets():
    settings = _base_settings().validate_runtime()
    assert settings.providers == ["requesty", "vaaya", "groq", "gemini", "cloudflare", "zabio"]
    assert settings.api_key_for("requesty") == "rqst_test"
    assert settings.api_key_for("cloudflare") == "cf_test"
    redacted = settings.redacted()
    assert redacted["keys_configured"]["gemini"] is True
    assert redacted["cloudflare_account_configured"] is True
    assert "rqst_test" not in str(redacted)
    assert "cf_test" not in str(redacted)


@pytest.mark.parametrize(
    "overrides,needle",
    [
        ({"SWARM_PROVIDERS": "requesty", "REQUESTY_API_KEY": None}, "REQUESTY_API_KEY"),
        ({"SWARM_PROVIDERS": "zabio", "ZABIO_API_KEY": None}, "ZABIO_API_KEY"),
        ({"SWARM_PROVIDERS": "cloudflare", "CLOUDFLARE_ACCOUNT_ID": None}, "CLOUDFLARE_ACCOUNT_ID"),
    ],
)
def test_config_rejects_missing_provider_credentials(overrides: dict[str, Any], needle: str):
    with pytest.raises(ConfigError, match=needle):
        _base_settings(**overrides).validate_runtime()


# ---------------------------------------------------------------------------
# Namespacing and quality-aware auto ranking
# ---------------------------------------------------------------------------


def test_split_namespaced_ids_for_new_providers():
    assert split_namespaced_model_id("groq/openai/gpt-oss-120b") == ("groq", "openai/gpt-oss-120b")
    assert split_namespaced_model_id("vaaya/vaaya/free") == ("vaaya", "vaaya/free")
    assert split_namespaced_model_id("cloudflare/@cf/openai/gpt-oss-120b") == (
        "cloudflare",
        "@cf/openai/gpt-oss-120b",
    )
    assert namespaced_model_id("requesty", "google/gemma-4-31b-it") == "requesty/google/gemma-4-31b-it"


class _StaticProvider(Provider):
    def __init__(self, name: str, models: list[ModelInfo]):
        self.name = name
        self._models = models

    async def list_models(self) -> list[ModelInfo]:
        return self._models

    async def chat(self, payload: dict[str, Any], stream: bool = False):
        return ProviderResponse(
            200,
            body={
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": "ok"}}
                ]
            },
        )

    def classify_error(self, status: int, headers: dict[str, str], body: Any):
        raise NotImplementedError

    async def key_info(self) -> dict[str, Any]:
        return {}


def _model(provider: str, model_id: str, quality: float, is_free: bool = True) -> ModelInfo:
    return ModelInfo(
        provider=provider,
        model_id=model_id,
        context_length=128000,
        supports_tools=True,
        supports_streaming=True,
        is_free=is_free,
        quality_score=quality,
    )


@pytest.mark.asyncio
async def test_auto_prefers_quality_and_hides_paid_models_when_free_only():
    settings = Settings(
        SWARM_PROVIDERS="alpha,beta",
        SWARM_HOST="127.0.0.1",
        SWARM_DB_PATH=":memory:",
        SWARM_FREE_ONLY=True,
    )
    storage = Storage(":memory:")
    await storage.init()
    providers = [
        _StaticProvider(
            "alpha",
            [
                _model("alpha", "weak/model", 0.3),
                _model("alpha", "strong/model", 0.95),
                _model("alpha", "paid/model", 1.0, is_free=False),
            ],
        ),
        _StaticProvider("beta", [_model("beta", "mid/model", 0.6)]),
    ]
    router = SwarmRouter(providers=providers, storage=storage, settings=settings)
    try:
        await router.refresh_models(force=True)
        ranked = await router.select_models(
            {"model": "auto", "messages": [{"role": "user", "content": "hi"}]}
        )
        assert [r.model.namespaced_id for r in ranked] == [
            "alpha/strong/model",
            "beta/mid/model",
            "alpha/weak/model",
        ]
    finally:
        await router.aclose()
        await storage.close()
