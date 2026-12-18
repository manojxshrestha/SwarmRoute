# Troubleshooting

## Startup fails with configuration errors

SwarmRoute validates settings at startup and fails fast with an actionable error.

| Error | Fix |
|---|---|
| `No OpenRouter API keys configured` | Add `OPENROUTER_API_KEY_1` (and optionally `OPENROUTER_API_KEY_2`, ...) or remove `openrouter` from `SWARM_PROVIDERS` |
| `No <provider> API key configured` | Add the key shown in the error message or remove that provider from `SWARM_PROVIDERS` |
| `No Cloudflare account ID configured` | Add `CLOUDFLARE_ACCOUNT_ID` or remove `cloudflare` from `SWARM_PROVIDERS` |
| `SWARM_MODE=pinned requires SWARM_PREFERRED_MODELS` | Set `SWARM_PREFERRED_MODELS` to comma-separated namespaced or raw model IDs |
| `SWARM_HOST=... exposes SwarmRoute beyond localhost` | Bind to `127.0.0.1` or set `SWARM_CLIENT_API_KEY` |
| `OPENROUTER_API_KEY_n does not start with 'sk-or-'` | Check you pasted the right key format; this is a warning, not fatal |

## `401 Invalid SwarmRoute API key`

- Make sure the request sends `Authorization: Bearer <SWARM_CLIENT_API_KEY>`.
- If `SWARM_CLIENT_API_KEY` is empty, remove the header (or fix the key visible in SwarmRoute logs/config).
- Do not confuse the local SwarmRoute client key with upstream provider keys such as `sk-or-...`, `gsk_...`, or `zb_live_...`.

## `402` errors

- **Provider auth/credits problem:** one or more enabled provider keys is invalid, expired, or out of credits. Check `/health` for `disabled: true` providers and check the server log (tokens are redacted).
- **OpenRouter negative balance:** OpenRouter can return `402` even for free models when the account balance is negative.
- **Fix:** replace the provider key, resolve billing, or temporarily remove the provider from `SWARM_PROVIDERS` and restart.

## `429` / all providers rate-limited

- Wait for the `Retry-After` header on the SwarmRoute response.
- Check `/health` for `cooldown_seconds_left`.
- Review each provider's reset time in the [Provider Guide](providers/README.md).
- Daily limits are usually per account/organization/project. Adding another key to the same account may not add quota; enable another provider or wait for reset.
- OpenRouter keys rotate automatically when multiple keys are configured. Other providers in SwarmRoute use a single key each.

## Free models are missing from `/v1/models`

- Confirm `SWARM_FREE_ONLY=true` — this is intentional.
- Confirm the provider is listed in `SWARM_PROVIDERS` and its key(s) are configured.
- Check `/health` for `available`, `disabled`, and `cached_models`. A provider with `cached_models: 0` may have failed discovery or may only offer paid/non-chat models.
- Model lineups change. Providers such as Requesty and Gemini remove or replace free models; SwarmRoute intersects live discovery with verified free models so removed models disappear.
- Increase discovery refresh or wait for `SWARM_MODEL_REFRESH_SECONDS`; restart if needed.

## `No models available` / `No compatible model`

- All models may be cooling down after recent failures or rate limits. Check `/health` and wait for cooldown.
- The request may require tools or a context length that no free model currently supports. Lower the context size or remove the tool requirement.
- Explicit model request: verify the exact namespaced ID from `/v1/models` (for example `groq/openai/gpt-oss-20b`, not a bare paid/unknown ID).

## Streaming stops or returns an SSE error

- SwarmRoute fails over before the first chunk only. If an upstream stream dies after output has started, it sends a terminal SSE error and closes the stream to avoid duplicate output.
- Check `SWARM_STREAM_IDLE_TIMEOUT_SECONDS` (default 90s) and `SWARM_REQUEST_TIMEOUT_SECONDS` (default 120s).
- Retry the request; the router will pick a healthy model.

## Tool calls are missing or fail

- Tool support differs by free model. `auto` prefers tool-capable models and skips incompatible ones when tools are required.
- Some models return tool calls only with enough `max_tokens`; increase it if the response is truncated or consumed by reasoning.
- Try an explicit tool-capable model from `/v1/models` or a different provider.

## Requesty model returns empty content

Some reasoning models (for example Nemotron variants) can spend a small `max_tokens` budget on internal reasoning before emitting visible content. Increase `max_tokens` or let `auto` select a non-reasoning model. This is not a provider outage.

## Gemini discovery/auth errors

Gemini's native metadata endpoint uses `x-goog-api-key`. Sending a conflicting default `Authorization: Bearer` header to that native endpoint can make discovery fail. SwarmRoute handles this internally, but check that `GEMINI_API_KEY` is valid and the Google AI Studio project has free-tier access enabled.

## Cloudflare Workers AI errors

- Verify both `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID`.
- The token needs Workers AI access (the official template grants Workers AI Read + Edit; custom tokens need equivalent permissions).
- Free allocation is 10,000 Neurons/day per account, resetting at 00:00 UTC.
- Some catalog models require Workers Paid; SwarmRoute filters those out using `require_workers_paid` and known dead models.

## Zabio free-tier limits

- Free plan allows 50 successful requests per UTC day (resets 00:00 UTC) and 20 RPM.
- Requests with more than 16,000 input tokens or explicit `max_tokens` above 2,000 can be rejected with `free_tier_limit`.
- SwarmRoute only exposes verified free-tier chat models and excludes `auto/*` virtual routes and non-serverless models.

## Keys and `.env` safety

- Check permissions: `stat -c '%a %n' .env` should show `600`.
- Confirm `.env` is ignored: `git check-ignore -v .env`.
- If a key was ever committed or printed, revoke it in the provider dashboard and create a new one.
- Never put provider keys in shell scripts, README files, screenshots, or logs.
