# VIPORIA — Roadmap

---

> Status key: `[ ]` = specced, not started · `[~]` = in progress · `[x]` = done

## v1 Scope (Build Now)

### Input Sources
- [ ] Karakeep API ingestion (incremental)
- [ ] YouTube (transcript + Whisper fallback)
- [ ] PDF (text-layer + scanned OCR)
- [ ] URL/web (trafilatura + Playwright fallback)
- [ ] Telegram bot as input channel

### Processing
- [ ] Enrichment pipeline (summary, entities, tags, quality score)
- [ ] Semantic chunking + embedding (nomic-embed-text)
- [ ] Cross-linking with confidence scoring
- [ ] Uncertain link flagging for weekly review

### Intelligence Layer
- [ ] TOC engine with hierarchical clustering
- [ ] Two-stage RAG (TOC → Qdrant)
- [ ] Orphan bridge (vault search + web search)
- [ ] Counter-signal module (vault search + web search)
- [ ] Human-gated recommendations (_Inbox/ pattern)

### Infrastructure
- [ ] Full Docker Compose stack on Borgcube
- [ ] Fresh Qdrant instance (viporia_chunks + viporia_toc collections)
- [ ] SQLite pipeline state database
- [ ] rclone → Google Drive vault sync
- [ ] Orchestrator with full cron schedule
- [ ] Reconciler (nightly sync check + orphan cluster culling)
- [ ] Telegram bot (input + query + admin commands)
- [ ] Open-WebUI query interface with custom RAG middleware
- [ ] Khoj co-existing alongside VIPORIA (shared vault, separate Qdrant)
- [ ] Uptime Kuma health monitoring
- [ ] Structured JSON logging across all services
- [ ] `setup.sh` first-run script for Borgcube

---

## v2 Scope (After v1 is Stable)

### New Input Sources
- [ ] Gmail ingestion (digest pattern — not raw absorption)
  - Daily email digest note per sender cluster
  - Thread summarization, not individual email storage
  - Attachment extraction (PDF, DOCX) → existing parsers
- [ ] Google Calendar ingestion
  - Daily calendar summary note
  - Meeting notes correlation with email threads
- [ ] Telegram channel/group ingestion
  - Export parsing, not live monitoring
  - Deduplication of forwarded content
- [ ] WhatsApp export ingestion
  - Chat export file parser
  - Contact entity extraction and linking

### Intelligence Enhancements
- [ ] Flight + email + calendar timeline correlation
  - Cross-reference flight segments with email threads and meetings
  - "What was happening around this trip?" query type
- [ ] Entity profile builder
  - Auto-generate profile notes for frequently mentioned people/orgs
  - Link all notes mentioning an entity to their profile note
- [ ] Reading list generator
  - Based on vault gaps, suggest reading priorities
  - Integrates with orphan bridge recommendations

### Interface Enhancements
- [ ] WhatsApp bot integration (same RAG backend as Telegram)
- [ ] Obsidian plugin for manual note tagging that feeds back to pipeline
- [ ] Weekly digest email/Telegram summary
  - Top 5 new notes by quality score
  - Orphan bridge recommendations summary
  - Counter-signals summary
  - Pipeline health summary

### Infrastructure
- [ ] Multi-node Qdrant (if collection grows beyond single-node capacity)
- [ ] Automated Whisper model upgrade (medium → large-v3) when GPU headroom allows
- [ ] Backup strategy for Qdrant collection and SQLite DB

---

## Explicitly Out of Scope (Never)

| Item | Reason |
|------|--------|
| Fine-tuning a custom LLM on vault content | RAG gives live knowledge; fine-tuning gives stale knowledge |
| Auto-ingestion of orphan/counter recommendations | Human gates are non-negotiable |
| Cloud vector stores | Offline-first principle, data stays local |
| Simultaneous writers to Obsidian vault | Would corrupt Obsidian graph index |
| Twitter/X ingestion | Signal-to-noise ratio too low for a knowledge system |
| Real-time streaming ingestion | Batch processing is sufficient and more efficient |
| Public-facing deployment | Personal epistemics engine — strictly private |

---

## Migration Notes (v1 → v2)

When adding Gmail in v2:
- Gmail items use digest-note pattern, never raw email storage
- New SQLite table `digests` tracks digest generation separately from `items`
- New Qdrant collection `viporia_digests` — separate from `viporia_chunks`
- Gmail OAuth credentials go in `.env` — never committed to repo

When adding calendar in v2:
- Calendar notes are time-indexed — add `event_date` payload index to Qdrant
- New query type: temporal ("what was I working on in March?")
- Requires `fetched_at` to be queryable via Qdrant filter
