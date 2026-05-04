# VIPORIA — Technology Stack

## Runtime Environment

| Component | Spec |
|-----------|------|
| Host | Borgcube — Ubuntu Server 24.04 LTS |
| CPU | Intel i5-12400 |
| RAM | 32GB DDR5 |
| Storage | Dedicated SSD for vault + DB |
| Docker | Docker Engine 27.x+ + Compose v2 |
| Python | 3.11 (all services) |
| Package manager | uv |

---

## Docker Services

All services defined in `docker-compose.yml`. Network: `viporia-net` (internal bridge).

```yaml
services:

  # ── INFRASTRUCTURE ──────────────────────────────────────────

  qdrant:
    image: qdrant/qdrant:latest-stable
    container_name: viporia-qdrant
    ports:
      - "6333:6333"   # REST API
      - "6334:6334"   # gRPC
    volumes:
      - qdrant_data:/qdrant/storage
    restart: unless-stopped

  # ── VIPORIA SERVICES ────────────────────────────────────────

  orchestrator:
    build: ./services/orchestrator
    container_name: viporia-orchestrator
    depends_on: [qdrant]
    volumes:
      - vault_data:/vault
      - ./data/pipeline.db:/data/pipeline.db
    env_file: .env
    restart: unless-stopped

  ingestion-karakeep:
    build: ./services/ingestion/karakeep
    container_name: viporia-karakeep
    volumes:
      - vault_data:/vault
      - ./data/pipeline.db:/data/pipeline.db
    env_file: .env
    restart: unless-stopped

  ingestion-youtube:
    build: ./services/ingestion/youtube
    container_name: viporia-youtube
    volumes:
      - vault_data:/vault
      - ./data/pipeline.db:/data/pipeline.db
      - ./data/whisper-models:/models  # cached Whisper weights
    env_file: .env
    restart: unless-stopped

  ingestion-pdf:
    build: ./services/ingestion/pdf
    container_name: viporia-pdf
    volumes:
      - vault_data:/vault
      - ./data/pipeline.db:/data/pipeline.db
      - ./data/pdf-inbox:/pdf-inbox    # drop PDFs here for ingestion
    env_file: .env
    restart: unless-stopped

  ingestion-url:
    build: ./services/ingestion/url
    container_name: viporia-url
    volumes:
      - vault_data:/vault
      - ./data/pipeline.db:/data/pipeline.db
    env_file: .env
    restart: unless-stopped

  processor-enricher:
    build: ./services/processing/enricher
    container_name: viporia-enricher
    volumes:
      - vault_data:/vault
      - ./data/pipeline.db:/data/pipeline.db
    env_file: .env
    restart: unless-stopped

  processor-embedder:
    build: ./services/processing/embedder
    container_name: viporia-embedder
    depends_on: [qdrant]
    volumes:
      - vault_data:/vault
      - ./data/pipeline.db:/data/pipeline.db
    env_file: .env
    restart: unless-stopped

  processor-linker:
    build: ./services/processing/linker
    container_name: viporia-linker
    depends_on: [qdrant]
    volumes:
      - vault_data:/vault
      - ./data/pipeline.db:/data/pipeline.db
    env_file: .env
    restart: unless-stopped

  intelligence-toc:
    build: ./services/intelligence/toc
    container_name: viporia-toc
    volumes:
      - vault_data:/vault
    env_file: .env
    restart: unless-stopped

  intelligence-orphan:
    build: ./services/intelligence/orphan
    container_name: viporia-orphan
    depends_on: [qdrant]
    volumes:
      - vault_data:/vault
    env_file: .env
    restart: unless-stopped

  intelligence-counter:
    build: ./services/intelligence/counter
    container_name: viporia-counter
    depends_on: [qdrant]
    volumes:
      - vault_data:/vault
    env_file: .env
    restart: unless-stopped

  vault-writer:
    build: ./services/vault
    container_name: viporia-vault
    volumes:
      - vault_data:/vault
      - ./data/pipeline.db:/data/pipeline.db
      - rclone_config:/root/.config/rclone
    env_file: .env
    restart: unless-stopped

  reconciler:
    build: ./services/reconciler
    container_name: viporia-reconciler
    depends_on: [qdrant]
    volumes:
      - vault_data:/vault
      - ./data/pipeline.db:/data/pipeline.db
    env_file: .env
    restart: unless-stopped

  telegram-bot:
    build: ./services/telegram
    container_name: viporia-telegram
    ports:
      - "8443:8443"   # webhook port
    volumes:
      - vault_data:/vault
      - ./data/pipeline.db:/data/pipeline.db
    env_file: .env
    restart: unless-stopped

  query-api:
    build: ./services/query
    container_name: viporia-query-api
    depends_on: [qdrant]
    ports:
      - "8000:8000"   # OpenAI-compatible RAG endpoint (consumed by Open-WebUI)
    env_file: .env
    restart: unless-stopped

  # ── QUERY INTERFACE ──────────────────────────────────────────

  open-webui:
    image: ghcr.io/open-webui/open-webui:main
    container_name: viporia-open-webui
    depends_on: [query-api]
    ports:
      - "3000:8080"   # Chat interface accessible at borgcube.local:3000
    environment:
      - OPENAI_API_BASE_URL=http://viporia-query-api:8000/v1
      - OPENAI_API_KEY=placeholder
    volumes:
      - open_webui_data:/app/backend/data
    restart: unless-stopped

  # ── MONITORING ───────────────────────────────────────────────

  uptime-kuma:
    image: louislam/uptime-kuma:latest
    container_name: viporia-uptime-kuma
    ports:
      - "3001:3001"   # Monitoring dashboard
    volumes:
      - uptime_kuma_data:/app/data
    restart: unless-stopped

volumes:
  qdrant_data:
  vault_data:
  rclone_config:
  open_webui_data:
  uptime_kuma_data:
```

---

## Python Dependencies (shared across services)

```toml
# pyproject.toml (shared)
[project]
requires-python = ">=3.11"

dependencies = [
  # HTTP
  "httpx>=0.27",
  "fastapi>=0.111",
  "uvicorn[standard]>=0.30",

  # LLM
  "litellm>=1.40",
  "openai>=1.30",

  # Vector store
  "qdrant-client>=1.9",

  # PDF parsing
  "pymupdf4llm>=0.0.17",
  "surya-ocr>=0.6",

  # Web fetching
  "trafilatura>=1.12",
  "playwright>=1.44",

  # Web search (orphan bridge + counter-signal — no API key, no infra)
  "duckduckgo-search>=6.0",

  # YouTube
  "yt-dlp>=2024.8",
  "openai-whisper>=20240930",

  # Telegram
  "python-telegram-bot[webhooks]>=21.0",

  # Data
  "pydantic>=2.7",
  "pydantic-settings>=2.3",
  "aiosqlite>=0.20",

  # Utils
  "structlog>=24.2",
  "tenacity>=8.3",
  "schedule>=1.2",
  "python-dotenv>=1.0",
  # rclone is called via subprocess (rclone binary on host PATH) — no Python wrapper
]
```

---

## Environment Variables (.env.example)

```bash
# ── LiteLLM Gateway (MS-01) ─────────────────────────────────
LITELLM_BASE_URL=http://ms-01.tailf49db2.ts.net:4000
LITELLM_API_KEY=your_litellm_master_key

# ── Models ──────────────────────────────────────────────────
MODEL_ENRICHMENT=qwen3:14b
MODEL_LINKER=qwen3:32b
MODEL_TOC=qwen3:14b
MODEL_ORPHAN=qwen3:32b
MODEL_COUNTER=qwen3:32b
MODEL_EMBED=nomic-embed-text
MODEL_QUERY_FAST=qwen3:14b
MODEL_QUERY_REASON=qwen3:32b

# ── Qdrant ──────────────────────────────────────────────────
QDRANT_HOST=viporia-qdrant
QDRANT_PORT=6333
QDRANT_COLLECTION=viporia_chunks

# ── Karakeep ────────────────────────────────────────────────
KARAKEEP_API_URL=https://your-karakeep-instance.com/api
KARAKEEP_API_KEY=your_karakeep_api_key

# ── Telegram ────────────────────────────────────────────────
TELEGRAM_BOT_TOKEN=your_bot_token_from_botfather
TELEGRAM_WEBHOOK_URL=https://your-domain-or-tailscale-url:8443
TELEGRAM_ALLOWED_USERS=your_telegram_user_id  # comma-separated

# ── Vault ───────────────────────────────────────────────────
VAULT_PATH=/vault
VAULT_RCLONE_REMOTE=gdrive:VIPORIA-Vault
VAULT_SYNC_AFTER_WRITE=true

# ── Claude API (weekly quality pass only) ───────────────────
ANTHROPIC_API_KEY=your_anthropic_key
CLAUDE_WEEKLY_BUDGET_USD=5.00  # hard cap per week

# ── Pipeline ────────────────────────────────────────────────
PIPELINE_DB_PATH=/data/pipeline.db
PDF_INBOX_PATH=/pdf-inbox
WHISPER_MODEL_SIZE=medium
LINK_CONFIDENCE_THRESHOLD=0.65
ORPHAN_RECOMMENDATIONS_MAX=5
COUNTER_SIGNALS_MAX=3
ECHO_CHAMBER_THRESHOLD=0.90  # % of sources agreeing = trigger

# ── Khoj (co-existing instance) ─────────────────────────────
KHOJ_VERSION=1.26.0  # pin to stable release
```

---

## External Tools Required on Borgcube Host

```bash
# Install before Docker services start (handled by setup.sh)
apt install -y ffmpeg          # Whisper audio processing
apt install -y rclone          # Google Drive sync
pip install playwright         # Headless browser
playwright install chromium    # Browser binary
```

---

## Ports Summary

| Service | Port | Purpose |
|---------|------|---------|
| Qdrant REST | 6333 | Vector store API |
| Qdrant gRPC | 6334 | Vector store gRPC |
| Query API | 8000 | OpenAI-compatible RAG endpoint (consumed by Open-WebUI) |
| Telegram webhook | 8443 | Telegram bot webhook (requires HTTPS — use Cloudflare Tunnel or Tailscale Funnel) |
| Open-WebUI | 3000 | Chat interface |
| Uptime Kuma | 3001 | Health monitoring dashboard |

---

## Monitoring

- **Uptime Kuma** on Borgcube monitors all container `/health` endpoints
- **Netdata** for host-level resource monitoring (already standardized across fleet)
- **Structured JSON logs** captured by Docker, viewable via `docker logs` or Portainer
- **`_meta/pipeline-log.md`** in vault — human-readable last-run status per pipeline
