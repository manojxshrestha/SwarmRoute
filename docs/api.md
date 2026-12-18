# API Reference

SwarmRoute exposes an OpenAI-compatible API on `http://127.0.0.1:20180` by default.

Base URL: `http://127.0.0.1:20180/v1`

## Authentication

If `SWARM_CLIENT_API_KEY` is set in `.env`, send it as a bearer token:

```http
Authorization: Bearer <SWARM_CLIENT_API_KEY>
```

`/health` does not require auth and contains no account secrets. `/v1/models`, `/v1/chat/completions`, and `/v1/key` require the client key when configured. If `SWARM_CLIENT_API_KEY` is empty on localhost, those endpoints accept requests without auth.

## Endpoints

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/health` | No | Gateway status, mode, and per-provider availability/cooldown state |
| `GET` | `/v1/models` | Client key if configured | OpenAI-format model list (`auto`, `swarm`, and free namespaced models) |
| `POST` | `/v1/chat/completions` | Client key if configured | Chat completions, streaming SSE, and tool calling |
| `GET` | `/v1/key` | Client key if configured | Limited provider key/quota metadata; never returns raw provider keys |

### `GET /health`

```bash
curl http://127.0.0.1:20180/health
```

Example response shape:

```json
{
  "status": "ok",
  "mode": "auto",
  "providers": {
    "openrouter": {
      "available": true,
      "disabled": false,
      "cooldown_seconds_left": 0,
      "last_error_type": null,
      "cached_models": 14
    }
  }
}
```

### `GET /v1/models`

```bash
curl http://127.0.0.1:20180/v1/models \
  -H "Authorization: Bearer local-client-key"
```

Model IDs are namespaced by provider:

- `auto` — quality/reliability-ranked free-model routing with failover
- `swarm` — race top `SWARM_SWARM_SIZE` free models concurrently
- `openrouter/...` — e.g. `openrouter/nvidia/nemotron-3-ultra-550b-a55b:free`
- `requesty/...` — e.g. `requesty/nvidia/nemotron-3.5-lightning-30b-a3b`
- `vaaya/...` — e.g. `vaaya/openai/gpt-oss-20b:free`
- `groq/...` — e.g. `groq/openai/gpt-oss-20b`
- `gemini/...` — e.g. `gemini/gemini-2.5-flash-lite`
- `cloudflare/...` — e.g. `cloudflare/@cf/openai/gpt-oss-20b`
- `zabio/...` — e.g. `zabio/qwen3.5-9b`

With `SWARM_FREE_ONLY=true` (default), only free models are included. Discovery refreshes according to `SWARM_MODEL_REFRESH_SECONDS`; if discovery fails, SwarmRoute falls back to cached models.

### `POST /v1/chat/completions`

Basic non-streaming request using `auto`:

```bash
curl -s http://127.0.0.1:20180/v1/chat/completions \
  -H "Authorization: Bearer local-client-key" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "auto",
    "messages": [{"role": "user", "content": "Reply with exactly OK"}],
    "max_tokens": 64
  }'
```

Use an explicit provider model:

```bash
curl -s http://127.0.0.1:20180/v1/chat/completions \
  -H "Authorization: Bearer local-client-key" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "groq/openai/gpt-oss-20b",
    "messages": [{"role": "user", "content": "Reply with exactly OK"}],
    "max_tokens": 64
  }'
```

The response `model` field is the namespaced model ID that answered. Non-streaming responses include:

- `X-SwarmRoute-Model` — answering namespaced model ID
- `X-SwarmRoute-Latency-Ms` — upstream response latency

#### Streaming

Set `"stream": true`. SwarmRoute returns `text/event-stream` and relays SSE chunks:

```bash
curl -N http://127.0.0.1:20180/v1/chat/completions \
  -H "Authorization: Bearer local-client-key" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "auto",
    "messages": [{"role": "user", "content": "Count from 1 to 3"}],
    "stream": true
  }'
```

Streaming responses include `X-SwarmRoute-Model`. Failover happens before the first chunk is sent; once streaming starts, the response is not retried to avoid duplicate output. The stream closes after `SWARM_STREAM_IDLE_TIMEOUT_SECONDS` without an upstream chunk.

#### Tool calling

Pass standard OpenAI-style `tools`:

```bash
curl -s http://127.0.0.1:20180/v1/chat/completions \
  -H "Authorization: Bearer local-client-key" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "auto",
    "messages": [
      {"role": "user", "content": "What is the weather in Paris? Use get_weather."}
    ],
    "tools": [
      {
        "type": "function",
        "function": {
          "name": "get_weather",
          "description": "Get weather for a city",
          "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"]
          }
        }
      }
    ],
    "max_tokens": 128
  }'
```

If a model does not support tools, it is skipped when tools are required; the router attempts other compatible free models.

#### Reasoning/free-model note

Some free reasoning models consume the token budget for internal reasoning before producing visible content. If a response has empty `content`, retry with a larger `max_tokens` or let `auto` choose another model.

### `GET /v1/key`

Returns limited quota metadata from providers that support it (for example OpenRouter key usage/limits). Auth uses `SWARM_CLIENT_API_KEY` when set. Raw provider API keys are never returned.

```bash
curl http://127.0.0.1:20180/v1/key \
  -H "Authorization: Bearer local-client-key"
```

## Error responses

Errors use an OpenAI-compatible envelope:

```json
{
  "error": {
    "message": "All providers are rate-limited right now",
    "type": "rate_limit_error",
    "code": "no_models_available",
    "retry_after": 42
  }
}
```

Common statuses:

| Status | Meaning |
|---|---|
| `400` | Invalid request body or unsupported request parameter |
| `401` | Invalid/missing SwarmRoute client API key |
| `402` | Provider authentication or credit problem; or no models available because providers are disabled |
| `429` | All providers/models are cooling down due to rate limits; check `Retry-After` header |
| `502` | Upstream/all compatible models failed, or stream error after output started |
| `503` | No models available without a specific rate-limit wait |

When a response is rate-limited or cooling down, honor the `Retry-After` header. Provider error messages are sanitized before being returned or logged.

## Authentication example with OpenCode

`setup.sh` writes an OpenCode provider config pointing at:

```text
Base URL: http://127.0.0.1:20180/v1
API key:  <SWARM_CLIENT_API_KEY or local-client-key>
```

OpenCode talks only to SwarmRoute; it never receives upstream provider keys.
