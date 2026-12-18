# Configuration

All settings come from environment variables or a local `.env` file. Copy `.env.example` to `.env`, restrict permissions, and never commit `.env`.

```bash
cp .env.example .env
chmod 600 .env
```

## Provider settings

| Variable | Description | Default / requirement |
|---|---|---|
| `SWARM_PROVIDERS` | Comma-separated list of enabled providers in priority order. Supported: `openrouter`, `requesty`, `vaaya`, `groq`, `gemini`, `cloudflare`, `zabio`. | `openrouter` |
| `OPENROUTER_API_KEY_1`, `OPENROUTER_API_KEY_2`, ... | OpenRouter keys in rotation priority order. The legacy single `OPENROUTER_API_KEY` (or comma-separated legacy value) is still supported. | Required if `openrouter` is enabled |
| `REQUESTY_API_KEY_1`, `REQUESTY_API_KEY_2`, ... | Requesty keys in rotation priority order. Legacy single `REQUESTY_API_KEY` is still supported. | Required if `requesty` is enabled |
| `VAAYA_API_KEY_1`, `VAAYA_API_KEY_2`, ... | Vaaya keys in rotation priority order. Legacy single `VAAYA_API_KEY` is still supported. | Required if `vaaya` is enabled |
| `GROQ_API_KEY_1`, `GROQ_API_KEY_2`, ... | Groq keys in rotation priority order. Legacy single `GROQ_API_KEY` is still supported. | Required if `groq` is enabled |
| `GEMINI_API_KEY_1`, `GEMINI_API_KEY_2`, ... | Google Gemini keys in rotation priority order. Legacy single `GEMINI_API_KEY` is still supported. | Required if `gemini` is enabled |
| `CLOUDFLARE_API_TOKEN_1`, `CLOUDFLARE_API_TOKEN_2`, ... | Cloudflare API tokens with Workers AI access in rotation priority order. Legacy single `CLOUDFLARE_API_TOKEN` is still supported. | Required if `cloudflare` is enabled |
| `CLOUDFLARE_ACCOUNT_ID` | Cloudflare account ID for the Workers AI endpoint. | Required if `cloudflare` is enabled |
| `ZABIO_API_KEY_1`, `ZABIO_API_KEY_2`, ... | Zabio keys in rotation priority order (`zb_live_...`). Legacy single `ZABIO_API_KEY` is still supported. | Required if `zabio` is enabled |

See the [Provider Guide](providers/README.md) for key creation pages, official documentation, free-tier limits, and reset times.

> **All 7 providers support multi-key rotation** via numbered environment variables (`PROVIDER_KEY_1`, `PROVIDER_KEY_2`, ...). When a key hits an account-level error (rate limit, auth, credits), SwarmRoute rotates to the next key immediately. No persistent cooldown is set — the failed key is skipped for the current rotation cycle only and becomes eligible again naturally as other keys are used.

## Server settings

| Variable | Description | Default |
|---|---|---|
| `SWARM_HOST` | Bind address. | `127.0.0.1` |
| `SWARM_PORT` | Listen port (1–65535). | `20180` |
| `SWARM_CLIENT_API_KEY` | Optional local client key required in `Authorization: Bearer ...` for `/v1/models`, `/v1/chat/completions`, and `/v1/key`. Required if `SWARM_HOST` is not localhost. | empty (auth off on localhost) |
| `SWARM_DB_PATH` | SQLite database path for stats and cooldown state. | `swarmroute.sqlite3` |
| `SWARM_LOG_LEVEL` | `DEBUG`, `INFO`, `WARNING`, or `ERROR`. | `INFO` |

> If `SWARM_HOST` is not a localhost address and `SWARM_CLIENT_API_KEY` is not set, startup validation fails. Logs and error responses redact provider tokens.

## Routing settings

| Variable | Description | Default |
|---|---|---|
| `SWARM_MODE` | Routing behavior: `auto`, `pinned`, or `swarm`. See [Routing modes](#routing-modes). | `auto` |
| `SWARM_PREFERRED_MODELS` | Comma-separated namespaced (or raw) model IDs used when `SWARM_MODE=pinned`. | empty |
| `SWARM_FREE_ONLY` | When `true`, only free models are exposed by `/v1/models` and selected by the router. Keep this enabled unless you intentionally accept paid OpenRouter models. | `true` |
| `SWARM_MAX_RETRIES` | Maximum failover attempts per request (1–20). | `5` |
| `SWARM_SWARM_SIZE` | Number of top-ranked models raced concurrently in swarm mode (1–6). | `3` |

### Routing modes

- **`auto`** (default): ranks eligible free models using reliability (40%), latency (15%), model-family quality score (35% max), free/tools/context bonuses, and provider priority tie-breaks. On errors it fails over to the next eligible model/provider.
- **`swarm`**: races the top `SWARM_SWARM_SIZE` eligible models concurrently and returns the first valid response.
- **Explicit model**: request a namespaced ID such as `groq/openai/gpt-oss-20b` or `requesty/nvidia/nemotron-3.5-lightning-30b-a3b`. The router keeps that exact model and only performs key rotation where supported.
- **`pinned`** (`SWARM_MODE=pinned` + `SWARM_PREFERRED_MODELS`): restricts `auto`/`swarm` to the configured preferred model list.

If `SWARM_MODE=swarm`, requests for `model: "auto"` also use swarm behavior.

### Free-only filtering

With `SWARM_FREE_ONLY=true`:

1. Providers discover live catalogs and mark free models.
2. Discovery drops paid, credit-blocked, dead, non-chat, audio, image, embedding, reranking, and safety/guard models.
3. `/v1/models` returns only `auto`, `swarm`, and available free models.
4. The router excludes non-free models from `auto`, `swarm`, and explicit selection.

The additional providers (Requesty, Vaaya, Groq, Gemini, Cloudflare, Zabio) only discover verified free models in their provider modules. OpenRouter discovery includes all models but marks which are free; `SWARM_FREE_ONLY=false` is not recommended because it can expose and route paid OpenRouter models.

## Cooldowns, refresh, and timeouts

| Variable | Description | Default |
|---|---|---|
| `SWARM_MODEL_COOLDOWN_SECONDS` | Cooldown for a model after a model-level error. | `60` |
| `SWARM_PROVIDER_COOLDOWN_SECONDS` | Cooldown for a provider/key after account-level/rate-limit errors. | `300` |
| `SWARM_MAX_COOLDOWN_SECONDS` | Hard ceiling applied to any cooldown, even when an upstream sends a longer `Retry-After`. | `3600` |
| `SWARM_MODEL_REFRESH_SECONDS` | How often model discovery is refreshed (minimum 30 seconds). | `3600` |
| `SWARM_REQUEST_TIMEOUT_SECONDS` | Upstream request timeout in seconds. | `120` |
| `SWARM_CONNECT_TIMEOUT_SECONDS` | Upstream connect timeout in seconds; must not exceed request timeout. | `10` |
| `SWARM_STREAM_IDLE_TIMEOUT_SECONDS` | Maximum gap between SSE chunks before the upstream stream is treated as dead. | `90` |

Cooldown state and model statistics are stored in SQLite (`SWARM_DB_PATH`) and persist across restarts. `Retry-After` values from providers are honored up to `SWARM_MAX_COOLDOWN_SECONDS`; when no `Retry-After` is present, the configured default cooldown is used.

## Failover and key rotation

| Error type | HTTP example | Scope | Action |
|---|---|---|---|
| `RATE_LIMIT_ACCOUNT` | 429 | Key/account | Cool the key until `Retry-After`/default cooldown, retry same model on the next key; when keys are exhausted, cool provider and fail over |
| `AUTH` | 401 | Key | Cool the key and rotate; disable provider if no usable key remains |
| `CREDITS` | 402 | Key | Cool the key and rotate; disable provider if no usable key remains |
| `RATE_LIMIT_MODEL` | 429 | Model | Cool the model and try a different model/provider |
| Provider-wide rate limit | 429/5xx | Provider | Cool provider and fail over |
| `CONTEXT_LENGTH` / `TOOLS_UNSUPPORTED` | 400 | Request/model | Try a different compatible model |

Provider-specific account-wide detection:

- **Gemini** free-tier limits are project-wide, so 429s cool the provider and fail over.
- **Cloudflare Workers AI** free allocation is account-wide, so rate-limit errors cool the provider.
- **Zabio** free-tier limits apply to the key/account, so rate limits cool the provider.

## Example `.env`

```bash
SWARM_PROVIDERS=openrouter,requesty,gemini,groq,cloudflare,vaaya,zabio

# OpenRouter (numbered keys, priority order)
OPENROUTER_API_KEY_1=sk-or-v1-replace-me
# OPENROUTER_API_KEY_2=sk-or-v1-replace-me

# Requesty (numbered keys)
REQUESTY_API_KEY_1=rqst_replace-me
# REQUESTY_API_KEY_2=rqst_replace-me

# Vaaya (numbered keys)
VAAYA_API_KEY_1=vaay_replace-me
# VAAYA_API_KEY_2=vaay_replace-me

# Groq (numbered keys)
GROQ_API_KEY_1=gsk_replace-me
# GROQ_API_KEY_2=gsk_replace-me

# Gemini (numbered keys)
GEMINI_API_KEY_1=replace-me
# GEMINI_API_KEY_2=replace-me

# Cloudflare Workers AI (numbered tokens)
CLOUDFLARE_API_TOKEN_1=replace-me
# CLOUDFLARE_API_TOKEN_2=replace-me
CLOUDFLARE_ACCOUNT_ID=replace-me

# Zabio (numbered keys)
ZABIO_API_KEY_1=zb_live_replace-me
# ZABIO_API_KEY_2=zb_live_replace-me

SWARM_HOST=127.0.0.1
SWARM_PORT=20180
SWARM_CLIENT_API_KEY=local-client-key
SWARM_MODE=auto
SWARM_FREE_ONLY=true
SWARM_DB_PATH=swarmroute.sqlite3
```

Do not use the placeholder values above in production; they are only structure examples. Keep the real `.env` file private (`chmod 600 .env`) and gitignored.

> **Legacy single-key format still works**: `OPENROUTER_API_KEY=key1,key2` (comma-separated) or single `REQUESTY_API_KEY=...` are still supported for backward compatibility.
