"""
Vaaya provider.

Vaaya's free models are marked with a `:free` suffix (plus the virtual
`vaaya/free` model). Audio-only free models are filtered out.
"""

from __future__ import annotations

from core.models import ModelInfo, infer_model_quality
from providers.openai_compatible import OpenAICompatibleProvider

_NON_CHAT_MARKERS = (
    "whisper",
    "transcribe",
    "speech",
    "audio",
    "tts",
    "kokoro",
    "orpheus",
    "embed",
    "embedding",
    "image",
    "video",
    "rerank",
    "moderation",
    "guard",
    "safeguard",
)


class VaayaProvider(OpenAICompatibleProvider):
    name = "vaaya"
    default_base_url = "https://vaaya.ai/api/llm/v1"

    async def list_models(self) -> list[ModelInfo]:
        body = await self._discover_json(f"{self.base_url}/models")
        data = body.get("data", []) if isinstance(body, dict) else []
        models: list[ModelInfo] = []

        for item in data:
            if not isinstance(item, dict):
                continue
            model_id = item.get("id")
            if not isinstance(model_id, str) or not model_id.strip():
                continue
            model_id = model_id.strip()
            if not _is_free_model_id(model_id):
                continue
            if _is_non_chat(model_id):
                continue

            models.append(
                ModelInfo(
                    provider=self.name,
                    model_id=model_id,
                    display_name=_display_name(item, model_id),
                    context_length=_as_int(item.get("context_length") or item.get("context_window")),
                    supports_tools=True,
                    supports_streaming=True,
                    is_free=True,
                    is_available=True,
                    quality_score=infer_model_quality(model_id),
                    raw=item,
                )
            )

        models.sort(key=lambda m: (-m.quality_score, m.model_id))
        return models


def _is_free_model_id(model_id: str) -> bool:
    lowered = model_id.strip().lower()
    if lowered == "openrouter/free":
        # Known to return 402 paid_credit_required on the supplied key.
        return False
    return lowered == "vaaya/free" or lowered.endswith(":free")


def _is_non_chat(model_id: str) -> bool:
    lowered = model_id.lower()
    return any(marker in lowered for marker in _NON_CHAT_MARKERS)


def _display_name(item: dict, model_id: str) -> str:
    name = item.get("name")
    return str(name) if name else model_id


def _as_int(value: object) -> int | None:
    if value is None:
        return None
    try:
        parsed = int(float(str(value)))
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None
