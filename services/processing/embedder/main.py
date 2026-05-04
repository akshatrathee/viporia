"""Embedding pipeline service.

Reads enriched notes from vault Inbox/, chunks them semantically,
generates embeddings via nomic-embed-text, and upserts to Qdrant.
"""

from __future__ import annotations

import json
import sys
import uuid
from datetime import datetime
from pathlib import Path

sys.path.insert(0, "/app")

import aiosqlite
import structlog
from fastapi import FastAPI
from qdrant_client.models import PointStruct

from shared.db import finish_pipeline_run, init_db, start_pipeline_run
from shared.litellm_client import embed
from shared.models import HealthResponse, RunRequest, RunResponse
from shared.qdrant_client import ensure_collections, get_client, upsert_chunks
from shared.settings import settings
from shared.utils import parse_frontmatter, semantic_chunks, setup_logging

setup_logging("embedder")
logger = structlog.get_logger()

app = FastAPI(title="VIPORIA Embedder")
_last_run: str | None = None
BATCH_SIZE = 100


@app.on_event("startup")
async def startup() -> None:
    await init_db(settings.pipeline_db_path)
    client = get_client()
    await ensure_collections(client)
    await client.aclose()


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(service="embedder", last_run=_last_run)


@app.post("/run", response_model=RunResponse)
async def run(req: RunRequest) -> RunResponse:
    global _last_run
    run_id = await start_pipeline_run(settings.pipeline_db_path, "embedding")
    processed = failed = 0

    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        db.row_factory = aiosqlite.Row
        limit = req.limit or BATCH_SIZE
        async with db.execute(
            "SELECT * FROM items WHERE status='embedding' LIMIT ?", (limit,)
        ) as cur:
            rows = [dict(r) for r in await cur.fetchall()]

    logger.info("embedding_batch", count=len(rows))
    client = get_client()

    try:
        for row in rows:
            try:
                qdrant_ids = await _embed_item(row, client)
                async with aiosqlite.connect(settings.pipeline_db_path) as db:
                    await db.execute(
                        "UPDATE items SET status='linking', qdrant_ids=?, embedded_at=? WHERE id=?",
                        (json.dumps(qdrant_ids), datetime.utcnow().isoformat(), row["id"]),
                    )
                    await db.commit()
                processed += 1
            except Exception as exc:
                logger.error("embedding_failed", item_id=row["id"], error=str(exc))
                async with aiosqlite.connect(settings.pipeline_db_path) as db:
                    await db.execute(
                        "UPDATE items SET status='failed', failed_reason=?, retry_count=retry_count+1 WHERE id=?",
                        (str(exc)[:500], row["id"]),
                    )
                    await db.commit()
                failed += 1
    finally:
        await client.aclose()

    _last_run = datetime.utcnow().isoformat()
    await finish_pipeline_run(settings.pipeline_db_path, run_id, "success", processed, failed)
    return RunResponse(run_id=run_id, pipeline="embedding", status="success",
                       items_processed=processed, items_failed=failed)


async def _embed_item(row: dict, client) -> list[str]:
    """Chunk, embed, and upsert a single item. Returns list of Qdrant point IDs."""
    vault_path = row.get("vault_path")
    if not vault_path:
        raise ValueError("No vault_path")

    note_file = Path(settings.vault_path) / vault_path
    if not note_file.exists():
        raise FileNotFoundError(f"File not found: {vault_path}")

    content = note_file.read_text(encoding="utf-8")
    frontmatter, body = parse_frontmatter(content)

    chunks = semantic_chunks(body, target_tokens=512, overlap_tokens=64)

    # Generate embeddings in batch
    embeddings = await embed(settings.model_embed, chunks)

    tags = frontmatter.get("tags", [])
    entities = frontmatter.get("entities", {})
    quality = float(frontmatter.get("quality_score", 0.5))
    title = frontmatter.get("title", row.get("title", ""))
    cluster_id = frontmatter.get("cluster_id")

    points: list[PointStruct] = []
    point_ids: list[str] = []

    for i, (chunk_text, vector) in enumerate(zip(chunks, embeddings)):
        point_id = str(uuid.uuid5(
            uuid.NAMESPACE_DNS, f"{row['id']}:{i}"
        ))
        point_ids.append(point_id)
        points.append(PointStruct(
            id=point_id,
            vector=vector,
            payload={
                "note_id": row["id"],
                "chunk_index": i,
                "text": chunk_text,
                "title": title,
                "source_type": row["source_type"],
                "url": row.get("url"),
                "tags": tags,
                "entities": entities,
                "cluster_id": cluster_id,
                "quality_score": quality,
                "fetched_at": row.get("fetched_at", ""),
            },
        ))

    await upsert_chunks(client, points)
    return point_ids
