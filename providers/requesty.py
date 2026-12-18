"""
Requesty provider.

Requesty's /models metadata includes explicit pricing. Only zero-priced chat
models are exposed so the gateway stays free-only.
"""

from __future__ import annotations

from typing import Any

from core.models import ModelInfo, infer_model_quality
from providers.openai_compatible import OpenAICompatibleProvider


class RequestyProvider(OpenAICompatibleProvider):
    name = "requesty"
    default_base_url = "https://router.requesty.ai/v1"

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
            if not _is_chat_model(item):
                continue
            if not _is_free_model(item):
                continue

            model_id = model_id.strip()
            models.append(
                ModelInfo(
                    provider=self.name,
                    model_id=model_id,
                    display_name=str(item.get("model_canonical_name") or item.get("name") or model_id),
                    context_length=_as_int(item.get("context_window") or item.get("context_length")),
                    supports_tools=bool(item.get("supports_tool_calling")),
                    supports_streaming=True,
                    is_free=True,
                    is_available=True,
                    quality_score=infer_model_quality(model_id),
                    raw=item,
                )
            )

        models.sort(key=lambda m: (-m.quality_score, -(m.context_length or 0), m.model_id))
        return models


def _is_chat_model(item: dict[str, Any]) -> bool:
    api = str(item.get("api") or "chat").strip().lower()
    if api not in {"chat", "completion", "chat/completions"}:
        return False
    if item.get("supports_output_text") is False:
        return False
    return True


def _is_free_model(item: dict[str, Any]) -> bool:
    model_id = str(item.get("id") or "").lower()
    prices: list[float] = []

    for key in ("input_price", "cached_price", "output_price"):
        value = _as_float(item.get(key))
        if value is not None:
            prices.append(value)

    pricing = item.get("pricing")
    if isinstance(pricing, list):
        for row in pricing:
            if not isinstance(row, dict):
                continue
            for key in ("input_price", "cached_price", "output_price", "caching_price"):
                value = _as_float(row.get(key))
                if value is not None:
                    prices.append(value)
    elif isinstance(pricing, dict):
        for key in ("prompt", "completion", "input", "output", "request", "input_price", "output_price"):
            value = _as_float(pricing.get(key))
            if value is not None:
                prices.append(value)

    if prices:
        return all(v == 0 for v in prices)
    return bool(item.get("is_free") or item.get("free") or model_id.endswith(":free"))


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def _as_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        parsed = int(float(str(value)))
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None
