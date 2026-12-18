#!/usr/bin/env bash
# SwarmRoute + OpenCode Auto-Setup Script
# Run: chmod +x setup.sh && ./setup.sh

set -euo pipefail

SWARM_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SWARM_DIR"
OPENCODE_CONFIG_DIR="$HOME/.config/opencode"
OPENCODE_CONFIG="$OPENCODE_CONFIG_DIR/opencode.json"

# Colors
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

log() { echo -e "${GREEN}[+]${NC} $*"; }
warn() { echo -e "${YELLOW}[!]${NC} $*"; }
err() { echo -e "${RED}[x]${NC} $*"; }

# 1. Kill any existing SwarmRoute process
log "Stopping any existing SwarmRoute..."
pkill -f "core.swarmroute" 2>/dev/null || true
pkill -f "swarmroute.py" 2>/dev/null || true
fuser -k 20180/tcp 2>/dev/null || true
sleep 1

# 2. Check Python version
log "Checking Python..."
PYTHON_BIN=$(command -v python3.12 || command -v python3.13 || command -v python3.14 || command -v python3)
if [[ -z "$PYTHON_BIN" ]]; then
    err "Python 3.12+ required. Install it first."
    exit 1
fi

# 3. Create or repair virtual environment
if [[ ! -f "$SWARM_DIR/.venv/bin/activate" ]]; then
    log "Creating virtual environment..."

    rm -rf "$SWARM_DIR/.venv"

    "$PYTHON_BIN" -m venv "$SWARM_DIR/.venv"

    if [[ ! -f "$SWARM_DIR/.venv/bin/activate" ]]; then
        err "Virtual environment creation failed."
        exit 1
    fi
fi

# 4. Install dependencies
log "Installing dependencies..."
source "$SWARM_DIR/.venv/bin/activate"
pip install --upgrade pip >/dev/null
pip install -r "$SWARM_DIR/requirements.txt" >/dev/null

# 5. Create .env with keys (if not exists)
if [[ ! -f "$SWARM_DIR/.env" ]]; then
    log "Creating .env from template..."
    cp "$SWARM_DIR/.env.example" "$SWARM_DIR/.env"
    warn "Edit $SWARM_DIR/.env and add your provider keys (OpenRouter and/or Requesty, Vaaya, Groq, Gemini, Cloudflare, Zabio)."
    warn "Then re-run this script."
    exit 1
fi

# 6. Verify configured providers
log "Verifying configured providers..."
PROVIDER_INFO=$(source "$SWARM_DIR/.venv/bin/activate" && PYTHONPATH="$SWARM_DIR" python -c "
from core.config import get_settings, reset_settings_cache
reset_settings_cache()
s = get_settings()
print(','.join(s.providers) + ' ' + str(len(s.openrouter_keys)))
")
PROVIDERS="${PROVIDER_INFO%% *}"
KEY_COUNT="${PROVIDER_INFO##* }"
log "Enabled providers: $PROVIDERS"
log "Found $KEY_COUNT OpenRouter keys"

# 7. Free-only is enabled by default. Do not disable unless you accept paid models.
# sed -i 's/SWARM_FREE_ONLY=true/SWARM_FREE_ONLY=false/' "$SWARM_DIR/.env"

CLIENT_KEY=$(PYTHONPATH="$SWARM_DIR" python -c "
from core.config import get_settings
print(get_settings().swarm_client_api_key or 'local-client-key')
")

# 8. Create OpenCode config
log "Creating OpenCode config..."
mkdir -p "$OPENCODE_CONFIG_DIR"
cat > "$OPENCODE_CONFIG" <<EOF
{
  "provider": {
    "swarmroute": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "SwarmRoute",
      "options": {
        "baseURL": "http://127.0.0.1:20180/v1",
        "apiKey": "$CLIENT_KEY"
      },
      "models": {
        "auto": { "name": "🤖 SwarmRoute Auto" },
        "swarm": { "name": "⚡ SwarmRoute Swarm" },
        "openrouter/nvidia/nemotron-3-ultra-550b-a55b:free": { "name": "Nemotron 3 Ultra (OpenRouter Free)" },
        "requesty/nvidia/nemotron-3-ultra-550b-a55b": { "name": "Nemotron 3 Ultra (Requesty Free)" },
        "gemini/gemini-3.5-flash-lite": { "name": "Gemini 3.5 Flash Lite (Free)" },
        "groq/openai/gpt-oss-120b": { "name": "GPT-OSS 120B (Groq Free)" },
        "cloudflare/@cf/openai/gpt-oss-120b": { "name": "GPT-OSS 120B (Cloudflare Free)" },
        "vaaya/deepseek/deepseek-v4-flash:free": { "name": "DeepSeek V4 Flash (Vaaya Free)" },
        "zabio/deepseek-flash@together": { "name": "DeepSeek Flash (Zabio Free)" }
      }
    }
  }
}
EOF
log "OpenCode config written to $OPENCODE_CONFIG"

# 8. Start SwarmRoute
log "Starting SwarmRoute on http://127.0.0.1:20180/v1..."
cd "$SWARM_DIR"
source .venv/bin/activate
python -m core.swarmroute &
SWARM_PID=$!

# Wait for startup
sleep 3

# 9. Health check
log "Testing health endpoint..."
if curl -sf http://127.0.0.1:20180/health >/dev/null; then
    log "SwarmRoute is healthy!"
else
    err "SwarmRoute failed to start. Check logs above."
    kill $SWARM_PID 2>/dev/null
    exit 1
fi

# 10. Test chat
log "Testing chat completion..."
RESPONSE=$(curl -sf -X POST http://127.0.0.1:20180/v1/chat/completions \
  -H "Authorization: Bearer $CLIENT_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "auto", "messages": [{"role": "user", "content": "Hello"}], "stream": false}' \
  | jq -r '.choices[0].message.content // .error.message')

if [[ "$RESPONSE" != "null" && -n "$RESPONSE" ]]; then
    log "Chat test passed: $RESPONSE"
else
    warn "Chat test returned: $RESPONSE"
fi

echo
echo "========================================="
echo "✅ SwarmRoute + OpenCode setup complete!"
echo "========================================="
echo
echo "📋 Summary:"
echo "  - SwarmRoute running on: http://127.0.0.1:20180/v1"
echo "  - Enabled providers: $PROVIDERS"
echo "  - OpenRouter keys loaded: $KEY_COUNT"
echo "  - OpenCode config: $OPENCODE_CONFIG"
echo "  - SwarmRoute PID: $SWARM_PID"
echo
echo "🚀 Next steps:"
echo "  1. Open OpenCode: opencode"
echo "  2. Select provider: SwarmRoute"
echo "  3. Choose model: auto / swarm / or specific model"
echo
echo "🛑 To stop: kill $SWARM_PID"
echo "🔄 To restart: ./setup.sh"
echo
