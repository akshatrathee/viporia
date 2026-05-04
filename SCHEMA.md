# VIPORIA — Data Schema

---

## SQLite: Pipeline State Database

File: `/data/pipeline.db`

### Table: `items`
Tracks every ingested item through the pipeline.

```sql
CREATE TABLE items (
    id              TEXT PRIMARY KEY,           -- UUID
    source_id       TEXT NOT NULL,              -- ID from source system
    source_type     TEXT NOT NULL,              -- karakeep|youtube|pdf|url
    url             TEXT,
    title           TEXT,
    status          TEXT NOT NULL DEFAULT 'raw',-- raw|enriching|embedding|linking|done|failed
    parse_confidence REAL DEFAULT 0.0,
    content_hash    TEXT UNIQUE,                -- SHA256 for dedup
    vault_path      TEXT,                       -- relative path in vault
    qdrant_ids      TEXT,                       -- JSON array of Qdrant point IDs
    fetched_at      TEXT NOT NULL,              -- ISO8601
    enriched_at     TEXT,
    embedded_at     TEXT,
    linked_at       TEXT,
    failed_reason   TEXT,
    retry_count     INTEGER DEFAULT 0,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX idx_items_status ON items(status);
CREATE INDEX idx_items_source ON items(source_type, source_id);
CREATE INDEX idx_items_hash ON items(content_hash);
```

### Table: `links`
Tracks cross-links between notes with confidence scores.

```sql
CREATE TABLE links (
    id              TEXT PRIMARY KEY,           -- UUID
    source_note_id  TEXT NOT NULL,              -- items.id
    target_note_id  TEXT NOT NULL,              -- items.id
    confidence      REAL NOT NULL,
    link_reason     TEXT,                       -- 1-line explanation from linker
    embedding_score REAL,
    entity_overlap  REAL,
    tag_overlap     REAL,
    review_needed   INTEGER DEFAULT 0,          -- 1 = flagged for API review
    reviewed_at     TEXT,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (source_note_id) REFERENCES items(id),
    FOREIGN KEY (target_note_id) REFERENCES items(id)
);

CREATE INDEX idx_links_source ON links(source_note_id);
CREATE INDEX idx_links_confidence ON links(confidence);
CREATE INDEX idx_links_review ON links(review_needed);
```

### Table: `recommendations`
Orphan bridge and counter-signal recommendations pending human review.

```sql
CREATE TABLE recommendations (
    id              TEXT PRIMARY KEY,           -- UUID
    rec_type        TEXT NOT NULL,              -- orphan_bridge|counter_signal
    status          TEXT NOT NULL DEFAULT 'pending', -- pending|approved|dismissed
    orphan_note_id  TEXT,                       -- for orphan_bridge
    bridge_note_id  TEXT,                       -- for orphan_bridge
    thesis_note_id  TEXT,                       -- for counter_signal
    content_md      TEXT NOT NULL,              -- full markdown recommendation
    source_url      TEXT,                       -- external source if found via web
    generated_at    TEXT NOT NULL,
    reviewed_at     TEXT,
    approved_by     TEXT                        -- telegram|webui
);

CREATE INDEX idx_recs_status ON recommendations(status);
CREATE INDEX idx_recs_type ON recommendations(rec_type);
```

### Table: `clusters`
TOC cluster definitions and membership.

```sql
CREATE TABLE clusters (
    id              TEXT PRIMARY KEY,           -- UUID
    name            TEXT NOT NULL,
    key_entities    TEXT,                       -- JSON array
    note_count      INTEGER DEFAULT 0,
    last_updated    TEXT,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE cluster_members (
    cluster_id      TEXT NOT NULL,
    note_id         TEXT NOT NULL,
    PRIMARY KEY (cluster_id, note_id),
    FOREIGN KEY (cluster_id) REFERENCES clusters(id),
    FOREIGN KEY (note_id) REFERENCES items(id)
);
```

### Table: `pipeline_runs`
Audit log of every pipeline execution.

```sql
CREATE TABLE pipeline_runs (
    id              TEXT PRIMARY KEY,           -- UUID
    pipeline        TEXT NOT NULL,              -- ingestion|enrichment|embedding|linking|toc|orphan|counter|reconciler
    started_at      TEXT NOT NULL,
    completed_at    TEXT,
    status          TEXT NOT NULL DEFAULT 'running', -- running|success|failed|partial
    items_processed INTEGER DEFAULT 0,
    items_failed    INTEGER DEFAULT 0,
    error_summary   TEXT,
    cost_usd        REAL DEFAULT 0.0           -- API cost if Claude used
);
```

---

## Qdrant: Vector Collections

### Collection: `viporia_chunks`

**Purpose**: Semantic search over all processed note chunks.

**Configuration**:
```python
from qdrant_client.models import VectorParams, Distance

collection_config = VectorParams(
    size=768,               # nomic-embed-text dimensions
    distance=Distance.COSINE
)
```

**Point payload schema**:
```python
{
    "note_id": str,         # items.id in SQLite
    "chunk_index": int,     # 0-based index within note
    "text": str,            # chunk content
    "title": str,
    "source_type": str,     # karakeep|youtube|pdf|url
    "url": str | None,
    "tags": list[str],
    "entities": {
        "people": list[str],
        "orgs": list[str],
        "topics": list[str]
    },
    "cluster_id": str | None,
    "quality_score": float,
    "fetched_at": str       # ISO8601, for temporal filtering
}
```

**Indexes** (payload indexes for filtered search):
```python
# Enable filtered search by source type and cluster
client.create_payload_index("viporia_chunks", "source_type", "keyword")
client.create_payload_index("viporia_chunks", "cluster_id", "keyword")
client.create_payload_index("viporia_chunks", "tags", "keyword")
client.create_payload_index("viporia_chunks", "quality_score", "float")
```

### Collection: `viporia_toc`

**Purpose**: Semantic search over TOC cluster summaries (Stage 1 retrieval gate).

**Configuration**:
```python
VectorParams(size=768, distance=Distance.COSINE)
```

**Point payload schema**:
```python
{
    "cluster_id": str,
    "cluster_name": str,
    "summary": str,         # 2-3 line cluster description
    "note_count": int,
    "key_entities": list[str],
    "last_updated": str
}
```

---

## Obsidian Note Schema

Every note in the vault follows this frontmatter structure.

### Processed Note (YAML frontmatter)
```yaml
---
viporia_id: "uuid"                    # items.id — links note to pipeline DB
title: "Exact title of content"
source: karakeep                       # karakeep|youtube|pdf|url
source_url: "https://..."
author: "Name if available"
published_at: 2026-01-15
fetched_at: 2026-05-03
summary: |
  First line: what this is.
  Second line: why it matters.
entities:
  people: ["Andrej Karpathy", "Demis Hassabis"]
  orgs: ["Anthropic", "DeepMind"]
  topics: ["LLM training", "RLHF", "alignment"]
tags: [ai, llm, alignment]
quality_score: 0.91
cluster: "AI & Machine Learning"
cluster_id: "uuid"
links:
  - note: "[[2026-04-10_karakeep_rlhf-overview]]"
    reason: "Both discuss reinforcement learning from human feedback"
    confidence: 0.84
  - note: "[[2026-03-22_youtube_karpathy-llm-intro]]"
    reason: "Shared focus on LLM internals and training dynamics"
    confidence: 0.79
counter_signals: []                    # populated by counter module
review_needed: false                   # true = flagged for human review
---

# Title

{content}
```

### Cluster Index Note (Linked/ folder)
```yaml
---
type: cluster-index
cluster_id: "uuid"
cluster_name: "AI & Machine Learning"
note_count: 31
last_updated: 2026-05-03
key_entities: ["Anthropic", "DeepMind", "OpenAI"]
---

# AI & Machine Learning

*31 notes | Last updated: 2026-05-03*

## Notes in this cluster

- [[2026-05-03_karakeep_...]] — summary
- [[2026-04-10_youtube_...]] — summary
...
```

---

## Telegram Message Schema

### Incoming URL (input mode)
```
User sends: https://arxiv.org/abs/2310.06825

Bot response:
✅ Added to VIPORIA ingestion queue
📎 Source: url
🔗 https://arxiv.org/abs/2310.06825
⏱ Will be processed in next enrichment cycle (~4hrs)
```

### Query response (query mode)
```
User sends: What do I know about RLHF?

Bot response:
🧠 Found 8 relevant notes across 2 clusters

**AI & Machine Learning** (5 notes)
Most relevant: [[RLHF Overview]] — "Reinforcement learning from human 
feedback trains models to align outputs with human preferences via..."

**Alignment Research** (3 notes)
Most relevant: [[Constitutional AI]] — "Anthropic's approach extends 
RLHF with AI-generated preference labels..."

🔍 Query the full vault: http://borgcube.local:3000
```
