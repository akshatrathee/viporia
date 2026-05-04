# VIPORIA — Solution Decisions

Every technology choice here is deliberate. This document explains what was chosen, what was rejected, and why.

---

## Foundation: Khoj (Extension Pattern)

**Chosen**: Run Khoj as-is, VIPORIA as sidecar services sharing vault + Qdrant.
**Rejected**: Hard fork of Khoj.

**Reason**: Khoj's core (Obsidian sync, basic RAG, Telegram bot scaffolding, local model support) is production-grade and actively maintained. Forking creates maintenance burden. The intelligence layer VIPORIA adds (TOC engine, orphan bridge, counter-signal) is the valuable IP — it should be cleanly separable, not entangled with Khoj internals. Extension pattern means Khoj can update independently.

**Khoj version**: Pin to latest stable release at time of install. Document the version in `.env`.

---

## Orchestration: Borgcube

**Chosen**: Dedicated always-on node, Ubuntu Server 24.04 LTS.
**Rejected**: Cowork, MS-01 (already running LiteLLM gateway).

**Reason**: Cron-driven pipelines at 2-4 AM processing thousands of embeddings need a dedicated, always-on host with no competing workloads. Cowork is human-in-the-loop — wrong tool for automated background processing. MS-01 carries the LiteLLM gateway; adding orchestration workloads risks gateway instability.

---

## Container Runtime: Docker Compose v2

**Chosen**: Docker Compose on Borgcube.
**Rejected**: Kubernetes, Portainer stacks, bare systemd services.

**Reason**: VIPORIA has ~10 services that need coordinated startup, networking, and restarts. Docker Compose v2 handles this cleanly without Kubernetes complexity. Portainer can be used to monitor from the central Portainer instance on MS-01 — just point it at Borgcube's Docker socket.

---

## Vector Store: Fresh Qdrant Instance

**Chosen**: New Qdrant container on Borgcube with collection `viporia_chunks`.
**Rejected**: Extending LexVault's Qdrant on EvoX2.

**Reason**: LexVault is a production system (1,390 contracts). Sharing infrastructure risks cross-contamination of collections, performance interference, and operational coupling. VIPORIA's Qdrant runs on Borgcube, self-contained. Costs nothing extra.

---

## Embedding Model: nomic-embed-text

**Chosen**: `nomic-embed-text` via Ollama on any available node.
**Rejected**: OpenAI embeddings, mxbai-embed-large, sentence-transformers.

**Reason**: nomic-embed-text has best-in-class quality/speed ratio for offline use. 768-dimension vectors, MIT license, runs on any node in the fleet. mxbai-embed-large is slightly better quality but slower — not worth the tradeoff for bulk ingestion. OpenAI embeddings are cloud-only, rejected on principle (offline-first).

---

## Enrichment Model: Qwen3-14B

**Chosen**: Qwen3-14B via LiteLLM.
**Rejected**: Gemma 3 9B (too small for reliable entity extraction), Qwen3-32B (overkill for tagging), Claude API (too expensive for bulk).

**Reason**: 14B is the sweet spot for summarization + entity extraction quality vs. throughput. Runs well on T1 nodes (128GB RAM, shared inference). Qwen3 improves on Qwen2.5 with better instruction following, stronger multilingual support, and a native thinking mode — relevant for mixed English/Hindi content. Qwen3 14B is a drop-in replacement for Qwen2.5 14B via Ollama/LiteLLM.

---

## Cross-Linking Model: Qwen3-32B

**Chosen**: Qwen3-32B via LiteLLM (delegated to T0 nodes).
**Rejected**: Qwen3-14B (insufficient reasoning depth for multi-document tasks), Claude API (cost).

**Reason**: Cross-linking requires multi-document reasoning — understanding why two notes are conceptually related beyond surface similarity. Qwen3-32B handles this well and improves on Qwen2.5-32B with better chain-of-thought reasoning. Runs on Akshat P6 or Hyte (RTX 5090, 32GB VRAM each). Weekly uncertain-link review uses Claude API in batched calls — cost-controlled, logged.

---

## PDF Parsing: pymupdf4llm + Surya

**Chosen**: pymupdf4llm for text-layer PDFs, Surya for scanned/complex layout.
**Rejected**: pdfplumber (weak on complex layouts), PyPDF2 (deprecated), Adobe API (cloud).

**Reason**: pymupdf4llm produces clean markdown from standard PDFs with excellent table handling. Surya handles multi-column, scanned, and figure-heavy documents. Together they cover 99% of the mixed PDF corpus (research papers, contracts, reports).

---

## YouTube Processing: yt-dlp + Whisper

**Chosen**: yt-dlp for transcript extraction, Whisper medium (offline) for audio fallback.
**Rejected**: YouTube Data API (quota limits), cloud transcription services.

**Reason**: yt-dlp extracts existing YouTube transcripts instantly when available (covers ~80% of content). Whisper medium runs offline on any fleet node with reasonable GPU — handles the 20% without transcripts. Whisper large-v3 is overkill for personal knowledge use.

---

## Web Fetching: trafilatura + Playwright

**Chosen**: trafilatura as primary, Playwright headless as fallback.
**Rejected**: BeautifulSoup (too manual), Scrapy (overkill), Jina Reader API (cloud).

**Reason**: trafilatura extracts clean article text from 85%+ of standard web pages with zero configuration. Playwright handles JS-rendered pages (SPAs, paywalled previews, dynamic content). Two-stage approach keeps the common case fast and cheap.

---

## Query Interface: Open-WebUI

**Chosen**: Open-WebUI with custom RAG middleware.
**Rejected**: Khoj's built-in chat (insufficient customization), building from scratch.

**Reason**: Open-WebUI is well-maintained, Docker-native, supports custom API endpoints, and has a clean interface. The custom RAG middleware (two-stage TOC → Qdrant retrieval) plugs in as an OpenAI-compatible endpoint that Open-WebUI calls. Users get a familiar chat interface.

---

## Vault Sync: rclone → Google Drive

**Chosen**: rclone one-way sync to Google Drive.
**Rejected**: Obsidian Sync (paid, not needed for this use case), Syncthing (bidirectional complexity), NFS mount (network dependency).

**Reason**: Google Drive is already in use across all devices. rclone is battle-tested, supports incremental sync, and runs as a scheduled job after each vault write batch. One-way only (Borgcube → Drive) enforces the single-writer rule. Devices read from local Google Drive sync.

---

## Web Search (Intelligence Modules): duckduckgo-search

**Chosen**: `duckduckgo-search` Python library (pip package, no infra).
**Rejected**: SearxNG Docker service (extra container, maintenance burden), Brave Search API (paid), Playwright scraping DuckDuckGo (brittle, DOM-dependent).

**Reason**: The orphan bridge and counter-signal modules need occasional web search — 3-5 results per run, a few times per night. `duckduckgo-search` is a pure Python library with no API key, no Docker service, and no rate limits for personal use at this volume. It is sufficient for the query pattern here. If blocked, the modules degrade gracefully to vault-only results (already implemented as a fallback).

---

## Telegram Bot: python-telegram-bot

**Chosen**: python-telegram-bot v20+ with webhook via FastAPI.
**Rejected**: Telegraf (Node.js), aiogram (more complex async), polling mode.

**Reason**: python-telegram-bot is the most mature Python Telegram library. FastAPI webhook is more efficient than polling for a self-hosted bot. Keeps the stack Python-only.

**HTTPS requirement**: Telegram webhooks require a publicly accessible HTTPS endpoint. On a private homelab, expose the bot via Cloudflare Tunnel (`cloudflared`) or Tailscale Funnel — both are zero-config and free. Add the resulting HTTPS URL to `.env` as `TELEGRAM_WEBHOOK_URL`. Alternatively, switch to polling mode by removing the `[webhooks]` extra and using `application.run_polling()` — simpler but less efficient for a single-user bot.

---

## Database: SQLite (pipeline state) + Qdrant (vectors)

**Chosen**: SQLite for pipeline state tracking, Qdrant for vectors.
**Rejected**: PostgreSQL (overkill for pipeline state), Redis (adds complexity), MongoDB.

**Reason**: Pipeline state (what's been processed, what's failed, hashes for dedup) is simple key-value and relational data — SQLite is perfect. Zero configuration, file-based, portable. Qdrant handles the vector workload it was designed for.

---

## What Was Explicitly Rejected

| Idea | Reason |
|------|--------|
| Fine-tuning a custom LLM | Knowledge changes daily; fine-tuning is always 30 days stale. RAG with live vault is better. |
| Cloud vector stores (Pinecone, Weaviate Cloud) | Offline-first principle. Data stays local. |
| Auto-ingestion of orphan/counter recommendations | Human gates are non-negotiable. System recommends, human decides. |
| Gmail/Telegram ingestion in v1 | Separate pipeline complexity. v2 scope. |
| Visual video analysis in v1 | Whisper covers 95% of YouTube case. Vision adds complexity for marginal gain. |
| Running inference on Borgcube | i5-12400 with no discrete GPU is an orchestrator, not a compute node. Delegate everything. |
