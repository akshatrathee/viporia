"""Cross-linking pipeline service.

For each new note in 'linking' status:
1. Retrieve top-15 similar chunks from Qdrant
2. Deduplicate by parent note
3. Compute confidence scores (embedding + entity/tag overlap)
4. For high-confidence candidates, run Qwen3-32B reasoning pass
5. Write [[wikilinks]] to note frontmatter
6. Move note from Inbox/ to Processed/
7. Store confirmed links in SQLite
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

from shared.db import finish_pipeline_run, init_db, start_pipeline_run
from shared.litellm_client import chat_complete, embed_single, parse_json_response
from shared.models import HealthResponse, RunRequest, RunResponse
from shared.qdrant_client import get_client, search_chunks
from shared.settings import settings
from shared.utils import parse_frontmatter, render_frontmatter, setup_logging

setup_logging("linker")
logger = structlog.get_logger()

app = FastAPI(title="VIPORIA Linker")
_last_run: str | None = None
BATCH_SIZE = 20

LINK_REASON_SYSTEM = """You are a knowledge graph assistant. Determine whether two notes are meaningfully related.
Respond ONLY with valid JSON."""

LINK_REASON_TEMPLATE = """Note A summary: {summary_a}
Note A tags: {tags_a}

Note B summary: {summary_b}
Note B tags: {tags_b}

Are these two notes meaningfully related in content or concept? If yes, explain why in one sentence.
Respond with JSON: {{"related": true/false, "reason": "one sentence explanation or empty string"}}"""


@app.on_event("startup")
async def startup() -> None:
    await init_db(settings.pipeline_db_path)
    Path(settings.vault_path, "Processed").mkdir(parents=True, exist_ok=True)


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(service="linker", last_run=_last_run)


@app.post("/run", response_model=RunResponse)
async def run(req: RunRequest) -> RunResponse:
    global _last_run
    run_id = await start_pipeline_run(settings.pipeline_db_path, "linking")
    processed = failed = 0
    total_cost = 0.0

    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        db.row_factory = aiosqlite.Row
        limit = req.limit or BATCH_SIZE
        async with db.execute(
            "SELECT * FROM items WHERE status='linking' LIMIT ?", (limit,)
        ) as cur:
            rows = [dict(r) for r in await cur.fetchall()]

    logger.info("linking_batch", count=len(rows))
    client = get_client()

    try:
        for row in rows:
            try:
                cost = await _link_item(row, client)
                total_cost += cost
                processed += 1
            except Exception as exc:
                logger.error("linking_failed", item_id=row["id"], error=str(exc))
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
    await finish_pipeline_run(
        settings.pipeline_db_path, run_id, "success", processed, failed, cost_usd=total_cost
    )
    return RunResponse(run_id=run_id, pipeline="linking", status="success",
                       items_processed=processed, items_failed=failed, cost_usd=total_cost)


async def _link_item(row: dict, client) -> float:
    """Find and write cross-links for a single note. Returns API cost."""
    vault_path = row.get("vault_path")
    if not vault_path:
        raise ValueError("No vault_path")

    note_file = Path(settings.vault_path) / vault_path
    if not note_file.exists():
        raise FileNotFoundError(f"File not found: {vault_path}")

    content = note_file.read_text(encoding="utf-8")
    frontmatter, body = parse_frontmatter(content)

    summary = frontmatter.get("summary", body[:500])
    tags_a = frontmatter.get("tags", [])
    entities_a = frontmatter.get("entities", {})

    # Embed note summary for similarity search
    query_vector = await embed_single(settings.model_embed, summary)

    # Search for similar chunks, excluding self
    candidates = await search_chunks(client, query_vector, limit=15, score_threshold=0.5)

    # Group by parent note, keep best score per note
    best_by_note: dict[str, tuple[float, dict]] = {}
    for hit in candidates:
        payload = hit.payload
        note_id = payload.get("note_id")
        if not note_id or note_id == row["id"]:
            continue
        score = hit.score
        if note_id not in best_by_note or score > best_by_note[note_id][0]:
            best_by_note[note_id] = (score, payload)

    confirmed_links = []
    total_cost = 0.0

    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        for target_id, (emb_score, payload) in best_by_note.items():
            tags_b = payload.get("tags", [])
            entities_b_flat = []
            for v in payload.get("entities", {}).values():
                entities_b_flat.extend(v)
            entities_a_flat = []
            for v in entities_a.values():
                entities_a_flat.extend(v)

            entity_overlap = len(set(entities_a_flat) & set(entities_b_flat)) * 0.1
            tag_overlap = len(set(tags_a) & set(tags_b)) * 0.05
            confidence = min(1.0, emb_score + entity_overlap + tag_overlap)

            if confidence < 0.50:
                continue

            review_needed = confidence < settings.link_confidence_threshold
            link_reason = ""

            # Reasoning pass for high-confidence candidates
            if not review_needed:
                try:
                    summary_b = payload.get("text", "")[:400]
                    messages = [
                        {"role": "system", "content": LINK_REASON_SYSTEM},
                        {"role": "user", "content": LINK_REASON_TEMPLATE.format(
                            summary_a=summary[:300],
                            tags_a=", ".join(tags_a),
                            summary_b=summary_b,
                            tags_b=", ".join(tags_b),
                        )},
                    ]
                    resp, cost = await chat_complete(
                        model=settings.model_linker,
                        messages=messages,
                        temperature=0.1,
                        max_tokens=256,
                    )
                    total_cost += cost
                    result = parse_json_response(resp)
                    if not result.get("related", False):
                        continue
                    link_reason = result.get("reason", "")
                except Exception as exc:
                    logger.warning("reasoning_failed", error=str(exc))
                    link_reason = "Semantic similarity"

            link_id = str(uuid.uuid4())
            await db.execute(
                """INSERT OR IGNORE INTO links
                   (id, source_note_id, target_note_id, confidence, link_reason,
                    embedding_score, entity_overlap, tag_overlap, review_needed)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (link_id, row["id"], target_id, confidence, link_reason,
                 emb_score, entity_overlap, tag_overlap, int(review_needed)),
            )

            # Look up target vault_path for wikilink
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT vault_path, title FROM items WHERE id=?", (target_id,)
            ) as cur:
                target_row = await cur.fetchone()
            if target_row:
                target_filename = Path(target_row["vault_path"]).stem
                confirmed_links.append({
                    "note": f"[[{target_filename}]]",
                    "reason": link_reason,
                    "confidence": round(confidence, 3),
                })

        await db.commit()

    # Update frontmatter with links
    frontmatter["links"] = confirmed_links
    frontmatter["review_needed"] = any(
        l.get("confidence", 1.0) < settings.link_confidence_threshold
        for l in confirmed_links
    )

    # Move from Inbox/ to Processed/
    processed_filename = Path(vault_path).name
    processed_path = str(Path("Processed") / processed_filename)
    full_processed = Path(settings.vault_path) / processed_path

    title_str = frontmatter.get("title", "")
    body_clean = body.lstrip("\n")
    if body_clean.startswith("# "):
        first_newline = body_clean.find("\n")
        body_clean = body_clean[first_newline:].lstrip("\n") if first_newline != -1 else ""
    updated_content = render_frontmatter(frontmatter) + "\n# " + title_str + "\n\n" + body_clean
    full_processed.write_text(updated_content, encoding="utf-8")

    # Only remove source if it's in a different location (Inbox/ → Processed/ move)
    if note_file.resolve() != full_processed.resolve():
        try:
            note_file.unlink()
        except Exception:
            pass

    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        await db.execute(
            "UPDATE items SET status='done', vault_path=?, linked_at=? WHERE id=?",
            (processed_path, datetime.utcnow().isoformat(), row["id"]),
        )
        await db.commit()

    return total_cost
