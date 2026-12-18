"""
Google Gemini provider via the OpenAI-compatible endpoint.

Discovery uses the native models endpoint for token limits and generation
methods, then keeps only models verified to work on the free tier. Paid-only
Pro/Omni/image/audio/live/embedding families are never exposed.
"""

from __future__ import annotations

from typing import Any

from core.models import ModelInfo, ProviderError, ErrorType, infer_model_quality
from providers.openai_compatible import OpenAICompatibleProvider

# Models verified to answer on the free-tier API key. Intersected with live
# discovery so removed models disappear automatically.
VERIFIED_FREE_MODEL_IDS: frozenset[str] = frozenset(
    {
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-flash-lite-latest",
        "gemini-3-flash-preview",
        "gemini-3.1-flash-lite-preview",
        "gemini-3.1-flash-lite",
        "gemini-3.5-flash-lite",
    }
)


class GeminiProvider(OpenAICompatibleProvider):
    name = "gemini"
    default_base_url = "https://generativelanguage.googleapis.com/v1beta/openai"
    native_models_url = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000"

    async def list_models(self) -> list[ModelInfo]:
        body = await self._discover_json(
            self.native_models_url,
            headers={"x-goog-api-key": self.current_key},
            use_default_auth=False,
        )
        data = body.get("models", []) if isinstance(body, dict) else []
        models: list[ModelInfo] = []

        for item in data:
            if not isinstance(item, dict):
                continue
            raw_name = item.get("name")
            if not isinstance(raw_name, str) or not raw_name.strip():
                continue
            model_id = raw_name.strip().removeprefix("models/")
            if model_id not in VERIFIED_FREE_MODEL_IDS:
                continue
            methods = {str(m).lower() for m in (item.get("supportedGenerationMethods") or [])}
            if "generatecontent" not in methods:
                continue

            models.append(
                ModelInfo(
                    provider=self.name,
                    model_id=model_id,
                    display_name=str(item.get("displayName") or model_id),
                    context_length=_as_int(item.get("inputTokenLimit")),
                    supports_tools=True,
                    supports_streaming=True,
                    is_free=True,
                    is_available=True,
                    quality_score=infer_model_quality(model_id),
                    raw=item,
                )
            )

        models.sort(key=lambda m: (-m.quality_score, -(m.context_length or 0), m.model_id))
        return models

    def _rate_limit_is_account_wide(self, lowered_message: str, body: Any) -> bool:
        # Gemini free-tier limits are project/key-wide; cool the provider and
        # fail over to another free provider rather than trying every model.
        return True

    def classify_error(self, status: int, headers: dict[str, str], body: Any) -> ProviderError:
        err = super().classify_error(status, headers, body)
        if status == 429:
            err.type = ErrorType.RATE_LIMIT_ACCOUNT
            err.provider_wide = True
        return err


def _as_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        parsed = int(float(str(value)))
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None
