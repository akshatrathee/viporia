# VIPORIA

> **Personal Epistemics Engine** — *Not what you know. What you don't. And what challenges what you do.*

VIPORIA is a self-hosted, offline-first personal knowledge system. It ingests content from multiple sources, enriches and cross-links notes using local LLMs, surfaces knowledge gaps through an orphan bridge, and stress-tests your beliefs through a counter-signal module — all writing to an Obsidian-compatible vault synced to Google Drive.

The name blends **Viveka** (Sanskrit: discriminative wisdom, the capacity to discern the real from the unreal) and **Aporia** (Greek: productive uncertainty — the Socratic impasse that precedes breakthrough).

Most personal knowledge tools help you retrieve what you already know. VIPORIA goes further: it tells you what you're missing and what challenges what you believe.

---

## What It Does

- **Ingests** content from Karakeep, YouTube, PDFs, and arbitrary URLs — incrementally and automatically
- **Enriches** each note with a 2-line summary, named entities (people, orgs, topics, dates), tags, and a quality score using a local Qwen3-14B model
- **Cross-links** notes by finding semantically similar content across your vault and generating `[[wikilinks]]` with 1-line reasoning annotations, powered by Qwen3-32B
- **Clusters** your entire knowledge graph into named topics and generates a living `_TOC.md` that acts as both a navigation index and a fast first-stage filter for queries
- **Finds orphan notes** — knowledge isolated from the rest of the graph — and recommends bridging content from the vault or the open web
- **Surfaces counter-signals** — steelmanned challenges to your most strongly-held beliefs, triggered by notes with high inbound link counts or echo chamber detection across a cluster
- **Reconciles** the Qdrant vector store against the vault nightly, re-embedding drifted notes and deleting stale vectors
- **Answers questions** via a Telegram bot and an Open-WebUI chat interface, both backed by a two-stage RAG pipeline
- **Syncs everything** to Google Drive via rclone so it's available read-only on all your devices through Obsidian

All recommendations (orphan bridges, counter-signals) are written to `_Inbox/` for human review. **Nothing is auto-applied.**

---

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                       INPUT SOURCES                          │
│   Karakeep API │ YouTube │ PDF Drop │ URL │ Telegram Input  │
└────────────────────────────┬────────────────────────────────┘
                             │
┌────────────────────────────▼────────────────────────────────┐
│                     INGESTION LAYER                          │
│  Source-specific parsers → Normalized markdown + frontmatter │
│  SQLite tracks item status: raw → embedding → linking → done │
└────────────────────────────┬────────────────────────────────┘
                             │
┌────────────────────────────▼────────────────────────────────┐
│                   PROCESSING PIPELINE                        │
│  Stage 1: Enrichment (Qwen3-14B)                            │
│    → Summary, entities, tags, quality score                 │
│  Stage 2: Chunking + Embedding (nomic-embed-text → Qdrant)  │
│    → ~512-token semantic chunks, 768-dim vectors            │
│  Stage 3: Cross-Linking (Qwen3-32B)                         │
│    → Similarity search → Reasoning pass → [[wikilinks]]     │
└────────────────────────────┬────────────────────────────────┘
                             │
┌────────────────────────────▼────────────────────────────────┐
│                   INTELLIGENCE LAYER                         │
│  TOC Engine    → Cluster notes, generate _TOC.md            │
│  Orphan Bridge → Find disconnected notes, recommend bridges  │
│  Counter-Signal→ Stress-test high-confidence beliefs        │
│  (all three are read-only — recommendations only)           │
└────────────────────────────┬────────────────────────────────┘
                             │
┌────────────────────────────▼────────────────────────────────┐
│                    OBSIDIAN VAULT                            │
│  Raw/ → Inbox/ → Processed/ → Linked/                       │
│  _TOC.md │ _Inbox/ (human-gated) │ _meta/ (pipeline logs)  │
│  rclone → Google Drive → read-only on all devices           │
└────────────────────────────┬────────────────────────────────┘
                             │
┌────────────────────────────▼────────────────────────────────┐
│                    QUERY INTERFACE                           │
│  Open-WebUI + Telegram Bot → Two-stage RAG                  │
│  TOC cluster filter → Qdrant vector search → Local LLM      │
└─────────────────────────────────────────────────────────────┘
```

### Two-Stage RAG

Queries don't scan all of Qdrant on every request. The TOC acts as a cheap first filter:

1. **Stage 1** — Semantic search on `_TOC.md` to identify the top relevant clusters
2. **Stage 2** — Vector search in `viporia_chunks` filtered to those clusters only

This keeps retrieval fast as the vault grows and keeps context windows focused.

### Compute Delegation

Borgcube (the orchestration node) runs no LLM inference. All model calls are delegated through a LiteLLM gateway on a separate high-memory node:

```
Borgcube (i5-12400, 32GB DDR5)
├── Orchestrator, bot, vault writer, reconciler
└── Delegates via LiteLLM gateway:
    ├── Qwen3-14B  → enrichment, TOC, fast queries
    ├── Qwen3-32B  → linking, orphan bridge, counter-signal, complex queries
    └── nomic-embed-text → embeddings (any available node)
```

---

## Stack

| Layer | Technology |
|-------|------------|
| Orchestration host | Ubuntu 24.04, i5-12400, 32GB DDR5 |
| Containers | Docker Engine 27+ + Compose v2 |
| Language | Python 3.11 across all services |
| Package manager | `uv` |
| Enrichment LLM | Qwen3-14B via LiteLLM |
| Linking / Intelligence | Qwen3-32B via LiteLLM |
| Embedding model | nomic-embed-text (768-dim, fully offline) |
| Vector store | Qdrant — `viporia_chunks` + `viporia_toc` collections |
| Pipeline state | SQLite + aiosqlite |
| Web framework | FastAPI + Uvicorn |
| PDF parsing | pymupdf4llm (text-layer) + Surya OCR (scanned fallback) |
| Web extraction | trafilatura + Playwright (JS-heavy fallback) |
| YouTube | yt-dlp (transcript) + OpenAI Whisper (audio fallback) |
| Web search | duckduckgo-search (no API key required) |
| Telegram | python-telegram-bot v21 (webhook + polling) |
| Chat interface | Open-WebUI (connected to query API) |
| Vault sync | rclone → Google Drive (one-way: Borgcube writes, devices read) |
| Config | pydantic-settings, `.env` file |
| Logging | structlog (JSON to stdout, captured by Docker) |
| Monitoring | Uptime Kuma (health dashboards for all containers) |
| Weekly quality review | Claude API (Haiku) — gated, cost-capped, Sunday only |

---

## Services (17 containers)

All services share a single bridge network (`viporia-net`). Only four services have externally bound ports.

| Container | Role | External Port |
|-----------|------|---------------|
| `viporia-qdrant` | Vector store | 127.0.0.1:6333 (REST), 6334 (gRPC) |
| `viporia-orchestrator` | Cron scheduler + job dispatcher | — |
| `viporia-karakeep` | Karakeep API ingestion (incremental cursor) | — |
| `viporia-youtube` | YouTube transcript + Whisper fallback | — |
| `viporia-pdf` | PDF text extraction + OCR pipeline | — |
| `viporia-url` | URL/web content extraction (SSRF-protected) | — |
| `viporia-enricher` | Enrichment pipeline (Qwen3-14B) | — |
| `viporia-embedder` | Semantic chunking + embedding into Qdrant | — |
| `viporia-linker` | Cross-linking with wikilink insertion | — |
| `viporia-toc` | Topic clustering + `_TOC.md` generation | — |
| `viporia-orphan` | Orphan bridge recommendations | — |
| `viporia-counter` | Counter-signal generation | — |
| `viporia-vault` | Vault writer + rclone sync | — |
| `viporia-reconciler` | Nightly Qdrant ↔ vault sync check | — |
| `viporia-telegram` | Telegram bot (input + query) | 8443 (webhook) |
| `viporia-query-api` | OpenAI-compatible RAG endpoint | 8000 |
| `viporia-open-webui` | Open-WebUI chat interface | 3000 |

Every service exposes `/health` and `/run` endpoints. Pipeline stages are dependency-gated — each stage polls the prior stage before starting rather than using fixed time delays.

---

## Vault Structure

```
vault/
├── _TOC.md                       ← Auto-generated. Never hand-edit.
├── _meta/
│   ├── pipeline-log.md           ← Last run status per pipeline
│   ├── confidence-report.md      ← Links flagged for weekly review
│   └── sync-status.md            ← Qdrant ↔ vault reconciliation
├── _Inbox/
│   ├── orphan-recommendations.md ← Human-gated: read and decide
│   └── counter-signals.md        ← Human-gated: read and decide
├── Raw/                          ← Parser staging (auto-cleared)
├── Inbox/                        ← Enriched, not yet cross-linked
├── Processed/                    ← Fully processed notes
└── Linked/                       ← Cluster index notes (one per TOC cluster)
```

Note filenames follow: `{YYYY-MM-DD}_{source-type}_{slug}.md`

Open the vault folder in Obsidian and enable Graph View to see the knowledge network.

---

## Pipeline Schedule

The orchestrator runs four pipeline passes per day. All stages are dependency-gated — if a stage fails, subsequent dependent stages are skipped and a Telegram alert is sent.

| Time | Chain |
|------|-------|
| 00:00 | Counter-Signal (independent) |
| 01:00 | Orphan Bridge (independent) |
| 02:00 | Ingest → Enrich → Embed → Link → TOC → Reconcile → Sync |
| 06:00 | Ingest → Enrich → Embed → Link |
| 12:00 | Ingest → Enrich → Embed → Link |
| 18:00 | Ingest → Enrich → Embed → Link |
| Sun 05:30 | Full reconciler run (includes Claude API link quality review) |

---

## Intelligence Modules

### TOC Engine
Runs nightly at 04:00. Reads all processed note frontmatter, clusters them by topic using Qwen3-14B, and generates `_TOC.md` — a structured index of every cluster with member note links. TOC is also Stage 1 of the RAG pipeline: queries hit the TOC first to identify relevant clusters before touching Qdrant.

### Orphan Bridge
Runs nightly at 01:00. Finds notes with zero inbound and outbound links after the cross-linking pass. For each orphan, it searches for a bridge candidate in the vault — a note that could connect it to the larger graph. If none exists, it triggers a DuckDuckGo web search for bridging content. Writes up to 5 recommendations per run to `_Inbox/orphan-recommendations.md`. Human decides what to ingest.

### Counter-Signal Module
Runs nightly at 00:00. Triggers on notes with 7+ inbound links, notes tagged `thesis` or `conclusion`, and clusters where 90%+ of sources reach the same conclusion (echo chamber detection). Extracts the central thesis, searches for counter-evidence in the vault, escalates to web search if internal evidence is thin, then generates a steelmanned counter-position — not a strawman. Writes up to 3 counter-signals per run to `_Inbox/counter-signals.md`. Human decides whether to engage.

---

## Design Principles

**Offline first.** 90%+ of processing uses local models via LiteLLM. The Claude API is called only for the Sunday link quality review, with a hard weekly cost cap enforced in code. Every API call logs its cost to the pipeline DB.

**Human gates are sacred.** The orphan bridge and counter-signal modules write recommendations to `_Inbox/` only. The system recommends — the human decides. This is enforced architecturally: intelligence services have no write access to `Processed/` or `Linked/`.

**One writer to vault.** Only the `vault` service writes markdown files. All other services write to the SQLite pipeline DB or Qdrant. The vault service is the single point of truth for what exists on disk.

**Idempotent pipelines.** Every stage can be re-run safely without duplicating data. SHA256 content hashing prevents re-ingestion of identical content. Item status in SQLite is the gate for each stage — if an item is already `done`, it's skipped.

**Epistemics over retrieval.** The goal is not just finding information, but stress-testing it. A knowledge system that only confirms what you already believe is an echo chamber with better UX.

---

## Khoj Co-existence

VIPORIA runs alongside [Khoj](https://github.com/khoj-ai/khoj) on the same host, sharing the Obsidian vault path and LiteLLM gateway. They are fully independent Docker stacks that never interfere with each other.

| Concern | Khoj | VIPORIA |
|---------|------|---------|
| Vault writes | `vault/Khoj/` subfolder only | All other folders |
| Qdrant collections | Its own | `viporia_chunks`, `viporia_toc` |
| LiteLLM gateway | Shared | Shared |
| Chat | Khoj chat (basic Q&A) | Open-WebUI + Telegram (two-stage RAG) |
| Intelligence | None | TOC, orphan, counter, cross-linking |

Khoj handles: basic chat over vault, mobile sync, quick search.
VIPORIA handles: intelligence, cross-linking, orphan bridge, counter-signals, TOC, and pipeline orchestration.

---

## Getting Started

### Prerequisites

- Ubuntu Server 24.04 (or equivalent always-on Linux node)
- Docker Engine 27+ and Docker Compose v2
- A LiteLLM gateway serving Qwen3-14B, Qwen3-32B, and nomic-embed-text
- rclone configured with a Google Drive remote (`rclone config`)
- A Karakeep instance with API access
- A Telegram bot token from BotFather
- HTTPS endpoint for the Telegram webhook — use [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/) or [Tailscale Funnel](https://tailscale.com/kb/1223/funnel) to expose port 8443

### First-Run Setup

```bash
# Clone and configure
git clone <repo> ~/viporia && cd ~/viporia
cp .env.example .env
nano .env           # Fill in all required values

# Install host dependencies + start the stack
chmod +x scripts/setup.sh
./scripts/setup.sh

# Verify all 17 containers are healthy
./scripts/health_check.sh
```

### Manually Trigger a Pipeline

```bash
# From the host
./scripts/manual_run.sh ingestion
./scripts/manual_run.sh toc
./scripts/manual_run.sh reconciler

# Via Telegram bot
/run ingestion
/run enrichment
/status
```

### Drop a PDF for Ingestion

Copy any PDF into `./data/pdf-inbox/` on the host. The PDF ingestion service picks it up on the next run cycle. Files are moved to `pdf-inbox/processed/` on success and `pdf-inbox/failed/` on error.

### Send a URL via Telegram

Send any URL as a plain message to the bot. It lands in `Raw/` as a new ingestion item and is processed in the next cycle.

---

## Configuration

All configuration is via `.env`. See `.env.example` for the full annotated list. Key variables:

```bash
# LiteLLM gateway
LITELLM_BASE_URL=http://your-litellm-host:4000
LITELLM_API_KEY=your_key

# Models (any model names your LiteLLM instance serves)
MODEL_ENRICHMENT=qwen3:14b
MODEL_LINKER=qwen3:32b
MODEL_EMBED=nomic-embed-text

# Karakeep
KARAKEEP_API_URL=https://your-karakeep-instance.com/api
KARAKEEP_API_KEY=your_key

# Telegram
TELEGRAM_BOT_TOKEN=your_bot_token
TELEGRAM_ALLOWED_USERS=123456789      # comma-separated Telegram user IDs

# Vault
VAULT_PATH=/vault
VAULT_RCLONE_REMOTE=gdrive:VIPORIA-Vault

# Query API authentication (used by Open-WebUI)
QUERY_API_KEY=set-a-real-secret-here

# Claude API (Sunday quality review only)
ANTHROPIC_API_KEY=your_key
CLAUDE_WEEKLY_BUDGET_USD=5.00         # hard cap — enforced in code
```

---

## Telegram Bot

### Setup

1. Message `@BotFather` → `/newbot` → follow prompts → copy the token
2. Add to `.env` as `TELEGRAM_BOT_TOKEN`
3. Get your Telegram user ID: message `@userinfobot`
4. Add to `.env` as `TELEGRAM_ALLOWED_USERS`
5. Restart: `docker compose restart telegram-bot`

### Commands

```
/status         — Last-run status for all pipelines
/recommend      — Latest orphan bridge recommendations
/counter        — Latest counter-signals
/run {name}     — Manually trigger a named pipeline
/help           — Show all commands

Send a URL      → Queued for ingestion
Send any text   → Queries the knowledge vault
```

---

## Repository Structure

```
viporia/
├── docker-compose.yml
├── .env.example
├── shared/                   # Shared Python library (copied into all service containers)
│   ├── models.py             # Pydantic v2 data models
│   ├── db.py                 # SQLite async helpers
│   ├── qdrant_client.py      # Qdrant async wrapper
│   ├── litellm_client.py     # LiteLLM async wrapper
│   ├── settings.py           # pydantic-settings config (loaded from .env)
│   └── utils.py              # Slugify, chunking, frontmatter, hashing, logging
├── services/
│   ├── orchestrator/         # Cron scheduler + HTTP job dispatcher
│   ├── ingestion/
│   │   ├── karakeep/         # Incremental Karakeep API ingestion
│   │   ├── youtube/          # yt-dlp + Whisper transcript pipeline
│   │   ├── pdf/              # pymupdf4llm + Surya OCR fallback
│   │   └── url/              # trafilatura + Playwright fallback
│   ├── processing/
│   │   ├── enricher/         # Frontmatter enrichment via Qwen3-14B
│   │   ├── embedder/         # Chunking + Qdrant upsert
│   │   └── linker/           # Cross-linking + wikilink insertion
│   ├── intelligence/
│   │   ├── toc/              # Clustering + _TOC.md generation
│   │   ├── orphan/           # Orphan bridge recommendations
│   │   └── counter/          # Counter-signal generation
│   ├── vault/                # Vault writer + rclone sync
│   ├── reconciler/           # Qdrant ↔ vault sync + weekly Claude review
│   ├── telegram/             # Telegram bot (webhook + polling)
│   └── query/                # OpenAI-compatible RAG endpoint
├── scripts/
│   ├── setup.sh              # First-run host setup
│   ├── health_check.sh       # Fleet health check (all 17 containers)
│   └── manual_run.sh         # Trigger any pipeline by name
└── tests/
    ├── conftest.py
    └── test_shared.py
```

---

## How It Was Built

VIPORIA was designed architecture-first. Full system documentation (`ARCHITECTURE.md`, `SOLUTION.md`, `STACK.md`, `SCHEMA.md`, `PIPELINES.md`, `SCHEDULE.md`) was written before any code. The implementation followed a strict dependency order:

1. `shared/` layer — models, DB helpers, vector client, LLM client, settings, utilities
2. Ingestion services — four source-specific parsers with identical output schema
3. Processing pipeline — enricher → embedder → linker (each stateless, each idempotent)
4. Intelligence layer — TOC, orphan bridge, counter-signal (all read-only, write to `_Inbox/` only)
5. Infrastructure — vault writer, reconciler, orchestrator, query API, Telegram bot
6. Full security and correctness audit — 23 bugs identified and fixed

Notable implementation decisions:

- **Build context is project root for all 15 Dockerfiles** — `shared/` is `COPY`'d from root into each service image, avoiding any shared-library duplication or symlink hacks
- **`asyncio.to_thread` for all blocking I/O** — trafilatura, pymupdf4llm, and yt-dlp subprocess calls are all wrapped to avoid stalling the async event loop
- **SSRF protection in URL ingestion** — validates URL scheme and rejects private/loopback IPs via Python's `ipaddress` module before fetching
- **Cluster-ID propagation** — the TOC engine writes `cluster_id` back to both the SQLite `items` table and each note's frontmatter on disk, enabling cluster-filtered Qdrant queries in the two-stage RAG
- **Webhook secret token** — auto-generated with `secrets.token_hex(16)` at startup, registered with Telegram, and validated on every incoming webhook request
- **Query API Bearer authentication** — Open-WebUI passes `QUERY_API_KEY` as its `OPENAI_API_KEY`; the query service validates it as a FastAPI dependency
- **Weekly budget gate** — Claude API calls in the reconciler check `cost_usd` summed from `pipeline_runs` since Sunday midnight; the gate is non-bypassable (no `force` flag)

---

## Document Map

| File | Purpose |
|------|---------|
| `ARCHITECTURE.md` | Full system design, all subsystems |
| `SOLUTION.md` | Technology decisions and rationale |
| `STACK.md` | Docker services, dependencies, ports |
| `SCHEMA.md` | Data models (SQLite, Qdrant, notes) |
| `PIPELINES.md` | Each pipeline's logic and flow |
| `SCHEDULE.md` | Cron schedule and orchestration |
| `ROADMAP.md` | v1 scope, v2 scope, explicit exclusions |

---

## Roadmap

### v1 (current — fully implemented)
All input sources, processing pipeline, intelligence layer, and infrastructure are built and ready for deployment.

### v2 (planned — after v1 is stable in production)
- Gmail ingestion (digest pattern — summarized threads, not raw email storage)
- Google Calendar ingestion + temporal query type ("what was I working on in March?")
- WhatsApp export ingestion
- Entity profile builder — auto-generate profile notes for frequently mentioned people and organizations
- Weekly digest sent to Telegram with top new notes, orphan recommendations, and counter-signals

### Explicitly out of scope (never)

| Item | Reason |
|------|--------|
| Fine-tuning on vault content | RAG gives live knowledge; fine-tuning gives stale knowledge |
| Auto-ingestion of any recommendation | Human gates are non-negotiable |
| Cloud vector stores | Data stays local — offline-first is not negotiable |
| Simultaneous writers to vault | Would corrupt the Obsidian graph index |
| Twitter/X ingestion | Signal-to-noise ratio too low for a knowledge system |
| Public-facing deployment | Personal epistemics engine — strictly private |

---

## License

Private — personal use only. Not intended for public deployment or distribution.
