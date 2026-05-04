# VIPORIA — Pipeline Logic

All pipelines are **idempotent**. Re-running any pipeline must be safe and produce no duplicates.
All pipelines log start/end/status to `pipeline_runs` table in SQLite.
All pipelines expose a `/health` endpoint returning `{"status": "ok", "last_run": "ISO8601"}`.

---

## Pipeline 1: Karakeep Ingestion

**Trigger**: Every 4 hours (orchestrator cron) + on-demand via Telegram input
**Service**: `ingestion-karakeep`

```
1. Fetch latest items from Karakeep API
   GET /api/v1/bookmarks?limit=50&cursor={last_cursor}
   Store cursor in SQLite for incremental fetch

2. For each item:
   a. Compute content_hash = SHA256(item.id + "karakeep")
   b. Check SQLite: if hash exists → skip (already processed)
   c. If item has saved content → use directly
   d. If item has URL only → hand off to URL fetcher
   e. Normalize to output schema
   f. Write to vault Raw/ folder
   g. Insert into SQLite items table with status='raw'

3. Log run to pipeline_runs
```

**Error handling**:
- API rate limit → exponential backoff, retry up to 3x
- Failed fetch → mark status='failed', store failed_reason
- Failed items are retried on next run (up to retry_count=5, then abandoned)

---

## Pipeline 2: YouTube Ingestion

**Trigger**: On-demand (Telegram URL input or manual) + daily batch for queued items
**Service**: `ingestion-youtube`

```
1. Receive YouTube URL (from queue or Telegram)
2. Extract video ID from URL
3. content_hash = SHA256(video_id + "youtube")
4. Check SQLite: if exists → skip

5. Attempt transcript extraction:
   yt-dlp --write-auto-sub --sub-lang en --skip-download {url}
   If transcript found → parse to clean text

6. If no transcript:
   a. Download audio: yt-dlp --extract-audio --audio-format mp3 {url}
   b. Run Whisper medium offline:
      whisper audio.mp3 --model medium --language en
   c. Parse Whisper output to clean text
   d. Delete audio file after transcription

7. Fetch video metadata: title, channel, published_at, description
8. Normalize to output schema
9. Write to vault Raw/
10. Insert into SQLite with status='raw'
```

**Error handling**:
- Private/deleted video → mark failed, log reason
- No transcript + Whisper fails → mark failed with reason='no_transcript'
- Audio > 2hrs → flag for manual review (too long for auto-processing)

---

## Pipeline 3: PDF Ingestion

**Trigger**: File drop into `/pdf-inbox/` folder (watched via inotify) + manual
**Service**: `ingestion-pdf`

```
1. Watch /pdf-inbox/ for new .pdf files
2. For each new file:
   a. content_hash = SHA256(file_bytes)
   b. Check SQLite: if exists → skip, move to /pdf-inbox/processed/

3. Attempt text-layer extraction:
   pymupdf4llm.to_markdown(pdf_path)
   If confidence > 0.7 → use this output

4. If confidence <= 0.7 (likely scanned):
   Run Surya OCR pipeline
   surya_ocr pdf_path --langs en

5. Post-process:
   - Remove headers/footers (page numbers, repeated text)
   - Normalize whitespace
   - Preserve table structure in markdown

6. Extract metadata: title (from PDF metadata or first heading), author, page count
7. Normalize to output schema
8. Write to vault Raw/
9. Insert into SQLite
10. Move original PDF to /pdf-inbox/done/
```

**Error handling**:
- Encrypted PDF → move to /pdf-inbox/encrypted/, notify via Telegram
- Corrupt PDF → mark failed
- Very large PDF (>200 pages) → split into 50-page chunks, process as separate items

---

## Pipeline 4: URL Ingestion

**Trigger**: On-demand (Telegram URL input, Karakeep URL fallback) + queued items
**Service**: `ingestion-url`

```
1. Receive URL
2. Normalize URL: strip tracking params, trailing slash, UTM params
3. content_hash = SHA256(normalized_url)
4. Check SQLite: if exists → skip

5. Attempt trafilatura extraction:
   trafilatura.fetch_url(url)
   trafilatura.extract(html, include_tables=True, include_images=False)
   If content length > 500 chars → use this output

6. If trafilatura fails or content too short:
   Launch Playwright headless Chrome
   page.goto(url, wait_until='networkidle')
   Extract text from rendered DOM
   page.close()

7. Normalize to output schema
8. Write to vault Raw/
9. Insert into SQLite
```

---

## Pipeline 5: Enrichment

**Trigger**: Every 4 hours (after ingestion runs)
**Service**: `processor-enricher`
**Model**: Qwen3-14B via LiteLLM

```
1. Query SQLite: SELECT * FROM items WHERE status='raw' LIMIT 50
   (batched to avoid overwhelming LiteLLM)

2. For each item:
   a. Send to LiteLLM with enrichment prompt:

      SYSTEM: You are a knowledge enrichment assistant. Extract structured 
      metadata from the provided content. Respond ONLY in JSON.

      USER: Content: {raw_markdown}

      Extract:
      - summary: exactly 2 sentences. First: what this is. Second: why it matters.
      - entities: {people: [], orgs: [], topics: [], dates: []}
      - tags: 3-7 lowercase tags
      - quality_score: 0.0-1.0 (0=gibberish, 1=highly valuable dense content)

   b. Parse JSON response
   c. Write enriched note to vault Inbox/ with YAML frontmatter
   d. Update SQLite: status='embedding', store enriched_at

3. Log run metrics (items processed, failed, avg quality score)
```

**Quality score guidance for model**:
- < 0.3: Low quality (thin content, ads, paywalled stubs)
- 0.3-0.6: Medium quality (useful but not dense)
- 0.6-0.9: High quality (substantive, well-structured)
- > 0.9: Exceptional (research paper, deep analysis, primary source)

---

## Pipeline 6: Embedding

**Trigger**: Every 4 hours (after enrichment)
**Service**: `processor-embedder`
**Model**: nomic-embed-text via LiteLLM

```
1. Query SQLite: SELECT * FROM items WHERE status='embedding' LIMIT 100

2. For each item:
   a. Read enriched note from vault Inbox/
   b. Semantic chunking:
      - Split on paragraph boundaries
      - Target: ~512 tokens per chunk
      - Overlap: 64 tokens between chunks
      - Minimum chunk size: 100 tokens (merge small chunks)

   c. For each chunk:
      embedding = litellm.embed(model=MODEL_EMBED, input=chunk_text)
      
   d. Upsert all chunks to Qdrant viporia_chunks collection
      Point ID = UUID generated from note_id + chunk_index
      Payload = chunk metadata (see SCHEMA.md)

   e. Store Qdrant point IDs in SQLite items.qdrant_ids
   f. Update status='linking'

3. Log run metrics
```

---

## Pipeline 7: Cross-Linking

**Trigger**: Every 4 hours (after embedding)
**Service**: `processor-linker`
**Model**: Qwen3-32B via LiteLLM

```
1. Query SQLite: SELECT * FROM items WHERE status='linking' LIMIT 20
   (smaller batch — this is compute-heavy)

2. For each item:
   a. Retrieve top-15 similar chunks from Qdrant:
      results = qdrant.search(
          collection='viporia_chunks',
          query_vector=note_embedding,
          limit=15,
          with_payload=True
      )

   b. Deduplicate by parent note (keep highest score per note)
   c. Remove self-matches

   d. For each candidate link, compute confidence:
      base_score = embedding_similarity
      entity_bonus = len(shared_entities) * 0.1
      tag_bonus = len(shared_tags) * 0.05
      confidence = min(1.0, base_score + entity_bonus + tag_bonus)

   e. Filter: keep candidates where confidence >= 0.50

   f. For candidates >= 0.65 confidence:
      Send to LiteLLM for reasoning pass:

      SYSTEM: You are a knowledge graph assistant. Confirm whether two 
      notes are meaningfully related and explain why in one sentence.

      USER: Note A: {note_a_summary}
            Note B: {note_b_summary}
            Are these meaningfully related? If yes, explain why in one sentence.
            Response: {"related": true/false, "reason": "..."}

   g. Write confirmed links to SQLite links table
   h. Flag links with confidence < 0.65 as review_needed=1
   i. Write [[wikilinks]] into note frontmatter
   j. Move note from Inbox/ to Processed/
   k. Update status='done'

3. Log run metrics, including count of links flagged for review
```

---

## Pipeline 8: TOC Engine

**Trigger**: Nightly 04:00 AM
**Service**: `intelligence-toc`
**Model**: Qwen3-14B via LiteLLM

```
1. Read all note frontmatter from Processed/ and Linked/
   (frontmatter only — not full content — keeps this fast)

2. Cluster notes by:
   a. Existing cluster_id if assigned
   b. Tag similarity for unassigned notes
   c. Entity co-occurrence for further grouping

3. For each cluster:
   a. Generate cluster summary via LiteLLM:
      "Given these note summaries and entities, write a 2-sentence 
       description of what this cluster is about."
   b. Identify top 5-8 key entities
   c. Count members, find last_updated

4. Upsert cluster summaries to Qdrant viporia_toc collection

5. Generate _TOC.md:
   - Sort clusters by note count (largest first)
   - Within each cluster: sort notes by quality_score (highest first)
   - Include: cluster name, note count, last updated, key entities
   - Include: top 10 notes per cluster with 1-line summaries

6. Write _TOC.md to vault root (atomic write — write to temp file, rename)

7. Generate Linked/ cluster index notes (one per cluster)
   Each cluster gets a note in Linked/ that lists all members

8. Update clusters table in SQLite
```

---

## Pipeline 9: Orphan Bridge

**Trigger**: Nightly 01:00 AM
**Service**: `intelligence-orphan`
**Model**: Qwen3-32B via LiteLLM + duckduckgo-search (web search)

```
1. Find orphan notes:
   SELECT id FROM items 
   WHERE status='done'
   AND id NOT IN (SELECT source_note_id FROM links)
   AND id NOT IN (SELECT target_note_id FROM links)

2. For each orphan (process up to 20 per run):
   a. Find nearest linked neighbor via Qdrant search
      (search excluding other orphans)
   b. Find bridge candidate: note linked to neighbor with 
      highest semantic similarity to orphan

3. If no internal bridge found:
   a. Generate search query from orphan's entities + topics
   b. Use duckduckgo-search Python library (no browser, no infra):
      from duckduckgo_search import DDGS
      results = DDGS().text(query, max_results=WEB_SEARCH_MAX_RESULTS)
   c. Fetch each result URL via URL ingestion pipeline
   d. Check if fetched content would serve as bridge

4. Score recommendations by bridge value:
   bridge_value = orphan_similarity + neighbor_similarity + link_count_of_bridge

5. Select top 3-5 recommendations

6. Generate markdown for each recommendation:
   Include: orphan note, neighbor note, bridge note/URL, why it helps

7. Write to vault _Inbox/orphan-recommendations.md
   (append to existing file if present — dated sections)

8. Insert into SQLite recommendations table with status='pending'
```

---

## Pipeline 10: Counter-Signal

**Trigger**: Nightly 00:00 (midnight)
**Service**: `intelligence-counter`
**Model**: Qwen3-32B via LiteLLM + duckduckgo-search (web search)

```
1. Find high-confidence belief nodes:
   a. Notes with 7+ inbound links in links table
   b. Notes tagged 'thesis' or 'conclusion'
   c. Clusters where 90%+ of notes share same primary conclusion tag

2. For each candidate (process up to 5 per run):
   a. Extract central thesis via LiteLLM:
      "In one sentence, what is the central claim of this note?"

   b. Search vault for existing counter-evidence:
      Qdrant search: "arguments against {thesis}"
      If found with confidence > 0.7 → use as counter-signal source

   c. If insufficient internal counter-evidence:
      Use duckduckgo-search Python library:
        from duckduckgo_search import DDGS
        results = DDGS().text(f"{thesis} criticism counterargument",
                              max_results=WEB_SEARCH_MAX_RESULTS)
      Fetch top result URL via URL ingestion pipeline

   d. Generate steelman via LiteLLM:
      "Given this thesis: {thesis}
       And this counter-evidence: {counter_content}
       Write a steelman of the counter-position in 3 sentences.
       Do not strawman. Present the strongest version of the disagreement."

   e. Score counter-signal strength (0-1)
   f. Only include if strength > 0.5

3. Generate markdown for each counter-signal (max 3 per run)

4. Write to vault _Inbox/counter-signals.md (append, dated sections)

5. Insert into SQLite recommendations table with status='pending'
```

---

## Pipeline 11: Reconciler

**Trigger**: Nightly 4:30 AM (after TOC engine completes)
**Service**: `reconciler`

```
1. Vault ↔ Qdrant sync check:
   a. List all .md files in Processed/ and Linked/
   b. Extract viporia_id from each note's frontmatter
   c. List all note_ids in Qdrant viporia_chunks
   d. Find mismatches:
      - In vault but not Qdrant → re-queue for embedding (set status='embedding')
      - In Qdrant but not vault → delete from Qdrant, remove from links table

2. Orphan cluster culling:
   - Find clusters with 0 member notes → delete from clusters table and Linked/

3. Quality audit:
   - Find notes with quality_score < 0.3 → flag in _meta/confidence-report.md
   - Find notes with retry_count >= 5 → flag as permanently failed

4. Link review batch (weekly, runs on Sunday 4:30 AM only):
   - Pull all links with review_needed=1
   - Batch send to Claude API for quality review (respect CLAUDE_WEEKLY_BUDGET_USD)
   - Update link confidence and review_needed=0

5. Write _meta/sync-status.md with full reconciliation report

6. Write _meta/pipeline-log.md with last-run status for all pipelines
```

---

## Telegram Bot Logic

**Service**: `telegram-bot`
**Always running** — not a cron job

```
On message received:
  
  1. Check sender is in TELEGRAM_ALLOWED_USERS → reject if not

  2. Detect message type:
     a. URL (starts with http/https) → INPUT MODE
        - Detect source type (youtube.com → youtube, *.pdf → pdf, else url)
        - Insert into items table with status='raw'
        - Queue for appropriate ingestion pipeline
        - Reply: "✅ Added to queue | Source: {type} | ~4hr processing"

     b. Text query → QUERY MODE
        - Run two-stage RAG:
          Stage 1: Embed query → search viporia_toc → get top clusters
          Stage 2: Search viporia_chunks filtered by cluster_id → top-5 chunks
          Assemble context → send to MODEL_QUERY_FAST via LiteLLM
        - Reply with answer + source note titles
        - Include link to Open-WebUI for deeper exploration

     c. /status command → show pipeline last-run status from pipeline_runs
     d. /recommend command → show latest orphan recommendations (summary)
     e. /counter command → show latest counter-signals (summary)
     f. /help command → show available commands
```
