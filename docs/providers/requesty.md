# Requesty

Requesty is an OpenAI-compatible routing gateway with a set of free models that work with zero balance and no credit card. Requesty does not use a `:free` suffix; SwarmRoute detects free models from live pricing metadata.

## At a glance

| Item | Value |
|---|---|
| Official site | [requesty.ai](https://requesty.ai) |
| Sign up | [app.requesty.ai/sign-up](https://app.requesty.ai/sign-up) |
| API key page | [app.requesty.ai/api-keys](https://app.requesty.ai/api-keys) |
| Dashboard | [app.requesty.ai](https://app.requesty.ai) |
| Free models library | [Model Library — Free models](https://app.requesty.ai/model-library?scope=all&free=1) |
| Official docs | [docs.requesty.ai](https://docs.requesty.ai) |
| Free models docs | [docs.requesty.ai/features/free-models](https://docs.requesty.ai/features/free-models) |
| API limits docs | [docs.requesty.ai/features/api-limits](https://docs.requesty.ai/features/api-limits) |
| Quickstart | [docs.requesty.ai/quickstart](https://docs.requesty.ai/quickstart) |
| API base URL | `https://router.requesty.ai/v1` |
| SwarmRoute env var | `REQUESTY_API_KEY` |
| SwarmRoute model namespace | `requesty/<model-id>` |

## Free-tier limits and reset time

| Organization | Requests per day | Requests per minute |
|---|---|---|
| New organizations | 200 RPD | 20 RPM |
| Paying organizations | 1,000 RPD | 60 RPM |

- Limits apply across **all free models combined** per organization.
- Paid models are not affected by free-model limits.
- **Reset:** Requesty states the daily limit **resets daily**. Its free-models documentation does not publish a fixed reset hour, so handle `429` responses and check the dashboard/response headers for the current window.
- Free models work with a zero balance and no payment method.

## Setup in SwarmRoute

```bash
SWARM_PROVIDERS=requesty
REQUESTY_API_KEY=...
```

Create the key at [app.requesty.ai/api-keys](https://app.requesty.ai/api-keys), paste it into `.env`, and keep `.env` at mode `600`.

## Verified free models

Requesty's official free-models page was last checked on December 17, 2026, and SwarmRoute verified these models live:

| Model ID | Context window | Vision | Tool calling |
|---|---|---|---|
| `google/gemma-4-31b-it` | 262,144 | Yes | Yes |
| `nvidia/nemotron-3-ultra-550b-a55b` | 1,048,576 | No | Yes |
| `nvidia/nemotron-3.5-lightning-30b-a3b` | 1,048,576 | No | Yes |
| `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning` | 131,072 | No | Yes |

Namespaced examples:

- `requesty/google/gemma-4-31b-it`
- `requesty/nvidia/nemotron-3-ultra-550b-a55b`
- `requesty/nvidia/nemotron-3.5-lightning-30b-a3b`
- `requesty/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning`

## How SwarmRoute detects free Requesty models

SwarmRoute reads `/models` and checks pricing fields:

- Model-level `input_price`, `cached_price`, and `output_price` (and any pricing rows) must all be zero.
- If no pricing fields are present, it falls back to explicit free flags or a `:free` suffix.
- If a model disappears or becomes paid, it is no longer exposed after refresh.

## Notes

- Requesty free models can have different data-retention/training policies than paid models. Check the Model Library or the `data_retention` and `data_used_for_training` fields in the models API before sending sensitive data.
- Pricing/model availability can change; Requesty says changes are announced in its changelog.
- A small `max_tokens` on reasoning-heavy Nemotron models can be consumed by internal reasoning, leaving empty visible `content`. Increase `max_tokens` or use `auto`.

## Official links

- [Requesty website](https://requesty.ai)
- [Sign up](https://app.requesty.ai/sign-up)
- [API keys](https://app.requesty.ai/api-keys)
- [Free models docs](https://docs.requesty.ai/features/free-models)
- [API limits docs](https://docs.requesty.ai/features/api-limits)
- [Requesty documentation](https://docs.requesty.ai)
