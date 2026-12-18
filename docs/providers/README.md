# Provider Guide

SwarmRoute can route across **7 free-tier providers**: OpenRouter, Requesty, Vaaya, Groq, Gemini, Cloudflare Workers AI, and Zabio.

> **Last verified:** 2026-12-18. Provider free tiers and reset schedules change; verify current quotas on the linked official pages and in your dashboard.

## Where to get API keys and connect

| Provider | Official site | API key / dashboard | API base URL | SwarmRoute environment variables | Full docs |
|---|---|---|---|---|---|
| **OpenRouter** | [openrouter.ai](https://openrouter.ai) | [Keys](https://openrouter.ai/settings/keys) · [Credits](https://openrouter.ai/settings/credits) | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY_1`, `_2`, ... (legacy `OPENROUTER_API_KEY` supported) | [openrouter.md](openrouter.md) |
| **Requesty** | [requesty.ai](https://requesty.ai) | [API keys](https://app.requesty.ai/api-keys) · [Sign up](https://app.requesty.ai/sign-up) | `https://router.requesty.ai/v1` | `REQUESTY_API_KEY_1`, `_2`, ... (legacy `REQUESTY_API_KEY` supported) | [requesty.md](requesty.md) |
| **Vaaya** | [vaaya.ai](https://vaaya.ai) | [API keys](https://vaaya.ai/api-keys) · [Free LLM API](https://vaaya.ai/free-llm-api) | `https://vaaya.ai/api/llm/v1` | `VAAYA_API_KEY_1`, `_2`, ... (legacy `VAAYA_API_KEY` supported) | [vaaya.md](vaaya.md) |
| **Groq** | [groq.com](https://groq.com) | [Groq Console keys](https://console.groq.com/keys) | `https://api.groq.com/openai/v1` | `GROQ_API_KEY_1`, `_2`, ... (legacy `GROQ_API_KEY` supported) | [groq.md](groq.md) |
| **Gemini** | [ai.google.dev](https://ai.google.dev) | [Google AI Studio API key](https://aistudio.google.com/apikey) | `https://generativelanguage.googleapis.com/v1beta/openai` (SwarmRoute also uses native `/v1beta/models` discovery) | `GEMINI_API_KEY_1`, `_2`, ... (legacy `GEMINI_API_KEY` supported) | [gemini.md](gemini.md) |
| **Cloudflare Workers AI** | [cloudflare.com](https://www.cloudflare.com) | [Workers AI dashboard](https://dash.cloudflare.com/?to=/:account/ai/workers-ai) · [API tokens](https://dash.cloudflare.com/profile/api-tokens) | `https://api.cloudflare.com/client/v4/accounts/<ACCOUNT_ID>/ai/v1` | `CLOUDFLARE_API_TOKEN_1`, `_2`, ... + `CLOUDFLARE_ACCOUNT_ID` (legacy `CLOUDFLARE_API_TOKEN` supported) | [cloudflare.md](cloudflare.md) |
| **Zabio** | [zabio.ai](https://zabio.ai) | [app.zabio.ai](https://app.zabio.ai) → API keys · [Quickstart](https://zabio.ai/docs/core/quickstart) | `https://api.zabio.ai/v1` | `ZABIO_API_KEY_1`, `_2`, ... (legacy `ZABIO_API_KEY` supported) | [zabio.md](zabio.md) |

## Free-tier limits and reset times

| Provider | Free-tier limits (snapshot) | Daily reset / how to check | Notes |
|---|---|---|---|
| **OpenRouter** | **20 RPM** always for `:free` variants. **50 RPD** if you have purchased less than $10 in credits (all time); **1,000 RPD** once you have purchased at least $10. | **00:00 UTC daily** — OpenRouter reports free-model counts per UTC day. Check `free_model_daily_requests` in the dashboard or `GET /api/v1/key`. | Limits are account/org-level, not magically multiplied by extra keys on the same account. A negative balance can also cause `402` errors. |
| **Requesty** | New organizations: **200 RPD / 20 RPM**. Paying organizations: **1,000 RPD / 60 RPM**. Limits apply across all free models combined. | **Resets daily.** Requesty's free-models document does not publish a fixed reset hour; handle `429` and inspect response headers/dashboard. | Free models work with a zero balance and no card. Requesty has no `:free` suffix; SwarmRoute detects free models via zero pricing metadata. |
| **Vaaya** | **200,000 tokens/day** and **30 RPM per account**, across free models. One free key per GitHub account older than 90 days. No card needed. | **Midnight IST daily** (18:30 UTC). | Vaaya notes free access is "while we can afford it" and may change with email notice. Prompts are not used to train models per Vaaya. |
| **Groq** | Free plan limits vary by model. Official table currently lists **10 RPM / 100 RPD / 8K TPM / 200K TPD** for `openai/gpt-oss-120b`, `openai/gpt-oss-20b`, and `qwen/qwen3.8-27b`. | **Per-minute/daily windows.** Official docs direct you to response headers: `x-ratelimit-reset-requests` (RPD), `x-ratelimit-reset-tokens` (TPM), and `retry-after` on `429`. No single fixed clock time is published. | Limits apply at the **organization** level. Audio/TTS/guard models are filtered out by SwarmRoute. |
| **Gemini** | Limits vary by model. Measured in RPM, TPM, and RPD. Applied **per project**, not per API key. | **RPD quotas reset at midnight Pacific time** (07:00 or 08:00 UTC depending on daylight saving). | Because limits are per project, multiple keys in the same Google Cloud project share quota. SwarmRoute uses native Gemini discovery with `x-goog-api-key` only. |
| **Cloudflare Workers AI** | **10,000 Neurons/day** free allocation per account. Text Generation: **300 RPM** by task type. Some models require Workers Paid. | **00:00 UTC daily.** All Workers AI limits reset daily at 00:00 UTC per Cloudflare's pricing page. | SwarmRoute filters out `require_workers_paid`, decision/safety models, and known dead models. |
| **Zabio** | Free plan: **50 successful requests per UTC day**, **20 RPM**, daily fair-use cost limit. Free plan rejects requests over **16,000 input tokens** or with explicit `max_tokens` above **2,000**. | **00:00 UTC daily** for requests/day and daily cost. `Retry-After` on free-tier `429` counts down to 00:00 UTC. | Zabio is in beta; limits can change. SwarmRoute only exposes verified `free_tier: true` chat models. |

> **Important:** Daily limits are usually enforced per account, organization, or project — not per API key. Adding another key to the same account may not add quota. SwarmRoute still rotates keys when configured, and fails over to another provider/model when a key or account is rate-limited.

## Verified free chat models

SwarmRoute discovers live catalogs and intersects them with curated/verified free chat models so removed or paid-only models disappear automatically. At the last live check, SwarmRoute ranked **50 free models** across the 7 providers.

| Provider | Verified free chat models |
|---|---|
| **OpenRouter** | Free models are discovered dynamically (`:free` suffix or zero-price metadata); 14 were available at the last live check. Example live-tested model: `nvidia/nemotron-3-ultra-550b-a55b:free`. |
| **Requesty** | `google/gemma-4-31b-it`, `nvidia/nemotron-3-ultra-550b-a55b`, `nvidia/nemotron-3.5-lightning-30b-a3b`, `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning` |
| **Vaaya** | `vaaya/free`, `openai/gpt-oss-120b:free`, `deepseek/deepseek-v4-flash:free`, `google/gemma-4-26b-a4b-it:free`, `openai/gpt-oss-20b:free` |
| **Groq** | `openai/gpt-oss-120b`, `openai/gpt-oss-20b`, `qwen/qwen3.8-27b`, `allam-2-7b` |
| **Gemini** | `gemini-2.5-flash`, `gemini-2.5-flash-lite`, `gemini-flash-lite-latest`, `gemini-3-flash-preview`, `gemini-3.1-flash-lite-preview`, `gemini-3.1-flash-lite`, `gemini-3.5-flash-lite` |
| **Cloudflare Workers AI** | 13 free-plan Text Generation models discovered (examples: `@cf/openai/gpt-oss-120b`, `@cf/qwen/qwen3.8-27b`, `@cf/zai-org/glm-4.7-flash`). Paid-only, decision/safety, and dead models are filtered out. |
| **Zabio** | `deepseek-flash@together`, `mistral-small-2603`, `qwen3.5-9b` |

A **namespaced** model ID is what SwarmRoute exposes and accepts. For example:

- `requesty/nvidia/nemotron-3.5-lightning-30b-a3b`
- `groq/openai/gpt-oss-20b`
- `gemini/gemini-2.5-flash-lite`
- `cloudflare/@cf/openai/gpt-oss-20b`
- `vaaya/openai/gpt-oss-20b:free`
- `zabio/qwen3.5-9b`

Use `GET /v1/models` to get the current live list for your configured keys.

## Enable providers in `.env`

```bash
SWARM_PROVIDERS=openrouter,requesty,gemini,groq,cloudflare,vaaya,zabio

# Only configure the providers you actually use.
# All providers support numbered keys (PROVIDER_KEY_1, _2, ...) for multi-key rotation.
OPENROUTER_API_KEY_1=sk-or-v1-...
# OPENROUTER_API_KEY_2=sk-or-v1-...

REQUESTY_API_KEY_1=rqst_...
# REQUESTY_API_KEY_2=rqst_...

VAAYA_API_KEY_1=vaay_...
# VAAYA_API_KEY_2=vaay_...

GROQ_API_KEY_1=gsk_...
# GROQ_API_KEY_2=gsk_...

GEMINI_API_KEY_1=...
# GEMINI_API_KEY_2=...

CLOUDFLARE_API_TOKEN_1=...
# CLOUDFLARE_API_TOKEN_2=...
CLOUDFLARE_ACCOUNT_ID=...

ZABIO_API_KEY_1=zb_live_...
# ZABIO_API_KEY_2=zb_live_...
```

Notes:

- `SWARM_PROVIDERS` is also the priority order used for discovery and deterministic tie-breaks.
- Every provider listed in `SWARM_PROVIDERS` must have its required key(s) configured, or startup validation fails with a clear message.
- Cloudflare additionally requires `CLOUDFLARE_ACCOUNT_ID`.
- Keep `SWARM_FREE_ONLY=true` to enforce free-only exposure and routing.
- Never commit `.env`; keep it at mode `600`.
- **Legacy single-key format still works**: `OPENROUTER_API_KEY=key1,key2` (comma-separated) or single `REQUESTY_API_KEY=...` are still supported for backward compatibility.

## Provider API key rotation and failover

| Error type | Typical HTTP status | SwarmRoute behavior |
|---|---|---|
| Account-level rate limit (`RATE_LIMIT_ACCOUNT`) | 429 | **Rotate to next key immediately** (no persistent cooldown); failed key skipped for this cycle only. If all keys exhausted, cool provider and fail over. |
| Authentication (`AUTH`) | 401 | **Rotate to next key immediately** (no persistent cooldown); failed key skipped for this cycle only. Disable provider if no usable key remains. |
| Credits/balance (`CREDITS`) | 402 | **Rotate to next key immediately** (no persistent cooldown); failed key skipped for this cycle only. Disable provider if all keys fail. |
| Model-level rate limit (`RATE_LIMIT_MODEL`) | 429 | Cool the model and try a different eligible model. |
| Provider-wide rate limit | 429/5xx | Cool the provider using `Retry-After` or the configured provider cooldown and continue with the next provider/model. |
| Context length or unsupported tools | 400 | Try a different compatible model; tool requirements are enforced for subsequent attempts. |

**All 7 providers support multi-key rotation** via numbered environment variables (`PROVIDER_KEY_1`, `PROVIDER_KEY_2`, ...). When a key hits an account-level error, SwarmRoute rotates to the next key immediately with no persistent cooldown — the failed key is skipped for the current rotation cycle only and becomes eligible again naturally as other keys are used in subsequent requests.

## Free-model data policies

Free models may have different data-retention and training policies than paid models. Before sending sensitive code or data, review each provider's terms and model metadata (for example, Requesty's Model Library exposes `data_retention` and `data_used_for_training` fields, and Vaaya documents its free-model policy on its Free LLM API page). SwarmRoute's free-only filtering is about cost, not data privacy.
