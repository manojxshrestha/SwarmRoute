# Zabio

Zabio is an OpenAI-compatible API in beta with a Free plan and selected free-tier chat models. SwarmRoute exposes only verified `free_tier: true` chat models available on the supplied key; paid, locked, and virtual `auto/*` routes are excluded.

## At a glance

| Item | Value |
|---|---|
| Official site | [zabio.ai](https://zabio.ai) |
| Web app / dashboard | [app.zabio.ai](https://app.zabio.ai) — create/view keys under **API keys** |
| Quickstart | [zabio.ai/docs/core/quickstart](https://zabio.ai/docs/core/quickstart) |
| API reference | [zabio.ai/docs/core/api-reference](https://zabio.ai/docs/core/api-reference) |
| Errors / free-tier limits | [zabio.ai/docs/core/errors](https://zabio.ai/docs/core/errors) |
| Billing | [zabio.ai/docs/cloud/billing](https://zabio.ai/docs/cloud/billing) |
| Models and routing | [zabio.ai/docs/core/models](https://zabio.ai/docs/core/models) |
| API base URL | `https://api.zabio.ai/v1` (US explicit: `https://api-us.zabio.ai/v1`) |
| SwarmRoute env var | `ZABIO_API_KEY` |
| SwarmRoute model namespace | `zabio/<model-id>` |

## Free-tier limits and reset time

- **Requests per day:** **50 successful requests per UTC day** on the Free plan.
- **Requests per minute:** **20 RPM** on the Free plan.
- **Daily fair-use cost limit:** `daily_cost` limit resets at **00:00 UTC**.
- **Reset time:** **00:00 UTC daily** for both daily requests and daily cost. `Retry-After` on a free-tier `429` counts down to 00:00 UTC.
- **Request caps:** Free plan rejects requests with more than **16,000 input tokens** or an explicit `max_tokens` above **2,000** with `free_tier_limit`.
- Free rate-limit headers (`x-ratelimit-*-requests-day` and the minute bucket) are sent on Free responses.
- A top-up removes free-plan limits. Zabio is in beta; check the dashboard and [errors docs](https://zabio.ai/docs/core/errors) for current values.

## Setup in SwarmRoute

```bash
SWARM_PROVIDERS=zabio
ZABIO_API_KEY=zb_live_...
```

Zabio creates a first key for new accounts and displays it on the dashboard. You can also create keys under **API keys** in [app.zabio.ai](https://app.zabio.ai). Store the value in `.env` only; Zabio shows a key's full value only once.

## Verified free models

| Model ID | Namespaced ID | Notes |
|---|---|---|
| `deepseek-flash@together` | `zabio/deepseek-flash@together` | Free-tier chat model |
| `mistral-small-2603` | `zabio/mistral-small-2603` | Free-tier chat model |
| `qwen3.5-9b` | `zabio/qwen3.5-9b` | Free-tier chat model |

## How SwarmRoute filters Zabio models

- Discovery reads `/models` and keeps only models in the verified free chat set.
- Requires `zabio.kind == "chat"`, `zabio.availability == "available"`, and `zabio.free_tier == true`.
- Excludes virtual `auto/*` routes and paid/locked models.
- `gpt-oss-120b` was excluded from the verified set because it failed as a non-serverless model (`400`) on the supplied key.

## Notes

- Free-tier limits apply to the key/account, so rate-limit errors cool the provider and fail over.
- Keep requests within the Free plan input/output caps or enable paid usage according to Zabio's billing docs.
- Zabio's API response includes an extra `zabio` metadata object; SwarmRoute relays standard OpenAI chat completion responses.

## Official links

- [Zabio website](https://zabio.ai)
- [Zabio app](https://app.zabio.ai)
- [Quickstart](https://zabio.ai/docs/core/quickstart)
- [API reference](https://zabio.ai/docs/core/api-reference)
- [Errors and free-tier limits](https://zabio.ai/docs/core/errors)
