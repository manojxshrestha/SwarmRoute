"""
Zabio provider (free-tier eligible chat models only).

Zabio lists paid per-token prices but marks individual models with
`zabio.free_tier = true` and `availability = available`. Only verified
free-tier chat models are exposed; virtual `auto/*` routes and paid/disabled
models are excluded.
"""

from __future__ import annotations

from typing import Any

from core.models import ModelInfo, infer_model_quality
from providers.openai_compatible import OpenAICompatibleProvider

# Free-tier chat models that passed live chat + tool probes on the supplied key.
VERIFIED_FREE_MODEL_IDS: frozenset[str] = frozenset(
    {
        "deepseek-flash@together",
        "mistral-small-2603",
        "qwen3.5-9b",
    }
)


class ZabioProvider(OpenAICompatibleProvider):
    name = "zabio"
    default_base_url = "https://api.zabio.ai/v1"

    async def list_models(self) -> list[ModelInfo]:
        body = await self._discover_json(f"{self.base_url}/models")
        data = body.get("data", []) if isinstance(body, dict) else []
        models: list[ModelInfo] = []

        for item in data:
            if not isinstance(item, dict):
                continue
            model_id = item.get("id")
            if not isinstance(model_id, str) or model_id.strip() not in VERIFIED_FREE_MODEL_IDS:
                continue
            model_id = model_id.strip()
            zabio = item.get("zabio")
            if not isinstance(zabio, dict):
                continue
            if zabio.get("kind") != "chat":
                continue
            if zabio.get("availability") != "available":
                continue
            if zabio.get("free_tier") is not True:
                continue

            caps = zabio.get("capabilities") if isinstance(zabio.get("capabilities"), dict) else {}
            models.append(
                ModelInfo(
                    provider=self.name,
                    model_id=model_id,
                    display_name=model_id,
                    context_length=_as_int(caps.get("context_window")),
                    supports_tools=bool(caps.get("tools")),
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
        # Free-tier request limits apply to the key/account.
        return True


def _as_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        parsed = int(float(str(value)))
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None
