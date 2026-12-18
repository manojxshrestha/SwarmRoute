# Groq

Groq provides an OpenAI-compatible API with a free plan for selected chat models. SwarmRoute exposes only chat-capable free models and filters out audio, TTS, guard, and safeguard models.

## At a glance

| Item | Value |
|---|---|
| Official site | [groq.com](https://groq.com) |
| Groq Console | [console.groq.com](https://console.groq.com) |
| API key page | [console.groq.com/keys](https://console.groq.com/keys) |
| Official docs | [console.groq.com/docs](https://console.groq.com/docs) |
| Rate-limit docs | [console.groq.com/docs/rate-limits](https://console.groq.com/docs/rate-limits) |
| API base URL | `https://api.groq.com/openai/v1` |
| SwarmRoute env var | `GROQ_API_KEY` |
| SwarmRoute model namespace | `groq/<model-id>` |

## Free-tier limits and reset time

Groq's official rate-limit page lists Free Plan limits per model. The current table includes:

| Model | RPM | RPD | TPM | TPD |
|---|---|---|---|---|
| `openai/gpt-oss-120b` | 10 | 100 | 8K | 200K |
| `openai/gpt-oss-20b` | 10 | 100 | 8K | 200K |
| `qwen/qwen3.8-27b` | 10 | 100 | 8K | 200K |

- Groq rate limits apply at the **organization** level, not per user.
- Other models (audio, prompt-guard, safeguard) have different limits and are filtered out by SwarmRoute.
- Limits can vary; view exact limits for your organization at [console.groq.com/settings/limits](https://console.groq.com/settings/limits).

### Reset time / how to check

Groq's docs do not publish a single fixed clock time for every limit. Instead, responses include headers:

| Header | Meaning |
|---|---|
| `x-ratelimit-limit-requests` | Requests per day (RPD) limit |
| `x-ratelimit-remaining-requests` | Requests left today |
| `x-ratelimit-reset-requests` | Time until the RPD window resets |
| `x-ratelimit-limit-tokens` | Tokens per minute (TPM) limit |
| `x-ratelimit-remaining-tokens` | Tokens left this minute |
| `x-ratelimit-reset-tokens` | Time until the TPM bucket refills |
| `retry-after` | Seconds to wait after a `429` |

SwarmRoute honors `Retry-After` when Groq returns a rate-limit error and cools down the model/provider accordingly.

## Setup in SwarmRoute

```bash
SWARM_PROVIDERS=groq
GROQ_API_KEY=gsk_...
```

Create the key at [console.groq.com/keys](https://console.groq.com/keys). Keep it in `.env` only.

## Verified free chat models

| Model ID | Live-tested |
|---|---|
| `openai/gpt-oss-120b` | Yes |
| `openai/gpt-oss-20b` | Yes |
| `qwen/qwen3.8-27b` | Yes |
| `allam-2-7b` | Yes |

Namespaced examples:

- `groq/openai/gpt-oss-120b`
- `groq/openai/gpt-oss-20b`
- `groq/qwen/qwen3.8-27b`
- `groq/allam-2-7b`

## Notes

- Filtered out: Whisper transcription, Orpheus TTS, prompt-guard models, safeguard models, and other non-chat/audio models.
- `allam-2-7b` was discovered live and verified working; check the Groq console limits page for its current free-tier limit.
- Groq model availability and free-tier limits can change; SwarmRoute refreshes discovery periodically (`SWARM_MODEL_REFRESH_SECONDS`).

## Official links

- [Groq website](https://groq.com)
- [Groq Console](https://console.groq.com)
- [API keys](https://console.groq.com/keys)
- [Rate-limit docs](https://console.groq.com/docs/rate-limits)
- [Groq documentation](https://console.groq.com/docs)
