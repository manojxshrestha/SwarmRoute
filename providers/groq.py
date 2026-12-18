"""
Groq provider (free-tier chat models only).

Groq exposes OpenAI-compatible chat completions and a free API tier. Audio,
TTS, prompt-guard and safeguard-only models are filtered out of discovery.
"""

from __future__ import annotations

from typing import Any

from core.models import ModelInfo, infer_model_quality
from providers.openai_compatible import OpenAICompatibleProvider

_NON_CHAT_MARKERS = (
    "whisper",
    "transcribe",
    "orpheus",
    "tts",
    "speech",
    "audio",
    "guard",
    "safeguard",
    "embed",
    "embedding",
    "moderation",
    "rerank",
)


class GroqProvider(OpenAICompatibleProvider):
    name = "groq"
    default_base_url = "https://api.groq.com/openai/v1"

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
            if item.get("active") is False:
                continue
            if not _is_chat_model(item, model_id):
                continue

            models.append(
                ModelInfo(
                    provider=self.name,
                    model_id=model_id,
                    display_name=str(item.get("name") or model_id),
                    context_length=_as_int(
                        item.get("context_length") or item.get("context_window") or item.get("max_completion_tokens")
                    ),
                    supports_tools=_supports_tools(item, model_id),
                    supports_streaming=True,
                    is_free=True,
                    is_available=True,
                    quality_score=infer_model_quality(model_id),
                    raw=item,
                )
            )

        models.sort(key=lambda m: (-m.quality_score, -(m.context_length or 0), m.model_id))
        return models


def _is_chat_model(item: dict[str, Any], model_id: str) -> bool:
    lowered = model_id.lower()
    if any(marker in lowered for marker in _NON_CHAT_MARKERS):
        return False

    output_modalities = item.get("output_modalities")
    if isinstance(output_modalities, list) and output_modalities:
        outputs = {str(m).lower() for m in output_modalities}
        if "text" not in outputs:
            return False

    input_modalities = item.get("input_modalities")
    if isinstance(input_modalities, list) and input_modalities:
        inputs = {str(m).lower() for m in input_modalities}
        if "text" not in inputs:
            return False

    return True


def _supports_tools(item: dict[str, Any], model_id: str) -> bool:
    features = item.get("supported_features")
    if isinstance(features, list) and features:
        normalized = {str(f).lower() for f in features}
        return bool({"tools", "function_calling", "tool_calling"} & normalized)
    lowered = model_id.lower()
    return any(family in lowered for family in ("qwen", "gpt-oss", "llama", "mistral", "deepseek", "glm"))


def _as_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        parsed = int(float(str(value)))
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None
