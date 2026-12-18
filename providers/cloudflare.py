"""
Cloudflare Workers AI provider (free-plan models only).

The model catalog is account-specific and may include paid-only, decision or
safety models. Discovery reads the live catalog and keeps only text-generation
models available on the Workers AI free plan.
"""

from __future__ import annotations

import httpx
from typing import Any

from core.config import Settings
from core.models import ErrorType, ModelInfo, ProviderError, infer_model_quality
from providers.openai_compatible import OpenAICompatibleProvider

# Catalog entries that looked free on the plan but failed live probes
# (access-request-only or unavailable to this account).
_NON_WORKING_FREE_MODELS: frozenset[str] = frozenset(
    {
        "@cf/utter-project/eurollm-9b-it",
        "@cf/swiss-ai/apertus-v1.5-8b",
        "@cf/meta/llama-3.2-11b-vision-instruct",
    }
)

_DECISION_OR_SAFETY_MARKERS = (
    "clef",
    "clair",
    "llama-guard",
    "prompt-guard",
    "safeguard",
    "/guard",
    "moderation",
)


class CloudflareProvider(OpenAICompatibleProvider):
    name = "cloudflare"

    def __init__(
        self,
        api_keys: list[str] | None = None,
        api_key: str | None = None,
        account_id: str = "",
        request_timeout_seconds: float = 120.0,
        connect_timeout_seconds: float = 10.0,
        clients: list[httpx.AsyncClient] | None = None,
        client: Any = None,
    ) -> None:
        account = (account_id or "").strip()
        if not account:
            raise ValueError("Cloudflare account ID is required")
        self.account_id = account
        self.catalog_url = (
            f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/models/search?per_page=200"
        )
        base_url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1"
        super().__init__(
            api_keys=api_keys,
            api_key=api_key,
            base_url=base_url,
            request_timeout_seconds=request_timeout_seconds,
            connect_timeout_seconds=connect_timeout_seconds,
            clients=clients,
            client=client,
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> "CloudflareProvider":
        keys = settings.provider_keys(cls.name)
        account_id = settings.cloudflare_account_id
        if not keys:
            raise ValueError("Cloudflare API token is not configured")
        if not account_id:
            raise ValueError("Cloudflare account ID is not configured")
        return cls(
            api_keys=keys,
            account_id=account_id,
            request_timeout_seconds=settings.swarm_request_timeout_seconds,
            connect_timeout_seconds=settings.swarm_connect_timeout_seconds,
        )

    async def list_models(self) -> list[ModelInfo]:
        body = await self._discover_json(self.catalog_url)
        data = body.get("result", []) if isinstance(body, dict) else []
        models: list[ModelInfo] = []

        for item in data:
            if not isinstance(item, dict):
                continue
            model_id = item.get("name")
            if not isinstance(model_id, str) or not model_id.strip():
                continue
            model_id = model_id.strip()
            if not model_id.startswith("@cf/"):
                continue

            task = item.get("task")
            task_name = str(task.get("name") if isinstance(task, dict) else task or "")
            if task_name.strip().lower() != "text generation":
                continue
            if _is_decision_or_safety(model_id):
                continue
            if model_id in _NON_WORKING_FREE_MODELS:
                continue

            props = _properties_map(item)
            if _truthy(props.get("require_workers_paid")):
                continue

            models.append(
                ModelInfo(
                    provider=self.name,
                    model_id=model_id,
                    display_name=str(item.get("name") or model_id),
                    context_length=_as_int(props.get("context_window")),
                    supports_tools=_truthy(props.get("function_calling")),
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
        # Workers AI free allocation/rate limits are account-wide.
        return True

    def classify_error(self, status: int, headers: dict[str, str], body: Any) -> ProviderError:
        err = super().classify_error(status, headers, body)
        if status == 403 and err.type == ErrorType.MODEL_NOT_FOUND:
            return ProviderError(
                type=ErrorType.MODEL_NOT_FOUND,
                message=err.message or "Cloudflare model is not available on the free plan",
                raw=body,
            )
        return err


def _properties_map(item: dict[str, Any]) -> dict[str, Any]:
    props: dict[str, Any] = {}
    raw = item.get("properties")
    if isinstance(raw, list):
        for row in raw:
            if isinstance(row, dict) and row.get("property_id"):
                props[str(row["property_id"])] = row.get("value")
    elif isinstance(raw, dict):
        props.update(raw)
    return props


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _is_decision_or_safety(model_id: str) -> bool:
    lowered = model_id.lower()
    return any(marker in lowered for marker in _DECISION_OR_SAFETY_MARKERS)


def _as_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        parsed = int(float(str(value)))
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None
