"""SQLite database utilities — schema init and common queries."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

import aiosqlite

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS items (
    id              TEXT PRIMARY KEY,
    source_id       TEXT NOT NULL,
    source_type     TEXT NOT NULL,
    url             TEXT,
    title           TEXT,
    status          TEXT NOT NULL DEFAULT 'raw',
    parse_confidence REAL DEFAULT 0.0,
    content_hash    TEXT UNIQUE,
    vault_path      TEXT,
    qdrant_ids      TEXT,
    fetched_at      TEXT NOT NULL,
    enriched_at     TEXT,
    embedded_at     TEXT,
    linked_at       TEXT,
    failed_reason   TEXT,
    retry_count     INTEGER DEFAULT 0,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_items_status ON items(status);
CREATE INDEX IF NOT EXISTS idx_items_source ON items(source_type, source_id);
CREATE INDEX IF NOT EXISTS idx_items_hash ON items(content_hash);

CREATE TABLE IF NOT EXISTS links (
    id              TEXT PRIMARY KEY,
    source_note_id  TEXT NOT NULL,
    target_note_id  TEXT NOT NULL,
    confidence      REAL NOT NULL,
    link_reason     TEXT,
    embedding_score REAL,
    entity_overlap  REAL,
    tag_overlap     REAL,
    review_needed   INTEGER DEFAULT 0,
    reviewed_at     TEXT,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (source_note_id) REFERENCES items(id),
    FOREIGN KEY (target_note_id) REFERENCES items(id)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_links_pair ON links(source_note_id, target_note_id);
CREATE INDEX IF NOT EXISTS idx_links_source ON links(source_note_id);
CREATE INDEX IF NOT EXISTS idx_links_confidence ON links(confidence);
CREATE INDEX IF NOT EXISTS idx_links_review ON links(review_needed);

CREATE TABLE IF NOT EXISTS recommendations (
    id              TEXT PRIMARY KEY,
    rec_type        TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending',
    orphan_note_id  TEXT,
    bridge_note_id  TEXT,
    thesis_note_id  TEXT,
    content_md      TEXT NOT NULL,
    source_url      TEXT,
    generated_at    TEXT NOT NULL,
    reviewed_at     TEXT,
    approved_by     TEXT
);

CREATE INDEX IF NOT EXISTS idx_recs_status ON recommendations(status);
CREATE INDEX IF NOT EXISTS idx_recs_type ON recommendations(rec_type);

CREATE TABLE IF NOT EXISTS clusters (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    key_entities    TEXT,
    note_count      INTEGER DEFAULT 0,
    last_updated    TEXT,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS cluster_members (
    cluster_id      TEXT NOT NULL,
    note_id         TEXT NOT NULL,
    PRIMARY KEY (cluster_id, note_id),
    FOREIGN KEY (cluster_id) REFERENCES clusters(id),
    FOREIGN KEY (note_id) REFERENCES items(id)
);

CREATE TABLE IF NOT EXISTS pipeline_runs (
    id              TEXT PRIMARY KEY,
    pipeline        TEXT NOT NULL,
    started_at      TEXT NOT NULL,
    completed_at    TEXT,
    status          TEXT NOT NULL DEFAULT 'running',
    items_processed INTEGER DEFAULT 0,
    items_failed    INTEGER DEFAULT 0,
    error_summary   TEXT,
    cost_usd        REAL DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS karakeep_cursor (
    id              INTEGER PRIMARY KEY CHECK (id = 1),
    cursor          TEXT,
    updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


async def init_db(db_path: str) -> None:
    """Initialize database schema."""
    async with aiosqlite.connect(db_path) as db:
        await db.executescript(SCHEMA_SQL)
        await db.commit()


async def get_db(db_path: str) -> aiosqlite.Connection:
    """Return an open database connection. Caller must close."""
    db = await aiosqlite.connect(db_path)
    db.row_factory = aiosqlite.Row
    return db


async def start_pipeline_run(db_path: str, pipeline: str) -> str:
    """Log the start of a pipeline run, return run_id."""
    run_id = str(uuid.uuid4())
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            "INSERT INTO pipeline_runs (id, pipeline, started_at, status) VALUES (?, ?, ?, 'running')",
            (run_id, pipeline, datetime.utcnow().isoformat()),
        )
        await db.commit()
    return run_id


async def finish_pipeline_run(
    db_path: str,
    run_id: str,
    status: str,
    items_processed: int = 0,
    items_failed: int = 0,
    error_summary: str | None = None,
    cost_usd: float = 0.0,
) -> None:
    """Update a pipeline run record on completion."""
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            """UPDATE pipeline_runs
               SET completed_at=?, status=?, items_processed=?, items_failed=?,
                   error_summary=?, cost_usd=?
               WHERE id=?""",
            (
                datetime.utcnow().isoformat(),
                status,
                items_processed,
                items_failed,
                error_summary,
                cost_usd,
                run_id,
            ),
        )
        await db.commit()


async def get_last_run(db_path: str, pipeline: str) -> dict[str, Any] | None:
    """Return the most recent completed run for a pipeline."""
    async with aiosqlite.connect(db_path) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM pipeline_runs WHERE pipeline=? AND status != 'running' ORDER BY started_at DESC LIMIT 1",
            (pipeline,),
        ) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None
