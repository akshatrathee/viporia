"""Karakeep ingestion service.

Fetches bookmarks from Karakeep API incrementally using a stored cursor.
Normalizes to RawItem schema and writes to vault Raw/ folder.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import uuid
from datetime import datetime
from pathlib import Path

sys.path.insert(0, "/app")

import aiosqlite
import httpx
import structlog
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from shared.db import finish_pipeline_run, init_db, start_pipeline_run
from shared.models import HealthResponse, ItemStatus, RawItem, RunRequest, RunResponse, SourceType
from shared.settings import settings
from shared.utils import content_hash, make_vault_filename, render_frontmatter, setup_logging

setup_logging("karakeep")
logger = structlog.get_logger()

app = FastAPI(title="VIPORIA Karakeep Ingestion")

_last_run: str | None = None


@app.on_event("startup")
async def startup() -> None:
    await init_db(settings.pipeline_db_path)
    Path(settings.vault_path, "Raw").mkdir(parents=True, exist_ok=True)


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(service="karakeep", last_run=_last_run)


@app.post("/run", response_model=RunResponse)
async def run(req: RunRequest) -> RunResponse:
    global _last_run
    run_id = await start_pipeline_run(settings.pipeline_db_path, "karakeep")
    processed = failed = 0

    try:
        cursor = await _get_cursor()
        items, new_cursor = await _fetch_karakeep(cursor, limit=50)

        async with aiosqlite.connect(settings.pipeline_db_path) as db:
            for item in items:
                try:
                    chash = content_hash(item["id"], "karakeep")
                    # Dedup check
                    async with db.execute(
                        "SELECT id FROM items WHERE content_hash=?", (chash,)
                    ) as cur:
                        if await cur.fetchone():
                            continue

                    raw = RawItem(
                        source_id=item["id"],
                        source_type=SourceType.karakeep,
                        raw_markdown=_extract_content(item),
                        title=item.get("title") or item.get("url", "Untitled"),
                        url=item.get("url"),
                        author=item.get("author"),
                        published_at=item.get("createdAt"),
                        parse_confidence=1.0,
                    )

                    item_id = str(uuid.uuid4())
                    filename = make_vault_filename("karakeep", raw.title)
                    vault_path = str(Path("Raw") / filename)

                    # Write raw note to vault
                    full_path = Path(settings.vault_path) / vault_path
                    full_path.write_text(raw.raw_markdown, encoding="utf-8")

                    # Insert into DB
                    await db.execute(
                        """INSERT INTO items
                           (id, source_id, source_type, url, title, status,
                            parse_confidence, content_hash, vault_path, fetched_at)
                           VALUES (?,?,?,?,?,?,?,?,?,?)""",
                        (
                            item_id, raw.source_id, raw.source_type.value,
                            raw.url, raw.title, ItemStatus.raw.value,
                            raw.parse_confidence, chash, vault_path,
                            raw.fetched_at,
                        ),
                    )
                    processed += 1
                except Exception as exc:
                    logger.error("item_failed", error=str(exc))
                    failed += 1

            await db.commit()

        if new_cursor:
            await _save_cursor(new_cursor)

        _last_run = datetime.utcnow().isoformat()
        await finish_pipeline_run(
            settings.pipeline_db_path, run_id, "success", processed, failed
        )
        return RunResponse(
            run_id=run_id, pipeline="karakeep", status="success",
            items_processed=processed, items_failed=failed,
        )

    except Exception as exc:
        logger.error("run_failed", error=str(exc))
        await finish_pipeline_run(
            settings.pipeline_db_path, run_id, "failed", processed, failed, str(exc)
        )
        return RunResponse(
            run_id=run_id, pipeline="karakeep", status="failed",
            error_summary=str(exc),
        )


async def _fetch_karakeep(cursor: str | None, limit: int = 50) -> tuple[list[dict], str | None]:
    """Fetch bookmarks from Karakeep API. Returns (items, next_cursor)."""
    if not settings.karakeep_api_url or not settings.karakeep_api_key:
        logger.warning("karakeep_not_configured")
        return [], None

    params: dict = {"limit": limit}
    if cursor:
        params["cursor"] = cursor

    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.get(
            f"{settings.karakeep_api_url}/v1/bookmarks",
            headers={"Authorization": f"Bearer {settings.karakeep_api_key}"},
            params=params,
        )
        resp.raise_for_status()
        data = resp.json()

    items = data.get("bookmarks", data.get("items", []))
    next_cursor = data.get("nextCursor") or data.get("cursor")
    return items, next_cursor


def _extract_content(item: dict) -> str:
    """Extract markdown content from a Karakeep bookmark."""
    parts = []
    title = item.get("title") or item.get("url", "Untitled")
    parts.append(f"# {title}\n")

    if item.get("url"):
        parts.append(f"**URL**: {item['url']}\n")
    if item.get("author"):
        parts.append(f"**Author**: {item['author']}\n")

    content = (
        item.get("content")
        or item.get("summary")
        or item.get("description")
        or item.get("note", "")
    )
    if content:
        parts.append(f"\n{content}")

    return "\n".join(parts)


async def _get_cursor() -> str | None:
    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        async with db.execute("SELECT cursor FROM karakeep_cursor WHERE id=1") as cur:
            row = await cur.fetchone()
            return row[0] if row else None


async def _save_cursor(cursor: str) -> None:
    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        await db.execute(
            "INSERT OR REPLACE INTO karakeep_cursor (id, cursor, updated_at) VALUES (1, ?, ?)",
            (cursor, datetime.utcnow().isoformat()),
        )
        await db.commit()
