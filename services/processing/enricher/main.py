"""Enrichment pipeline service.

Reads raw notes from vault, calls Qwen3-14B via LiteLLM for:
- 2-sentence summary
- Entity extraction (people, orgs, topics, dates)
- Tags (3-7)
- Quality score (0-1)

Writes enriched notes to vault Inbox/ with YAML frontmatter.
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
from shared.litellm_client import chat_complete, parse_json_response
from shared.models import HealthResponse, RunRequest, RunResponse
from shared.settings import settings
from shared.utils import (
    make_vault_filename, parse_frontmatter, render_frontmatter, setup_logging
)

setup_logging("enricher")
logger = structlog.get_logger()

app = FastAPI(title="VIPORIA Enricher")
_last_run: str | None = None

BATCH_SIZE = 50

ENRICHMENT_SYSTEM = """You are a knowledge enrichment assistant. Extract structured metadata from the provided content.
Respond ONLY with valid JSON, no markdown code blocks.

Quality score guidance:
- < 0.3: Low quality (thin content, ads, paywalled stubs, gibberish)
- 0.3-0.6: Medium quality (useful but not dense)
- 0.6-0.9: High quality (substantive, well-structured)
- > 0.9: Exceptional (research paper, deep analysis, primary source)"""

ENRICHMENT_TEMPLATE = """Content title: {title}

Content:
{content}

Extract and return JSON with exactly these fields:
{{
  "summary": "First sentence: what this is. Second sentence: why it matters.",
  "entities": {{
    "people": ["list of people mentioned"],
    "orgs": ["list of organizations mentioned"],
    "topics": ["list of main topics/concepts"],
    "dates": ["list of significant dates/time periods"]
  }},
  "tags": ["3-7 lowercase tags describing this content"],
  "quality_score": 0.0
}}"""


@app.on_event("startup")
async def startup() -> None:
    await init_db(settings.pipeline_db_path)
    Path(settings.vault_path, "Inbox").mkdir(parents=True, exist_ok=True)


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(service="enricher", last_run=_last_run)


@app.post("/run", response_model=RunResponse)
async def run(req: RunRequest) -> RunResponse:
    global _last_run
    run_id = await start_pipeline_run(settings.pipeline_db_path, "enrichment")
    processed = failed = 0
    total_cost = 0.0

    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        db.row_factory = aiosqlite.Row
        limit = req.limit or BATCH_SIZE
        async with db.execute(
            "SELECT * FROM items WHERE status='raw' LIMIT ?", (limit,)
        ) as cur:
            rows = [dict(r) for r in await cur.fetchall()]

    logger.info("enrichment_batch", count=len(rows))

    for row in rows:
        try:
            cost = await _enrich_item(row)
            total_cost += cost
            processed += 1
        except Exception as exc:
            logger.error("enrichment_failed", item_id=row["id"], error=str(exc))
            async with aiosqlite.connect(settings.pipeline_db_path) as db:
                await db.execute(
                    "UPDATE items SET status='failed', failed_reason=?, retry_count=retry_count+1 WHERE id=?",
                    (str(exc)[:500], row["id"]),
                )
                await db.commit()
            failed += 1

    _last_run = datetime.utcnow().isoformat()
    await finish_pipeline_run(
        settings.pipeline_db_path, run_id, "success", processed, failed,
        cost_usd=total_cost
    )
    return RunResponse(
        run_id=run_id, pipeline="enrichment", status="success",
        items_processed=processed, items_failed=failed, cost_usd=total_cost,
    )


async def _enrich_item(row: dict) -> float:
    """Enrich a single item. Returns API cost in USD."""
    vault_path = row.get("vault_path")
    if not vault_path:
        raise ValueError("No vault_path for item")

    raw_file = Path(settings.vault_path) / vault_path
    if not raw_file.exists():
        raise FileNotFoundError(f"Vault file not found: {vault_path}")

    raw_content = raw_file.read_text(encoding="utf-8")
    _, body = parse_frontmatter(raw_content)
    title = row.get("title") or "Untitled"

    # Truncate very long content to avoid token limits
    content_for_enrichment = body[:8000]

    messages = [
        {"role": "system", "content": ENRICHMENT_SYSTEM},
        {"role": "user", "content": ENRICHMENT_TEMPLATE.format(
            title=title, content=content_for_enrichment
        )},
    ]

    response_text, cost = await chat_complete(
        model=settings.model_enrichment,
        messages=messages,
        temperature=0.1,
        max_tokens=1024,
    )

    try:
        meta = parse_json_response(response_text)
    except Exception:
        meta = {
            "summary": "Content could not be parsed for enrichment.",
            "entities": {"people": [], "orgs": [], "topics": [], "dates": []},
            "tags": [],
            "quality_score": 0.3,
        }

    # Build enriched frontmatter
    frontmatter = {
        "viporia_id": row["id"],
        "title": title,
        "source": row["source_type"],
        "source_url": row.get("url") or "",
        "fetched_at": row.get("fetched_at", ""),
        "summary": meta.get("summary", ""),
        "entities": meta.get("entities", {"people": [], "orgs": [], "topics": [], "dates": []}),
        "tags": meta.get("tags", []),
        "quality_score": float(meta.get("quality_score", 0.5)),
        "cluster": "",
        "cluster_id": None,
        "links": [],
        "counter_signals": [],
        "review_needed": False,
    }
    if row.get("author"):
        frontmatter["author"] = row["author"]

    quality = frontmatter["quality_score"]
    enriched_filename = make_vault_filename(
        row["source_type"],
        title,
        row.get("fetched_at", "")[:10] or None,
    )
    inbox_path = str(Path("Inbox") / enriched_filename)
    full_inbox = Path(settings.vault_path) / inbox_path

    # Strip existing H1 from body to avoid double heading
    body_clean = body.lstrip("\n")
    if body_clean.startswith("# "):
        first_newline = body_clean.find("\n")
        body_clean = body_clean[first_newline:].lstrip("\n") if first_newline != -1 else ""
    enriched_content = render_frontmatter(frontmatter) + "\n# " + title + "\n\n" + body_clean
    full_inbox.write_text(enriched_content, encoding="utf-8")

    # Clean up raw file
    try:
        raw_file.unlink()
    except Exception:
        pass

    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        await db.execute(
            """UPDATE items SET status='embedding', vault_path=?,
               parse_confidence=?, enriched_at=? WHERE id=?""",
            (inbox_path, quality, datetime.utcnow().isoformat(), row["id"]),
        )
        await db.commit()

    return cost
