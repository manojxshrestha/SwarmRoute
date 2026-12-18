<h1 align="center">SwarmRoute</h1>

<h4 align="center">A lightweight local AI gateway for OpenCode with automatic free-model routing, multi-provider failover and OpenRouter multi-key rotation.</h4>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-009688" alt="FastAPI">
  <img src="https://img.shields.io/badge/7%20free--tier%20providers-orange" alt="7 Free-Tier Providers">
  <img src="https://img.shields.io/badge/OpenCode-compatible-6E56CF" alt="OpenCode">
  <img src="https://img.shields.io/badge/tests-128%20passing-brightgreen" alt="Tests">
  <img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT License">
</p>

<p align="center">
  <b>Stop coding interruptions.</b> SwarmRoute automatically routes across free models on OpenRouter, Requesty, Gemini, Groq, Cloudflare Workers AI, Vaaya and Zabio, rotates OpenRouter API keys and fails over between models when rate limits or outages hit.
  <br><br>
  <code>auto</code> (quality + reliability routing + failover) · <code>swarm</code> (race top 3) · <code>explicit</code> (model-locked + key rotation)
  <br><br>
  <b>128 tests passing</b> · <b>100% typed</b> · <b>Zero external deps</b> · <b>Runs locally</b>
</p>

---

## Architecture & Model Selection

<p align="center">
  <img src="assets/provider.png" alt="OpenCode integration screenshot" width="600">
  <br>
  <em>OpenCode integration: select SwarmRoute as a provider</em>
</p>

<p align="center">
  <img src="assets/models.png" alt="OpenCode model picker screenshot" width="600">
  <br>
  <em>OpenCode model picker: older example screenshot; live models are discovered from configured providers</em>
</p>

---

## What is this?

**SwarmRoute** is a lightweight local AI gateway that sits between OpenCode and multiple free-tier model providers. It prevents your coding session from being interrupted when an individual model, provider or API key hits rate limits, runs out of credits, or becomes unavailable. Free-only filtering is enforced by default, so paid models are never exposed or selected.

```mermaid
flowchart LR
    subgraph Client["Client"]
        OC["OpenCode Client"]
    end

    subgraph Gateway["SwarmRoute · localhost:20180"]
        SR["Router<br/>free-only filter · quality/reliability ranking"]
        ORK[("OpenRouter Key Pool<br/>multi-key rotation")]
        MS[("SQLite Stats<br/>latency · success · cooldowns")]
    end

    subgraph Providers["Free-tier providers (verified free chat models)"]
        ORP["OpenRouter"]
        REQ["Requesty"]
        GEM["Gemini"]
        GRQ["Groq"]
        CF["Cloudflare Workers AI"]
        VAA["Vaaya"]
        ZAB["Zabio"]
    end

    OC <-->|"HTTP / SSE"| SR
    SR --> MS
    SR -->|OpenRouter| ORK
    ORK -->|HTTPS| ORP
    SR -->|HTTPS| REQ
    SR -->|HTTPS| GEM
    SR -->|HTTPS| GRQ
    SR -->|HTTPS| CF
    SR -->|HTTPS| VAA
    SR -->|HTTPS| ZAB

    style SR fill:#e8f5e9,stroke:#2e7d32
    style ORK fill:#fff3e0,stroke:#ef6c00
    style MS fill:#e3f2fd,stroke:#1565c0
```

**OpenCode never sees your provider API keys.** It only talks to SwarmRoute with a simple local client key.

---

## Features

| Feature | Description |
|---------|-------------|
| **Multi-key rotation** | Automatically cycles through OpenRouter API keys on account-level errors |
| **Multi-provider free routing** | Discovers and ranks working free models across 7 providers; dead/paid/non-chat models are filtered out |
| **Intelligent failover** | Model-level errors → try different model · Provider-level errors → cool down provider and continue with the next free model |
| **Three routing modes** | `auto` (quality + reliability ranking), `swarm` (race top 3), explicit model (locked + key rotation) |
| **Free-only by default** | `SWARM_FREE_ONLY=true` hides paid models from `/v1/models` and excludes them from routing |
| **OpenAI-compatible API** | Drop-in replacement at `http://127.0.0.1:20180/v1` |
| **Streaming + tools** | Full SSE streaming, function calling, multiple tool calls |
| **Persistent intelligence** | SQLite tracks model stats, key cooldowns, latency across restarts |
| **Zero-config OpenCode** | One-command setup generates `~/.config/opencode/opencode.json` |
| **128 tests, 100% typed** | pytest + mypy, zero external test dependencies |

---

## Documentation

Full documentation lives in [`docs/`](docs/README.md):

- **[Provider guide](docs/providers/README.md)** — official sites, API key pages, free-tier limits, reset times, and verified free models
- **[Configuration](docs/configuration.md)** — environment variables, routing modes, free-only behavior, failover, and cooldowns
- **[API reference](docs/api.md)** — endpoints, streaming, tools, and error responses
- **[Troubleshooting](docs/troubleshooting.md)** — common errors and fixes

---

## Quick Start

### 1. Clone & Install
```bash
git clone https://github.com/manojxshrestha/SwarmRoute.git
cd SwarmRoute
chmod +x setup.sh
./setup.sh
```

### 2. Add Provider Keys
Edit `.env` with your keys (numbered format for **all providers**, priority order):
```bash
# OpenRouter (up to 100 keys)
OPENROUTER_API_KEY_1=sk-or-v1-xxxxx
OPENROUTER_API_KEY_2=sk-or-v1-xxxxx
OPENROUTER_API_KEY_3=sk-or-v1-xxxxx

# Requesty
REQUESTY_API_KEY_1=rqst_...
REQUESTY_API_KEY_2=rqst_...

# Vaaya
VAAYA_API_KEY_1=vaay_...
VAAYA_API_KEY_2=vaay_...

# Groq
GROQ_API_KEY_1=gsk_...
GROQ_API_KEY_2=gsk_...

# Gemini
GEMINI_API_KEY_1=...
GEMINI_API_KEY_2=...

# Cloudflare Workers AI
CLOUDFLARE_API_TOKEN_1=...
CLOUDFLARE_API_TOKEN_2=...
CLOUDFLARE_ACCOUNT_ID=...

# Zabio
ZABIO_API_KEY_1=zb_...
ZABIO_API_KEY_2=zb_...

# Enable the providers you configured (order is priority order)
SWARM_PROVIDERS=openrouter,requesty,gemini,groq,cloudflare,vaaya,zabio
```
Keep `SWARM_FREE_ONLY=true` (the default) to expose and route only free models.

> **Legacy single-key format still works**: `OPENROUTER_API_KEY=key1,key2` (comma-separated) or single `REQUESTY_API_KEY=...` are still supported.

### 3. Run
```bash
./setup.sh
```
Starts SwarmRoute on `http://127.0.0.1:20180/v1` and generates OpenCode config.

### 4. Use OpenCode
```bash
opencode
# Select provider: SwarmRoute
# Choose model: auto / swarm / or specific model
```

---

## Development

For manual development without `setup.sh`:

```bash
# Create and activate virtual environment
python3 -m venv .venv
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt

# Run server manually
python -m core.swarmroute
# or
uvicorn core.swarmroute:app --host 127.0.0.1 --port 20180
```

---

## How Key Rotation Works

| Error Type | HTTP | Scope | SwarmRoute Action |
|------------|------|-------|-------------------|
| `RATE_LIMIT_ACCOUNT` | 429 (quota or free-tier per-min/day) | **Key** | Rotate to **next key immediately** (no persistent cooldown); failed key skipped for this cycle only |
| `AUTH` | 401 | **Key** | Rotate to **next key immediately** (no persistent cooldown); failed key skipped for this cycle only |
| `CREDITS` | 402 | **Key** | Rotate to **next key immediately** (no persistent cooldown); failed key skipped for this cycle only |
| `RATE_LIMIT_MODEL` | 429 (model) | **Model** | Cool down model → try **different model on same key** |
| `CONTEXT_LENGTH` / `TOOLS_UNSUPPORTED` | 400 | Request | Try **different model on same key** |

**No persistent key cooldowns**: When a key hits an account-level error, it's skipped for the current rotation cycle only. As other keys are used in subsequent requests, the failed key "naturally cools down" and becomes eligible again on the next full rotation — no manual cooldown timer needed.

**All 7 providers support multi-key rotation**: OpenRouter, Requesty, Vaaya, Groq, Gemini, Cloudflare, and Zabio all accept `PROVIDER_KEY_1`, `PROVIDER_KEY_2`, etc. in `.env`.

**With explicit model selection**: Only key rotation happens — model stays fixed.

---

## Model Selection Modes

| Mode | Behavior | Best For |
|------|----------|----------|
| `auto` (default) | Router picks best model by latency, success rate, free tier; fails over on any error | Daily coding |
| `swarm` | Races top 3 models concurrently, returns first valid response | Critical tasks, speed |
| Explicit model | Uses **that exact model** + key rotation only | When you need a specific model |

---

## Verified Free Models

SwarmRoute discovers live metadata and only exposes models that are free and chat-capable. Models verified working during setup include:

| Provider | Free Chat Models |
|----------|------------------|
| **OpenRouter** | Free models exposed with the `:free` suffix or zero-price metadata |
| **Requesty** | `nvidia/nemotron-3-ultra-550b-a55b`, `nvidia/nemotron-3.5-lightning-30b-a3b`, `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning`, `google/gemma-4-31b-it` |
| **Gemini** | `gemini-3.5-flash-lite`, `gemini-3-flash-preview`, `gemini-3.1-flash-lite`, `gemini-2.5-flash`, `gemini-2.5-flash-lite`, `gemini-flash-lite-latest` |
| **Groq** | `openai/gpt-oss-120b`, `openai/gpt-oss-20b`, `qwen/qwen3.8-27b`, `allam-2-7b` |
| **Cloudflare Workers AI** | Free-plan text-generation models from the account catalog (e.g. `@cf/openai/gpt-oss-120b`, `@cf/qwen/qwen3.8-27b`, `@cf/zai-org/glm-4.7-flash`) |
| **Vaaya** | `vaaya/free`, `openai/gpt-oss-120b:free`, `deepseek/deepseek-v4-flash:free`, `google/gemma-4-26b-a4b-it:free`, `openai/gpt-oss-20b:free` |
| **Zabio** | `deepseek-flash@together`, `mistral-small-2603`, `qwen3.5-9b` |

Dead, credit-blocked, paid-only, audio/image/safety and non-chat models are filtered out automatically. `auto` ranks the remaining free models using reliability, latency and a model-family quality score.

---

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/health` | Health + per-key cooldown status |
| `GET` | `/v1/models` | OpenAI-format model list (`auto`, `swarm`, + all models) |
| `POST` | `/v1/chat/completions` | Chat completions (streaming + non-streaming, tools) |
| `GET` | `/v1/key` | Key usage/limits (requires client auth) |

---

## Configuration

### Environment Variables (`.env`)

| Variable | Description | Default |
|----------|-------------|---------|
| `SWARM_PROVIDERS` | Comma-separated enabled providers, in priority order | `openrouter` |
| `OPENROUTER_API_KEY_1` ... `OPENROUTER_API_KEY_N` | OpenRouter keys (priority order) | Required if OpenRouter enabled |
| `REQUESTY_API_KEY_1` ... `REQUESTY_API_KEY_N` | Requesty keys (priority order) | Required if Requesty enabled |
| `VAAYA_API_KEY_1` ... `VAAYA_API_KEY_N` | Vaaya keys (priority order) | Required if Vaaya enabled |
| `GROQ_API_KEY_1` ... `GROQ_API_KEY_N` | Groq keys (priority order) | Required if Groq enabled |
| `GEMINI_API_KEY_1` ... `GEMINI_API_KEY_N` | Gemini keys (priority order) | Required if Gemini enabled |
| `CLOUDFLARE_API_TOKEN_1` ... `CLOUDFLARE_API_TOKEN_N` | Cloudflare API tokens (priority order) | Required if Cloudflare enabled |
| `CLOUDFLARE_ACCOUNT_ID` | Cloudflare account ID | Required if Cloudflare enabled |
| `ZABIO_API_KEY_1` ... `ZABIO_API_KEY_N` | Zabio keys (priority order) | Required if Zabio enabled |
| `SWARM_CLIENT_API_KEY` | Local client key for OpenCode | `local-client-key` |
| `SWARM_HOST` | Bind address | `127.0.0.1` |
| `SWARM_PORT` | Port | `20180` |
| `SWARM_MODE` | `auto`, `pinned`, `swarm` | `auto` |
| `SWARM_FREE_ONLY` | Only expose and use free models | `true` |
| `SWARM_MAX_RETRIES` | Max failover attempts | `5` |
| `SWARM_SWARM_SIZE` | Models to race in swarm mode | `3` |
| `SWARM_MODEL_COOLDOWN_SECONDS` | Model-level cooldown | `60` |
| `SWARM_PROVIDER_COOLDOWN_SECONDS` | Provider/key-level cooldown | `300` |
| `SWARM_DB_PATH` | SQLite database path | `swarmroute.sqlite3` |

---

## Security

- **All provider keys never leave SwarmRoute** — stored in `.env`, never in code/git
- **OpenCode only sees local endpoint** + `local-client-key`
- **SQLite stores only usage stats** (latency, success counts, cooldowns) — no keys
- **Localhost-only by default** — external access requires `SWARM_CLIENT_API_KEY`
- **Error messages and logs are redacted** — API key patterns are stripped

---

## Project Structure

```
SwarmRoute/
├── core/
│   ├── __init__.py
│   ├── config.py          # Settings + multi-key loading
│   ├── models.py          # Pydantic models (typed)
│   ├── openrouter.py      # Compatibility shim
│   ├── router.py          # Routing + failover + key rotation
│   ├── storage.py         # SQLite persistence (stats, cooldowns)
│   └── swarmroute.py      # FastAPI app + endpoints
├── setup.sh               # One-command setup
├── requirements.txt       # FastAPI, httpx, pydantic, aiosqlite, pytest
├── providers/
│   ├── base.py            # Provider interface
│   ├── openai_compatible.py # Shared OpenAI-compatible HTTP/streaming/errors
│   ├── openrouter.py      # OpenRouter implementation (multi-key)
│   ├── requesty.py        # Requesty free models
│   ├── vaaya.py           # Vaaya free models
│   ├── groq.py            # Groq free models
│   ├── gemini.py          # Gemini free models
│   ├── cloudflare.py      # Cloudflare Workers AI free models
│   └── zabio.py           # Zabio free models
├── tests/                 # 128 tests (pytest)
├── docs/                  # Provider sites, reset times, config, API, troubleshooting
│   ├── README.md          # Documentation index
│   ├── providers/         # Per-provider guides + comparison tables
│   ├── configuration.md
│   ├── api.md
│   └── troubleshooting.md
├── assets/                # Architecture & model selection images
├── .env.example           # Template
├── .gitignore
└── .env                   # Your keys (gitignored)
```

---

## Testing

```bash
# Run all tests
pytest -q

# Run specific suite
pytest tests/test_providers.py -v
pytest tests/test_router.py -v
pytest tests/test_failover.py -v
pytest tests/test_key_rotation.py -v
pytest tests/test_cross_provider_failover.py -v
pytest tests/test_api.py -v
```

**128 tests passing** — providers, router, failover, key rotation, cross-provider, API.

---

## Development

```bash
# Create and activate virtual environment
python3 -m venv .venv
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt

# Run server manually
python -m core.swarmroute
# or
uvicorn core.swarmroute:app --host 127.0.0.1 --port 20180
```

---

## Acknowledgments

- [OpenRouter](https://openrouter.ai), [Requesty](https://requesty.ai), [Google Gemini](https://ai.google.dev), [Groq](https://groq.com), [Cloudflare Workers AI](https://developers.cloudflare.com/workers-ai/), [Vaaya](https://vaaya.ai) and [Zabio](https://zabio.ai) for the free-tier APIs
- [OpenCode](https://opencode.dev) for the excellent client
- [FastAPI](https://fastapi.tiangolo.com) for the framework

---

<p align="center">
  Made for developers who hate interrupted coding sessions.
  <br>
  <a href="https://github.com/manojxshrestha/SwarmRoute">GitHub</a> · <a href="https://github.com/manojxshrestha/SwarmRoute/issues">Issues</a>
</p>