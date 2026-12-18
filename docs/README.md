# SwarmRoute Documentation

SwarmRoute is a lightweight local OpenAI-compatible gateway for OpenCode. It discovers free models across enabled providers, ranks them, rotates API keys where supported, and fails over automatically when a model, provider, or key hits rate limits or errors.

> **Limits last verified:** 2026-12-18 against official provider documentation. Free tiers and reset times change frequently — always confirm in the provider dashboard and official docs before relying on a quota.

## Contents

- [Provider guide](providers/README.md) — official sites, API key pages, free-tier limits, reset times, API base URLs, and verified free models
  - [OpenRouter](providers/openrouter.md)
  - [Requesty](providers/requesty.md)
  - [Vaaya](providers/vaaya.md)
  - [Groq](providers/groq.md)
  - [Gemini](providers/gemini.md)
  - [Cloudflare Workers AI](providers/cloudflare.md)
  - [Zabio](providers/zabio.md)
- [Configuration](configuration.md) — environment variables, routing modes, free-only filtering, failover, and cooldowns
- [API reference](api.md) — endpoints, request examples, streaming, tools, and error responses
- [Troubleshooting](troubleshooting.md) — common errors and fixes

## Quick start

```bash
cp .env.example .env
chmod 600 .env
# Add provider keys to .env (never commit .env)
./setup.sh
```

SwarmRoute listens on `http://127.0.0.1:20180/v1` by default. Keep `SWARM_FREE_ONLY=true` to expose and route only free models.

## Provider and reset-time cheat sheet

| Provider | Official site | API key page | Free-tier reset | Snapshot of free limits |
|---|---|---|---|---|
| **OpenRouter** | [openrouter.ai](https://openrouter.ai) | [Settings → Keys](https://openrouter.ai/settings/keys) | **00:00 UTC daily** (UTC day) | 20 RPM; 50 RPD if under $10 credits purchased all time, 1,000 RPD at $10+ |
| **Requesty** | [requesty.ai](https://requesty.ai) | [app.requesty.ai/api-keys](https://app.requesty.ai/api-keys) | **Daily reset**; exact clock time is not published on Requesty's free-models page | New orgs: 200 RPD / 20 RPM · Paying orgs: 1,000 RPD / 60 RPM |
| **Vaaya** | [vaaya.ai](https://vaaya.ai) | [vaaya.ai/api-keys](https://vaaya.ai/api-keys) | **Midnight IST daily** (18:30 UTC) | 200,000 tokens/day and 30 RPM per account; free key requires a GitHub account at least 90 days old |
| **Groq** | [groq.com](https://groq.com) | [console.groq.com/keys](https://console.groq.com/keys) | **Per-minute/daily windows**; read `x-ratelimit-reset-requests` and `x-ratelimit-reset-tokens` headers | Example verified chat models: 10 RPM, 100 RPD, 8K TPM, 200K TPD on the Free plan |
| **Gemini** | [ai.google.dev](https://ai.google.dev) | [aistudio.google.com/apikey](https://aistudio.google.com/apikey) | **Midnight Pacific time daily** for RPD quotas | Limits vary by model and apply **per project, not per API key** |
| **Cloudflare Workers AI** | [cloudflare.com](https://www.cloudflare.com) | [API tokens](https://dash.cloudflare.com/profile/api-tokens) + [Account ID](https://developers.cloudflare.com/fundamentals/account/find-account-and-zone-ids/) | **00:00 UTC daily** | 10,000 Neurons/day free allocation; Text Generation rate limit 300 RPM |
| **Zabio** | [zabio.ai](https://zabio.ai) | [app.zabio.ai](https://app.zabio.ai) → API keys | **00:00 UTC daily** | Free plan: 50 successful requests/UTC day, 20 RPM; daily fair-use cost cap resets at 00:00 UTC |

## Free-only behavior

With `SWARM_FREE_ONLY=true` (the default):

- `/v1/models` returns only `auto`, `swarm`, and discovered **free, chat-capable** models.
- Routing never selects a non-free model for `auto`, `swarm`, or explicit requests.
- Paid-only, credit-blocked, audio/image/embedding/safety, and dead/non-chat models are filtered out.
- The new providers in this project only discover models that are free on their free tier; OpenRouter marks free models with the `:free` suffix or zero-price metadata.

See [Configuration](configuration.md) for the complete environment variable reference and routing behavior.

## Security notes

- `.env` is gitignored; keep it at mode `600` (`chmod 600 .env`).
- Never print or commit provider keys. Use `.env.example` as the template.
- Logs and error responses redact API tokens.
- `/health` is unauthenticated and exposes only provider availability/cooldown status, never keys or account secrets.
- Set `SWARM_CLIENT_API_KEY` to protect `/v1/models`, `/v1/chat/completions`, and `/v1/key`; it is required when binding beyond localhost.
