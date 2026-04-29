#!/bin/bash
# BRIXBY v3.3 launcher (non-systemd path — dev + manual starts).
set -e

INSTALL_DIR="${BRIXBY_HOME:-$HOME/.local/share/brixby}"
if [ ! -d "$INSTALL_DIR" ]; then
    INSTALL_DIR="$(cd "$(dirname "$0")" && pwd)"
fi

cd "$INSTALL_DIR"
# shellcheck disable=SC1091
[ -f venv/bin/activate ] && source venv/bin/activate || true
[ -f .env ] && set -a && source .env && set +a

# Preflight: MongoDB must be ready (uses pymongo — no mongosh dependency).
if [ -z "$BRIXBY_SKIP_DB_PREFLIGHT" ]; then
    echo "→ Waiting for MongoDB…"
    if ! python3 "$INSTALL_DIR/scripts/wait_for_mongo.py"; then
        echo "❌ MongoDB not reachable at ${MONGO_URL:-mongodb://127.0.0.1:27017}"
        echo "   Arch:          sudo docker start brixby-mongo"
        echo "   Debian/Fedora: sudo systemctl start mongod"
        exit 1
    fi
fi

# Ollama: warn, don't block.
if ! curl -sf "${OLLAMA_HOST:-http://localhost:11434}/api/tags" >/dev/null 2>&1; then
    echo "⚠️  Ollama not responding at ${OLLAMA_HOST:-http://localhost:11434}"
    echo "   Start it: ollama serve &"
fi

exec uvicorn api.main:app --host 0.0.0.0 --port 8000 --reload
