# OpenRouter

OpenRouter is the original and only multi-key provider in SwarmRoute. It exposes an OpenAI-compatible API with free model variants marked by a `:free` suffix or zero-price metadata.

## At a glance

| Item | Value |
|---|---|
| Official site | [openrouter.ai](https://openrouter.ai) |
| API key page | [openrouter.ai/settings/keys](https://openrouter.ai/settings/keys) |
| Credits / billing | [openrouter.ai/settings/credits](https://openrouter.ai/settings/credits) |
| Official docs | [openrouter.ai/docs](https://openrouter.ai/docs) |
| Rate-limit docs | [openrouter.ai/docs/api-reference/limits](https://openrouter.ai/docs/api-reference/limits) |
| API base URL | `https://openrouter.ai/api/v1` |
| SwarmRoute env vars | `OPENROUTER_API_KEY_1`, `OPENROUTER_API_KEY_2`, ... (legacy `OPENROUTER_API_KEY` supported) |
| SwarmRoute model namespace | `openrouter/<model-id>` |

## Free-tier limits and reset time

| Credits purchased (all time) | Requests per minute | Requests per day |
|---|---|---|
| Less than $10 | 20 RPM | 50 RPD |
| At least $10 | 20 RPM | 1,000 RPD |

- Applies to free model variants (IDs ending in `:free`).
- **Daily reset:** **00:00 UTC** — OpenRouter tracks `free_model_daily_requests` for the current UTC day. The `GET /api/v1/key` endpoint reports `used`, `limit`, and `remaining`.
- Limits are account/workspace-level. Additional keys or accounts do not necessarily multiply free capacity (OpenRouter governs capacity globally).
- A negative account balance can cause `402` errors even on free models.
- OpenRouter also has key-management and per-IP limits; those are separate from free chat-model quotas.

## Setup in SwarmRoute

```bash
SWARM_PROVIDERS=openrouter,requesty,gemini,groq,cloudflare,vaaya,zabio

OPENROUTER_API_KEY_1=sk-or-v1-...
OPENROUTER_API_KEY_2=sk-or-v1-...
# ... numbered keys in priority order
```

Legacy forms remain supported:

```bash
OPENROUTER_API_KEY=sk-or-v1-...
# or comma-separated:
OPENROUTER_API_KEY=sk-or-v1-key1,sk-or-v1-key2
```

When an account-level `429`, `401`, or `402` occurs, SwarmRoute cools the failed key and tries the next configured OpenRouter key. If all keys are exhausted, the provider is cooled/disabled and the router fails over to another provider or model.

## Free model discovery

- SwarmRoute reads `/models` from OpenRouter and marks a model free when it has the `:free` suffix or all pricing fields are zero.
- Free models are discovered live; the lineup changes. At the last live check, 14 OpenRouter models were marked free.
- Live-tested example: `openrouter/nvidia/nemotron-3-ultra-550b-a55b:free`.

Use `GET /v1/models` on SwarmRoute (or `GET https://openrouter.ai/api/v1/models`) to see the current lineup.

## Notes

- Keep `SWARM_FREE_ONLY=true` so only free OpenRouter models are exposed/routed. Setting it to `false` can expose paid models.
- SwarmRoute logs a warning if a key does not start with `sk-or-`; check the key format if you see that warning.
- Provider secrets are redacted from logs and error responses.

## Official links

- [OpenRouter website](https://openrouter.ai)
- [API keys](https://openrouter.ai/settings/keys)
- [Credits](https://openrouter.ai/settings/credits)
- [Documentation](https://openrouter.ai/docs)
- [Rate limits](https://openrouter.ai/docs/api-reference/limits)
