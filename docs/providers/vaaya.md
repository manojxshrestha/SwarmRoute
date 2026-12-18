# Vaaya

Vaaya provides an OpenAI-compatible LLM endpoint with a free tier for a small set of open models. Free models are exposed by Vaaya with a `:free` suffix plus a virtual `vaaya/free` route.

## At a glance

| Item | Value |
|---|---|
| Official site | [vaaya.ai](https://vaaya.ai) |
| Free LLM API page | [vaaya.ai/free-llm-api](https://vaaya.ai/free-llm-api) |
| API key page | [vaaya.ai/api-keys](https://vaaya.ai/api-keys) (redirects to sign-in/sign-up) |
| Authentication docs | [vaaya.ai/docs/reference/authentication](https://vaaya.ai/docs/reference/authentication) |
| LLM reference | [vaaya.ai/docs/reference/llm](https://vaaya.ai/docs/reference/llm) |
| Developer console | [vaaya.ai/developer-console](https://vaaya.ai/developer-console) |
| API base URL | `https://vaaya.ai/api/llm/v1` |
| SwarmRoute env var | `VAAYA_API_KEY` |
| SwarmRoute model namespace | `vaaya/<model-id>` |

## Free-tier limits and reset time

- **Daily allowance:** 200,000 tokens/day and **30 requests/minute per account** across free models.
- **Reset time:** **midnight IST** (India Standard Time, UTC+5:30) = **18:30 UTC** daily.
- **Account requirement:** one free key per GitHub account; the GitHub account must be at least **90 days old**. No credit card is needed.
- Vaaya notes that free access is "free while we can afford it"; if limits change, Vaaya says it will email users first.
- The free tier also includes limited speech/transcription allowances, but SwarmRoute filters audio/speech models out and only routes chat models.

## Setup in SwarmRoute

```bash
SWARM_PROVIDERS=vaaya
VAAYA_API_KEY=vaaya_sk_...
```

Sign in with GitHub, create/copy a key from [vaaya.ai/api-keys](https://vaaya.ai/api-keys), and keep it in `.env` only.

## Verified free models

SwarmRoute verified these chat models live on the supplied key:

| Model ID | Notes |
|---|---|
| `vaaya/free` | Virtual route; defaults to GPT-OSS 120B |
| `openai/gpt-oss-120b:free` | OpenAI open-weight reasoning model |
| `deepseek/deepseek-v4-flash:free` | Long-document/coding model |
| `google/gemma-4-26b-a4b-it:free` | Gemma 4 model |
| `openai/gpt-oss-20b:free` | Smaller GPT-OSS model |

Namespaced examples:

- `vaaya/vaaya/free`
- `vaaya/openai/gpt-oss-20b:free`
- `vaaya/deepseek/deepseek-v4-flash:free`

## How SwarmRoute filters Vaaya models

- Keeps `vaaya/free` and model IDs ending in `:free`.
- Excludes `openrouter/free` (returned `402 paid_credit_required` on the supplied key).
- Excludes non-chat models by name markers such as audio, whisper, speech, TTS, embedding, image, video, rerank, moderation, and guard.
- Only live-discovered models are exposed, so removed models disappear automatically.

## Notes

- Vaaya documents that prompts are not used to train models for its free offering; review the free LLM API page for current terms.
- 429 errors are treated as provider-wide because the free allowance is per account; SwarmRoute cools the provider and fails over to another provider.

## Official links

- [Vaaya website](https://vaaya.ai)
- [Free LLM API](https://vaaya.ai/free-llm-api)
- [API keys](https://vaaya.ai/api-keys)
- [Authentication docs](https://vaaya.ai/docs/reference/authentication)
- [LLM API reference](https://vaaya.ai/docs/reference/llm)
