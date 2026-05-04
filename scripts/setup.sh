#!/usr/bin/env bash
set -euo pipefail

echo "=== VIPORIA First-Run Setup ==="

# Verify prerequisites
command -v docker >/dev/null 2>&1 || { echo "ERROR: Docker not installed"; exit 1; }
command -v docker compose >/dev/null 2>&1 || { echo "ERROR: Docker Compose v2 not installed"; exit 1; }

# Install system dependencies
echo "→ Installing system dependencies..."
sudo apt-get update -qq
sudo apt-get install -y ffmpeg rclone curl

# Install Playwright chromium (needed for URL fallback parser)
echo "→ Installing Playwright Chromium..."
pip install playwright
playwright install chromium --with-deps

# Create data directories
echo "→ Creating data directories..."
mkdir -p data/whisper-models
mkdir -p data/pdf-inbox/done
mkdir -p data/pdf-inbox/processed
mkdir -p data/pdf-inbox/encrypted

# Copy env file if not present
if [ ! -f .env ]; then
    cp .env.example .env
    echo "→ Created .env from .env.example — please edit it with your values"
else
    echo "→ .env already exists, skipping"
fi

# Initialize SQLite database
echo "→ Initializing pipeline database..."
python3 -c "
import asyncio, sys
sys.path.insert(0, '.')
from shared.db import init_db
asyncio.run(init_db('data/pipeline.db'))
print('Database initialized.')
"

# Create vault directory structure
VAULT_PATH="${VAULT_PATH:-./data/vault}"
echo "→ Creating vault structure at $VAULT_PATH..."
mkdir -p "$VAULT_PATH/Raw"
mkdir -p "$VAULT_PATH/Inbox"
mkdir -p "$VAULT_PATH/Processed"
mkdir -p "$VAULT_PATH/Linked"
mkdir -p "$VAULT_PATH/_Inbox"
mkdir -p "$VAULT_PATH/_meta"
mkdir -p "$VAULT_PATH/Khoj"

# Build and start services
echo "→ Building Docker images..."
docker compose build

echo "→ Starting infrastructure services first..."
docker compose up -d qdrant

echo "→ Waiting for Qdrant to be healthy..."
for i in $(seq 1 30); do
    if curl -sf http://localhost:6333/healthz >/dev/null 2>&1; then
        echo "   Qdrant is ready."
        break
    fi
    echo "   Waiting... ($i/30)"
    sleep 2
done

echo "→ Starting all services..."
docker compose up -d

echo ""
echo "=== Setup complete ==="
echo ""
echo "Services:"
echo "  Open-WebUI:    http://$(hostname).local:3000"
echo "  Query API:     http://$(hostname).local:8000"
echo "  Uptime Kuma:   http://$(hostname).local:3001"
echo "  Qdrant:        http://$(hostname).local:6333/dashboard"
echo ""
echo "Next steps:"
echo "  1. Edit .env with your actual API keys and URLs"
echo "  2. Configure rclone: rclone config"
echo "  3. Set up Telegram bot via @BotFather and add token to .env"
echo "  4. Restart services: docker compose restart"
