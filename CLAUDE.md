# VIPORIA — Claude Code Primary Instructions

> Personal Epistemics Engine: *Not what you know. What you don't. And what challenges what you do.*

## What You Are Building

VIPORIA is a self-hosted, offline-first personal knowledge system that:
- Ingests content from multiple sources (Karakeep, YouTube, PDFs, URLs)
- Processes and enriches content using local LLMs via LiteLLM
- Cross-links notes semantically using vector embeddings in Qdrant
- Surfaces orphan nodes and counter-arguments as human-gated recommendations
- Writes everything to an Obsidian-compatible markdown vault synced via rclone → Google Drive
- Exposes a query interface via Open-WebUI and a Telegram bot

## Architecture Pattern

VIPORIA **co-exists with Khoj** on Borgcube, sharing the Obsidian vault path and LiteLLM gateway. Both systems run as independent Docker stacks — VIPORIA does not modify or extend Khoj internals. Khoj handles basic chat over vault and mobile sync. VIPORIA adds the intelligence layer: TOC engine, orphan bridge, counter-signal module, cross-linking, reconciliation, and pipeline orchestration.

**Vault write responsibility**: Khoj writes its own notes to the vault (a known exception to the one-writer rule). To prevent conflicts, Khoj-generated notes are confined to a `Khoj/` subfolder. VIPORIA services never write to `Khoj/`, and Khoj never writes outside it.

## Document Map

Read these in order before writing any code:

1. `ARCHITECTURE.md` — full system design, all subsystems
2. `SOLUTION.md` — stack decisions and rationale
3. `STACK.md` — exact services, versions, Docker Compose
4. `SCHEMA.md` — data models, Qdrant collections, SQLite tables
5. `PIPELINES.md` — each pipeline's logic, triggers, flow
6. `SCHEDULE.md` — cron jobs, frequencies, dependencies
7. `ROADMAP.md` — v1 scope, v2 scope, explicit exclusions

## Build Target Environment

- **Orchestration Node**: Borgcube — Ubuntu Server 24.04 LTS, i5-12400, 32GB DDR5
- **Heavy Compute**: Delegated via LiteLLM API to Akshat P6 (RTX 5090) and Akshat Hyte (RTX 5090)
- **Container Runtime**: Docker + Docker Compose v2
- **Vault Sync**: rclone → Google Drive (one-way: pipeline writes, devices read)
- **Vector Store**: Fresh Qdrant instance (separate from LexVault)

## Coding Standards

- Python 3.11+ for all pipeline services
- All secrets via `.env` file, never hardcoded
- Every service must have a `/health` endpoint
- Structured logging (JSON) to stdout, Docker captures it
- All pipeline stages are idempotent — safe to re-run
- Use `uv` for Python dependency management
- Type hints required on all functions
- Docstrings on all classes and public methods

## Repository Structure to Build

```
viporia/
├── CLAUDE.md
├── ARCHITECTURE.md
├── SOLUTION.md
├── STACK.md
├── SCHEMA.md
├── PIPELINES.md
├── SCHEDULE.md
├── ROADMAP.md
├── docker-compose.yml          # Full stack definition
├── .env.example                # All required env vars, no values
├── .gitignore
├── README.md
├── services/
│   ├── orchestrator/           # Cron scheduler + job dispatcher
│   ├── ingestion/              # Source-specific parsers
│   │   ├── karakeep/
│   │   ├── youtube/
│   │   ├── pdf/
│   │   └── url/
│   ├── processing/             # Enrichment, embedding, cross-linking
│   │   ├── enricher/
│   │   ├── embedder/
│   │   └── linker/
│   ├── intelligence/           # TOC engine, orphan bridge, counter-signal
│   │   ├── toc/
│   │   ├── orphan/
│   │   └── counter/
│   ├── vault/                  # Obsidian vault writer + rclone sync
│   ├── reconciler/             # Lint, sync check, orphan culling
│   └── telegram/               # Telegram bot (input + query output)
├── shared/                     # Common models, utils, LiteLLM client
│   ├── models.py
│   ├── litellm_client.py
│   ├── qdrant_client.py
│   └── utils.py
├── scripts/
│   ├── setup.sh                # First-run setup script
│   ├── health_check.sh         # Fleet health check
│   └── manual_run.sh           # Trigger any pipeline manually
└── tests/
    └── (per-service test files)
```

## Critical Rules

1. **One writer to vault** — only the `vault` service writes markdown files. No other service touches the vault directly.
2. **All pipelines are idempotent** — re-running any stage must not duplicate data.
3. **Human gates are sacred** — orphan bridge and counter-signal recommendations are NEVER auto-applied. They write to `_Inbox/` only.
4. **Offline first** — all heavy processing uses local models via LiteLLM. Claude API is called only for weekly quality passes, batched and cost-logged.
5. **Qdrant and vault must stay in sync** — reconciler runs nightly and is the single source of truth for this check.

## First Build Steps for Claude Code

1. Scaffold the full directory structure
2. Build `docker-compose.yml` with all services defined
3. Create `.env.example` with all variables
4. Build `shared/` layer first — all services depend on it
5. Build `services/ingestion/` parsers (Karakeep → YouTube → PDF → URL)
6. Build `services/processing/` pipeline
7. Build `services/intelligence/` modules
8. Build `services/vault/` writer
9. Build `services/reconciler/`
10. Build `services/telegram/` bot
11. Build `services/orchestrator/` last — it wires everything together
12. Write `scripts/setup.sh` for first-run on Borgcube
