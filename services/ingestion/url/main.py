"""URL ingestion service.

Extracts article content from URLs using trafilatura (fast) with
Playwright headless fallback for JS-heavy pages.
"""

from __future__ import annotations

import asyncio
import ipaddress
import sys
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, "/app")

import aiosqlite
import structlog
import trafilatura
from fastapi import FastAPI
from pydantic import BaseModel

from shared.db import finish_pipeline_run, init_db, start_pipeline_run
from shared.models import HealthResponse, RunRequest, RunResponse
from shared.settings import settings
from shared.utils import (
    content_hash, make_vault_filename, normalize_url, setup_logging
)

setup_logging("url")
logger = structlog.get_logger()

app = FastAPI(title="VIPORIA URL Ingestion")
_last_run: str | None = None

MIN_CONTENT_LENGTH = 500


def _is_safe_url(url: str) -> bool:
    """Reject private/loopback IPs and non-http(s) schemes."""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return False
        host = parsed.hostname or ""
        # Reject bare IPs that are private/loopback
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_private or ip.is_loopback or ip.is_link_local:
                return False
        except ValueError:
            pass  # It's a hostname, not an IP — allow it
        return bool(host)
    except Exception:
        return False


class IngestURLRequest(BaseModel):
    url: str


@app.on_event("startup")
async def startup() -> None:
    await init_db(settings.pipeline_db_path)
    Path(settings.vault_path, "Raw").mkdir(parents=True, exist_ok=True)


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(service="url", last_run=_last_run)


@app.post("/ingest")
async def ingest_url(req: IngestURLRequest) -> dict:
    """Immediately ingest a single URL."""
    result = await _process_url(req.url)
    return result


@app.post("/run", response_model=RunResponse)
async def run(req: RunRequest) -> RunResponse:
    """Process all queued URL items with status='raw'."""
    global _last_run
    run_id = await start_pipeline_run(settings.pipeline_db_path, "url")
    processed = failed = 0

    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM items WHERE source_type='url' AND status='raw' LIMIT 20"
        ) as cur:
            rows = [dict(r) for r in await cur.fetchall()]

    for row in rows:
        try:
            url = row.get("url") or row["source_id"]
            result = await _fetch_and_store(url, row["id"])
            if result:
                processed += 1
        except Exception as exc:
            logger.error("url_failed", url=row.get("url"), error=str(exc))
            async with aiosqlite.connect(settings.pipeline_db_path) as db:
                await db.execute(
                    "UPDATE items SET status='failed', failed_reason=? WHERE id=?",
                    (str(exc)[:500], row["id"]),
                )
                await db.commit()
            failed += 1

    _last_run = datetime.utcnow().isoformat()
    await finish_pipeline_run(settings.pipeline_db_path, run_id, "success", processed, failed)
    return RunResponse(run_id=run_id, pipeline="url", status="success",
                       items_processed=processed, items_failed=failed)


async def _process_url(url: str) -> dict:
    """Fetch and store a URL, inserting into DB if new."""
    if not _is_safe_url(url):
        return {"status": "error", "message": "URL rejected: private or invalid host"}
    normalized = normalize_url(url)
    chash = content_hash(normalized, "url")

    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        async with db.execute(
            "SELECT id FROM items WHERE content_hash=?", (chash,)
        ) as cur:
            if await cur.fetchone():
                return {"status": "skipped", "message": "Already in pipeline"}

    item_id = str(uuid.uuid4())
    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        await db.execute(
            """INSERT INTO items
               (id, source_id, source_type, url, title, status, parse_confidence,
                content_hash, fetched_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (item_id, normalized, "url", url, url, "raw", 0.0, chash,
             datetime.utcnow().isoformat()),
        )
        await db.commit()

    await _fetch_and_store(url, item_id)
    return {"status": "queued", "item_id": item_id}


async def _fetch_and_store(url: str, item_id: str) -> bool:
    """Fetch URL content and write to vault."""
    if not _is_safe_url(url):
        raise ValueError(f"URL rejected by SSRF filter: {url}")
    content, title = await _extract_content(url)
    if not content:
        raise ValueError(f"Could not extract content from {url}")

    filename = make_vault_filename("url", title or url)
    vault_path = str(Path("Raw") / filename)
    full_path = Path(settings.vault_path) / vault_path

    md = f"# {title or url}\n\n**Source**: {url}\n\n{content}"
    full_path.write_text(md, encoding="utf-8")

    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        await db.execute(
            "UPDATE items SET title=?, vault_path=?, parse_confidence=1.0 WHERE id=?",
            (title or url, vault_path, item_id),
        )
        await db.commit()
    return True


async def _extract_content(url: str) -> tuple[str | None, str | None]:
    """Try trafilatura first, fall back to Playwright."""
    try:
        downloaded = await asyncio.to_thread(trafilatura.fetch_url, url)
        if downloaded:
            extracted = await asyncio.to_thread(
                trafilatura.extract,
                downloaded,
                include_tables=True,
                include_images=False,
                output_format="markdown",
            )
            if extracted and len(extracted) >= MIN_CONTENT_LENGTH:
                meta = trafilatura.extract_metadata(downloaded)
                title = meta.title if meta else None
                return extracted, title
    except Exception as exc:
        logger.warning("trafilatura_failed", url=url, error=str(exc))

    # Playwright fallback
    return await _playwright_extract(url)


async def _playwright_extract(url: str) -> tuple[str | None, str | None]:
    """Extract content using headless Playwright."""
    try:
        from playwright.async_api import async_playwright

        async with async_playwright() as p:
            browser = await p.chromium.launch(args=["--no-sandbox"])
            page = await browser.new_page()
            await page.goto(url, wait_until="networkidle", timeout=30000)
            title = await page.title()
            content = await page.inner_text("body")
            await browser.close()
            return content[:50000], title
    except Exception as exc:
        logger.error("playwright_failed", url=url, error=str(exc))
        return None, None
