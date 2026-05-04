# VIPORIA — System Architecture

## Overview

VIPORIA is a **personal epistemics engine** — a living knowledge system that ingests, enriches, cross-links, and stress-tests personal knowledge. It surfaces not just what you know, but what you're missing and what challenges your existing beliefs.

It runs alongside Khoj as an independent service stack, sharing the Obsidian vault path and LiteLLM gateway. VIPORIA adds the intelligence layer that Khoj does not provide: cross-linking, TOC engine, orphan bridge, counter-signals, and reconciliation.

---

## Guiding Principles

1. **Offline first** — 90%+ of processing uses local LLMs. API calls are exceptions, not defaults.
2. **Human gates are sacred** — the system recommends, never decides. Orphan bridges and counter-signals require explicit human approval before ingestion.
3. **One writer** — only the vault service writes to the Obsidian vault. All other services write to intermediate stores.
4. **Idempotent pipelines** — every stage can be re-run safely without duplicating data.
5. **Epistemics over retrieval** — the goal is not just finding information, but stress-testing it.

---

## System Layers

```
┌─────────────────────────────────────────────────────────────────┐
│                        INPUT SOURCES                            │
│  Karakeep API │ YouTube │ PDF Upload │ URL │ Telegram Input     │
└──────────────────────────┬──────────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────────┐
│                    INGESTION LAYER                               │
│  Source-specific parsers → Normalized markdown → Raw/           │
│  SQLite index (source_id, status, fetched_at)                   │
└──────────────────────────┬──────────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────────┐
│                   PROCESSING PIPELINE                            │
│  Stage 1: Enrichment (Qwen3-14B)                                │
│    → 2-line summary, entities, tags, quality score              │
│  Stage 2: Chunking + Embedding (nomic-embed-text)               │
│    → Semantic chunks → Qdrant vectors                           │
│  Stage 3: Cross-linking (Qwen3-32B)                           │
│    → Embedding similarity → Reasoning pass → [[wikilinks]]      │
└──────────────────────────┬──────────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────────┐
│                  INTELLIGENCE LAYER                              │
│  TOC Engine: Cluster notes → Generate _TOC.md                   │
│  Orphan Bridge: Find disconnected notes → 3-5 recommendations   │
│  Counter-Signal: Stress-test high-confidence beliefs            │
└──────────────────────────┬──────────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────────┐
│                    OBSIDIAN VAULT                                │
│  Raw/ → Inbox/ → Processed/ → Linked/                           │
│  _TOC.md │ _Inbox/recommendations.md │ _Inbox/counter-signals.md│
│  rclone sync → Google Drive → All devices                       │
└──────────────────────────┬──────────────────────────────────────┘
                           │
┌──────────────────────────▼──────────────────────────────────────┐
│                    QUERY INTERFACE                               │
│  Open-WebUI → LiteLLM → Qdrant RAG → Local models              │
│  Telegram Bot → FastAPI → Same RAG pipeline                     │
└─────────────────────────────────────────────────────────────────┘
```

---

## Subsystem 1: Ingestion Layer

### Purpose
Convert diverse input sources into normalized markdown with consistent metadata.

### Input Sources (v1)

| Source | Method | Parser | Fallback |
|--------|--------|--------|----------|
| Karakeep | REST API (incremental) | trafilatura + metadata | Playwright headless |
| YouTube | yt-dlp transcript | Whisper medium (offline) | None — flag for manual |
| PDF | pymupdf4llm (text-layer) | Surya/marker (scanned) | OCR pipeline |
| URL/Web | trafilatura | Playwright headless | Flag as failed |

### Output Schema (all sources)
```python
{
  "source_id": str,          # Unique per source type
  "source_type": str,        # karakeep | youtube | pdf | url
  "raw_markdown": str,       # Extracted content
  "title": str,
  "url": str | None,
  "author": str | None,
  "published_at": str | None,
  "fetched_at": str,         # ISO8601
  "parse_confidence": float, # 0.0-1.0
  "status": str              # raw | failed | processing | done
}
```

### Deduplication
- SHA256 hash of `source_id + source_type` stored in SQLite
- Karakeep uses item ID from API
- YouTube uses video ID from URL
- PDF uses file hash
- URL uses normalized URL (strip query params, trailing slash)

---

## Subsystem 2: Processing Pipeline

### Stage 1 — Enrichment
**Model**: Qwen3-14B via LiteLLM (delegated to T1/T2 nodes)
**Trigger**: New items in Raw/ folder

Produces YAML frontmatter on each note:
```yaml
---
title: "..."
source: karakeep
source_url: "https://..."
fetched_at: 2026-05-03
summary: "Two-line summary of the content."
entities:
  people: []
  orgs: []
  topics: []
  dates: []
tags: []
quality_score: 0.87
cluster: ""          # filled by TOC engine
links: []            # filled by linker
counter_signals: []  # filled by counter-signal module
---
```

### Stage 2 — Chunking + Embedding
**Chunking**: Semantic chunking using sentence boundaries, ~512 token target, 64 token overlap
**Embedding model**: `nomic-embed-text` (offline, excellent quality/speed ratio)
**Vector store**: Qdrant collection `viporia_chunks`

Each chunk stored with payload:
```json
{
  "note_id": "uuid",
  "chunk_index": 0,
  "text": "...",
  "source_type": "karakeep",
  "tags": [],
  "title": "..."
}
```

### Stage 3 — Cross-Linking
**Model**: Qwen3-32B via LiteLLM (delegated to Akshat P6 or Hyte)
**Process**:
1. For each new note, retrieve top-15 similar chunks via Qdrant cosine similarity
2. Group by parent note (deduplicate chunks from same note)
3. Reasoning pass: confirm link validity, generate 1-line link reason
4. Write `[[wikilinks]]` with hover text into processed note
5. Flag links with confidence < 0.65 for weekly API review

**Confidence scoring**:
- Embedding similarity score (0-1)
- Entity overlap bonus (+0.1 per shared entity)
- Tag overlap bonus (+0.05 per shared tag)
- Final score = weighted combination

---

## Subsystem 3: Intelligence Layer

### TOC Engine
**Model**: Qwen3-14B
**Schedule**: Nightly 04:00 AM
**Input**: All processed note frontmatter (not full content)
**Output**: `_TOC.md` in vault root

TOC structure:
```markdown
# VIPORIA Knowledge Graph
*Last updated: 2026-05-03 | 247 notes | 18 clusters*

---

## Cluster: Esports & Gaming Industry
*42 notes | Updated: 2026-05-01 | Key entities: NODWIN, Mastercard, ESL*

- [[note-xyz]] Mastercard CoE pitch — four exhibit structure and APAC strategy
- [[note-abc]] JetSynthesys merger NCLT analysis — combined revenue ₹1,350Cr

---

## Cluster: AI Infrastructure
*31 notes | Updated: 2026-05-02 | Key entities: KhetiAI, Qdrant, LiteLLM*
...
```

TOC is **Stage 1 of query retrieval** — queries hit TOC first, identify relevant clusters, then fetch chunks from Qdrant within that cluster namespace.

### Orphan Bridge Module
**Model**: Qwen3-32B
**Schedule**: Nightly 01:00 AM
**Purpose**: Find isolated notes and recommend bridging content

Process:
1. Identify orphan notes (0 inbound links, 0 outbound links after cross-linking)
2. For each orphan, find its nearest linked neighbor via embedding similarity
3. Search for a third note that links to both (bridge candidate)
4. If no bridge exists in vault, trigger web search for bridging content
5. Generate 3-5 recommendations max per run

Output written to `_Inbox/orphan-recommendations.md`:
```markdown
# Orphan Bridge Recommendations
*Generated: 2026-05-03 03:00 | 4 recommendations*

---

### Recommendation 1
**Orphan**: [[note-isolated-123]] — "Flat Earth Counterarguments"
**Linked neighbor**: [[note-xyz]] — "Epistemics and Belief Formation" (7 links)
**Bridge**: [[note-abc]] — "Cognitive Biases in Scientific Reasoning" (12 links)

**Why**: The orphan discusses specific counterargument structures. The bridge
covers the meta-level cognitive frameworks that explain why those counterarguments
fail or succeed. Reading the bridge connects the orphan to 12 existing notes.

[Approve and add to vault] [Skip] [Search for more]
```

Human reads, decides. No auto-ingestion.

### Counter-Signal Module
**Model**: Qwen3-32B (internal search) + duckduckgo-search (external search)
**Schedule**: Nightly 00:00 (midnight)
**Purpose**: Surface challenges to strongly-held beliefs

Triggers on:
- Notes with 7+ inbound links (high belief confidence signal)
- Notes tagged `thesis` or `conclusion`
- Clusters where 90%+ of sources reach same conclusion (echo chamber detection)

Process:
1. Extract central thesis from high-confidence note
2. Search vault for existing counter-evidence (may already be there, just unlinked)
3. If insufficient internal counter-evidence, trigger web search via headless browser
4. Generate steelman version of counter-position (not strawman)
5. Maximum 3 counter-signals per run

Output written to `_Inbox/counter-signals.md`:
```markdown
# Counter-Signal Report
*Generated: 2026-05-03 02:00 | 2 counter-signals*

---

### Counter-Signal 1
**Thesis**: [[note-xyz]] — "Offline LLMs sufficient for enterprise RAG"
*Inbound links: 12 | Confidence: very high*

**Counter-position** (Source: arxiv.org/abs/...):
Without RLHF alignment, offline models show 3x higher citation hallucination
rates in legal and financial RAG benchmarks vs API models (GPT-4, Claude 3).

**Steelman**: The counter-argument is strongest for high-stakes retrieval where
hallucinated citations cause real harm. For personal knowledge management, the
risk tolerance is higher and offline models remain appropriate.

[Add counter-note to vault] [Dismiss] [Research further]
```

---

## Subsystem 4: Obsidian Vault

### Folder Structure
```
vault/
├── _TOC.md                         # Auto-generated. Never hand-edit.
├── _meta/
│   ├── pipeline-log.md             # Last run status per pipeline
│   ├── confidence-report.md        # Low-confidence links flagged for review
│   └── sync-status.md              # Qdrant ↔ vault reconciliation status
├── _Inbox/
│   ├── orphan-recommendations.md   # Orphan bridge output
│   └── counter-signals.md          # Counter-signal output
├── Raw/                            # Parser output staging (auto-cleared after processing)
├── Inbox/                          # Enriched, not yet linked
├── Processed/                      # Fully enriched and cross-linked notes
└── Linked/                         # Cluster index notes (one per TOC cluster)
```

### Sync Strategy
- rclone configured on Borgcube with Google Drive remote
- Vault directory mounted at `/data/viporia-vault/` on Borgcube
- rclone sync runs after each vault write batch (not continuously)
- **One writer rule**: only `vault` service writes. All devices are read-only.
- Conflict resolution: Borgcube always wins. Local device edits will be overwritten.

### Note Filename Convention
```
{YYYY-MM-DD}_{source-type}_{slug}.md
# Example:
2026-05-03_karakeep_mastercard-coe-apac-strategy.md
2026-05-03_youtube_andrej-karpathy-llm-intro.md
```

---

## Subsystem 5: Query Interface

### Retrieval Architecture (Two-Stage RAG)
**Stage 1**: Semantic search on `_TOC.md` → identify top clusters
**Stage 2**: Vector search in Qdrant within identified cluster namespace → retrieve chunks
**Context assembly**: Top-K chunks assembled, sent to model with query

This prevents full-vault search on every query — TOC acts as a cheap, fast filter.

### Open-WebUI
- Deployed as Docker container on Borgcube
- Connected to LiteLLM on MS-01 (existing gateway)
- Custom RAG middleware injected between UI and LiteLLM
- Accessible at `http://borgcube.local:3000` on local network

### Telegram Bot
- Separate Docker container on Borgcube
- Two modes:
  - **Query mode**: Ask anything → RAG pipeline → response
  - **Input mode**: Send URL/link → lands in Raw/ as new ingestion item
- Bot scaffold built by Claude Code including:
  - BotFather registration instructions in README
  - Webhook setup via FastAPI
  - Environment variable `TELEGRAM_BOT_TOKEN` in `.env`

### Model Routing for Queries
| Query Type | Model | Reason |
|------------|-------|--------|
| Simple factual | Qwen2.5-14B | Fast, cheap |
| Reasoning/synthesis | Qwen2.5-32B | Needs headroom |
| Multi-hop complex | Claude API (gated) | Rare, logged, cost-controlled |

---

## Subsystem 6: Reconciler

### Purpose
Keep Qdrant vector store and Obsidian vault in sync. Cull orphans. Flag inconsistencies.

### Schedule: Nightly 04:30 AM (after TOC engine). Sunday full run at 05:30 AM to allow the full ingestion chain (ending ~04:45) to complete first.

### Process
1. List all markdown files in `Processed/` and `Linked/`
2. List all note IDs in Qdrant `viporia_chunks` collection
3. Find mismatches:
   - In vault but not Qdrant → re-embed
   - In Qdrant but not vault → delete from Qdrant
4. Find orphan clusters (cluster in TOC with no linked notes) → flag for removal
5. Find low-quality notes (parse_confidence < 0.4) → flag in `_meta/confidence-report.md`
6. Write sync status to `_meta/sync-status.md`

---

## Compute Delegation Model

```
Borgcube (Orchestrator)
├── Runs: Scheduler, orchestrator, telegram bot, vault writer, reconciler
├── Delegates to LiteLLM on MS-01:
│   ├── Qwen3-14B  → T1 nodes (MS-S1 Max, EvoX2, GTR9 Pro)
│   ├── Qwen3-32B  → T0 nodes (Akshat P6, Akshat Hyte)
│   └── nomic-embed-text → Any available node
└── Web search (duckduckgo-search Python lib) → Runs in-process on Borgcube
```

Borgcube never runs inference. It only orchestrates, writes files, and makes API calls.

---

## Khoj Integration Points

VIPORIA runs alongside Khoj, not inside it. Integration points:

| What | How |
|------|-----|
| Obsidian vault | Both read from same vault directory (see vault write policy below) |
| Qdrant | Separate collection (`viporia_chunks` vs Khoj's collections) |
| LiteLLM | Both point at same MS-01 gateway |
| Open-WebUI | VIPORIA adds custom RAG middleware; Khoj uses its own chat |

Khoj handles: basic chat over vault, mobile sync, quick search.
VIPORIA handles: intelligence layer, cross-linking, orphan bridge, counter-signals, TOC.

### Vault Write Policy

The guiding principle is "one writer to vault" — but Khoj also writes notes. The resolution:

- **Khoj writes only to `Khoj/` subfolder** — configure Khoj's output directory to `vault/Khoj/`. This is set in Khoj's configuration, not in VIPORIA.
- **VIPORIA never writes to `Khoj/`** — all VIPORIA services write to `Raw/`, `Inbox/`, `Processed/`, `Linked/`, `_TOC.md`, `_Inbox/`, and `_meta/` only.
- **rclone one-way sync** — both subtrees sync to Google Drive together. Devices see the full vault as read-only.
- **Conflict resolution**: Borgcube always wins. Do not hand-edit vault files on any device.
