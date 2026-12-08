<h1 align="center">SwarmRoute</h1>

<h4 align="center">A lightweight local AI gateway for OpenCode with automatic OpenRouter multi-key rotation and intelligent model failover.</h4>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-009688" alt="FastAPI">
  <img src="https://img.shields.io/badge/OpenRouter-multi--key%20rotation-orange" alt="OpenRouter Multi-Key">
  <img src="https://img.shields.io/badge/OpenCode-compatible-6E56CF" alt="OpenCode">
  <img src="https://img.shields.io/badge/tests-94%20passing-brightgreen" alt="Tests">
  <img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT License">
</p>

<p align="center">
  <b>Stop coding interruptions.</b> SwarmRoute automatically rotates through your OpenRouter API keys and fails over between models so your OpenCode session never stops.
  <br><br>
  <code>auto</code> (smart routing + failover) · <code>swarm</code> (race top 3) · <code>explicit</code> (model-locked + key rotation)
  <br><br>
  <b>94 tests passing</b> · <b>100% typed</b> · <b>Zero external deps</b> · <b>Runs locally</b>
</p>

---

## Architecture & Model Selection

<p align="center">
  <img src="assets/provider.png" alt="Architecture" width="600">
  <br>
  <em>Architecture: OpenCode → SwarmRoute → OpenRouter (multi-key rotation)</em>
</p>

<p align="center">
  <img src="assets/models.png" alt="Model Selection" width="600">
  <br>
  <em>Model Selection: auto / swarm / explicit with key rotation</em>
</p>

---

## What is this?

**SwarmRoute** is a lightweight local AI gateway that sits between OpenCode and OpenRouter. It prevents your coding session from being interrupted when an individual OpenRouter model or API key hits rate limits, runs out of credits, or becomes unavailable.

```mermaid
flowchart LR
    subgraph Client
        OC[OpenCode\nClient]
    end
    
    subgraph Gateway
        SR[SwarmRoute\nlocalhost:20180]
        KB[(Key Pool\nPriority Order)]
        MS[(Model Stats\nSQLite)]
    end
    
    subgraph Provider
        OR[OpenRouter API\nmulti-key rotation]
    end

    OC <-- HTTP/SSE --> SR
    SR --> KB
    SR --> MS
    SR <-- HTTPS --> OR
    
    style SR fill:#e8f5e9,stroke:#2e7d32
    style KB fill:#fff3e0,stroke:#ef6c00
    style MS fill:#e3f2fd,stroke:#1565c0
    style OR fill:#fce4ec,stroke:#c2185b
```

**OpenCode never sees your OpenRouter keys.** It only talks to SwarmRoute with a simple local client key.

---

## Features

| Feature | Description |
|---------|-------------|
| **Multi-key rotation** | Automatically cycles through OpenRouter API keys on account-level errors |
| **Intelligent failover** | Model-level errors → try different model on same key · Account errors → rotate to next key |
| **Three routing modes** | `auto` (smart), `swarm` (race top 3), explicit model (locked + key rotation) |
| **OpenAI-compatible API** | Drop-in replacement at `http://127.0.0.1:20180/v1` |
| **Streaming + tools** | Full SSE streaming, function calling, multiple tool calls |
| **Persistent intelligence** | SQLite tracks model stats, key cooldowns, latency across restarts |
| **Zero-config OpenCode** | One-command setup generates `~/.config/opencode/opencode.json` |
| **94 tests, 100% typed** | pytest + mypy, zero external test dependencies |

---

## Quick Start

### 1. Clone & Install
```bash
git clone https://github.com/manojxshrestha/SwarmRoute.git
cd SwarmRoute
chmod +x setup.sh
./setup.sh
```

### 2. Add Your OpenRouter Keys
Edit `.env` with your keys (numbered format, priority order):
```bash
OPENROUTER_API_KEY_1=sk-or-v1-xxxxx
OPENROUTER_API_KEY_2=sk-or-v1-xxxxx
OPENROUTER_API_KEY_3=sk-or-v1-xxxxx
# ... up to 100 keys supported
```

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

## How Key Rotation Works

| Error Type | HTTP | Scope | SwarmRoute Action |
|------------|------|-------|-------------------|
| `RATE_LIMIT_ACCOUNT` | 429 (quota) | **Key** | Cool down key 5min → try **next key** |
| `AUTH` | 401 | **Key** | Cool down key 5min → try **next key** |
| `CREDITS` | 402 | **Key** | Cool down key 5min → try **next key** |
| `RATE_LIMIT_MODEL` | 429 (model) | **Model** | Cool down model → try **different model on same key** |
| `CONTEXT_LENGTH` / `TOOLS_UNSUPPORTED` | 400 | Request | Try **different model on same key** |

**With explicit model selection**: Only key rotation happens — model stays fixed.

---

## Model Selection Modes

| Mode | Behavior | Best For |
|------|----------|----------|
| `auto` (default) | Router picks best model by latency, success rate, free tier; fails over on any error | Daily coding |
| `swarm` | Races top 3 models concurrently, returns first valid response | Critical tasks, speed |
| Explicit model | Uses **that exact model** + key rotation only | When you need a specific model |

---

## Verified Working Models

| Model | Type | OpenRouter ID |
|-------|------|---------------|
| **Nemotron 3 Ultra** | Free | `nvidia/nemotron-3-ultra-550b-a55b:free` |
| **Qwen 2.5 Coder 32B** | Free | `qwen/qwen-2.5-coder-32b-instruct` |
| **DeepSeek V3** | Paid* | `deepseek/deepseek-chat` |
| **Gemini 2.5 Flash Lite** | Paid* | `google/gemini-2.5-flash-lite` |
| **Llama 3.1 70B** | Paid* | `meta-llama/llama-3.1-70b-instruct` |

*Paid models work because some of your keys have credits — SwarmRoute rotates through keys automatically.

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
| `OPENROUTER_API_KEY_1` ... `OPENROUTER_API_KEY_N` | OpenRouter keys (priority order) | **Required** |
| `SWARM_CLIENT_API_KEY` | Local client key for OpenCode | `local-client-key` |
| `SWARM_HOST` | Bind address | `127.0.0.1` |
| `SWARM_PORT` | Port | `20180` |
| `SWARM_MODE` | `auto`, `pinned`, `swarm` | `auto` |
| `SWARM_FREE_ONLY` | Only use free models | `true` |
| `SWARM_MAX_RETRIES` | Max failover attempts | `5` |
| `SWARM_SWARM_SIZE` | Models to race in swarm mode | `3` |
| `SWARM_MODEL_COOLDOWN_SECONDS` | Model-level cooldown | `60` |
| `SWARM_PROVIDER_COOLDOWN_SECONDS` | Key-level cooldown | `300` |
| `SWARM_DB_PATH` | SQLite database path | `swarmroute.sqlite3` |

---

## Security

- **OpenRouter keys never leave SwarmRoute** — stored in `.env`, never in code/git
- **OpenCode only sees local endpoint** + `local-client-key`
- **SQLite stores only usage stats** (latency, success counts, cooldowns) — no keys
- **Localhost-only by default** — external access requires `SWARM_CLIENT_API_KEY`

---

## Project Structure

```
SwarmRoute/
├── config.py              # Settings + multi-key loading
├── models.py              # Pydantic models (typed)
├── openrouter.py          # Compatibility shim
├── router.py              # Routing + failover + key rotation
├── storage.py             # SQLite persistence (stats, cooldowns)
├── swarmroute.py          # FastAPI app + endpoints
├── setup.sh               # One-command setup
├── requirements.txt       # FastAPI, httpx, pydantic, aiosqlite, pytest
├── providers/
│   ├── base.py            # Provider interface
│   └── openrouter.py      # OpenRouter implementation (multi-key)
├── tests/                 # 94 tests (pytest)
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
pytest tests/test_cross_provider_failover.py -v
pytest tests/test_api.py -v
```

**94 tests passing** — providers, router, failover, cross-provider, API.

---

## Development

```bash
# Create and activate virtual environment
python3 -m venv .venv
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt

# Run server manually
python swarmroute.py
```

---

## License

MIT — Use freely, modify, distribute.

---

## Contributing

1. Fork
2. Create feature branch
3. Add tests for new behavior
4. Ensure `pytest -q` and `mypy .` pass
5. PR

---

## Acknowledgments

- [OpenRouter](https://openrouter.ai) for the unified API
- [OpenCode](https://opencode.dev) for the excellent client
- [FastAPI](https://fastapi.tiangolo.com) for the framework

---

<p align="center">
  Made for developers who hate interrupted coding sessions.
  <br>
  <a href="https://github.com/manojxshrestha/SwarmRoute">GitHub</a> · <a href="https://github.com/manojxshrestha/SwarmRoute/issues">Issues</a>
</p>