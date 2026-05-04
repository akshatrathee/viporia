"""PDF ingestion service.

Watches /pdf-inbox/ for new PDFs, extracts text using pymupdf4llm.
Falls back to a basic text extraction if pymupdf4llm confidence is low.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import sys
import threading
import uuid
from datetime import datetime
from pathlib import Path

sys.path.insert(0, "/app")

import aiosqlite
import structlog
from fastapi import FastAPI
from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from shared.db import finish_pipeline_run, init_db, start_pipeline_run
from shared.models import HealthResponse, RunRequest, RunResponse
from shared.settings import settings
from shared.utils import content_hash, make_vault_filename, setup_logging

setup_logging("pdf")
logger = structlog.get_logger()

app = FastAPI(title="VIPORIA PDF Ingestion")
_last_run: str | None = None
_pending_files: list[Path] = []
_lock = threading.Lock()

MAX_PAGES_PER_CHUNK = 50


@app.on_event("startup")
async def startup() -> None:
    await init_db(settings.pipeline_db_path)
    Path(settings.vault_path, "Raw").mkdir(parents=True, exist_ok=True)
    inbox = Path(settings.pdf_inbox_path)
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "done").mkdir(exist_ok=True)
    (inbox / "processed").mkdir(exist_ok=True)
    (inbox / "encrypted").mkdir(exist_ok=True)
    _start_watcher(inbox)


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(service="pdf", last_run=_last_run)


@app.post("/run", response_model=RunResponse)
async def run(req: RunRequest) -> RunResponse:
    global _last_run
    run_id = await start_pipeline_run(settings.pipeline_db_path, "pdf")
    processed = failed = 0

    with _lock:
        files = list(_pending_files)
        _pending_files.clear()

    # Also scan inbox for any unprocessed PDFs
    inbox = Path(settings.pdf_inbox_path)
    for pdf in inbox.glob("*.pdf"):
        if pdf not in files:
            files.append(pdf)

    for pdf_path in files:
        try:
            result = await _process_pdf(pdf_path)
            if result:
                processed += 1
        except Exception as exc:
            logger.error("pdf_failed", path=str(pdf_path), error=str(exc))
            failed += 1

    _last_run = datetime.utcnow().isoformat()
    await finish_pipeline_run(settings.pipeline_db_path, run_id, "success", processed, failed)
    return RunResponse(run_id=run_id, pipeline="pdf", status="success",
                       items_processed=processed, items_failed=failed)


async def _process_pdf(pdf_path: Path) -> bool:
    """Extract text from PDF and write to vault Raw/. Returns True if ingested."""
    MAX_PDF_SIZE_MB = 100
    if pdf_path.stat().st_size > MAX_PDF_SIZE_MB * 1024 * 1024:
        raise ValueError(f"PDF too large: {pdf_path.stat().st_size / 1024 / 1024:.1f}MB > {MAX_PDF_SIZE_MB}MB")

    # Validate PDF magic bytes
    with open(pdf_path, "rb") as f:
        magic = f.read(4)
    if magic != b"%PDF":
        shutil.move(str(pdf_path), str(Path(settings.pdf_inbox_path) / "encrypted" / pdf_path.name))
        raise ValueError(f"Not a valid PDF: {pdf_path.name}")

    raw_bytes = pdf_path.read_bytes()
    file_hash = hashlib.sha256(raw_bytes).hexdigest()

    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        async with db.execute(
            "SELECT id FROM items WHERE content_hash=?", (file_hash,)
        ) as cur:
            if await cur.fetchone():
                shutil.move(str(pdf_path), str(Path(settings.pdf_inbox_path) / "processed" / pdf_path.name))
                return False

    try:
        import pymupdf4llm
        md_text = await asyncio.to_thread(pymupdf4llm.to_markdown, str(pdf_path))
        confidence = 0.9 if len(md_text.strip()) > 200 else 0.4
    except Exception as exc:
        logger.warning("pymupdf_failed", error=str(exc))
        md_text = await asyncio.to_thread(_fallback_extract, pdf_path)
        confidence = 0.5

    if not md_text.strip():
        logger.warning("empty_pdf", path=str(pdf_path))
        shutil.move(str(pdf_path), str(Path(settings.pdf_inbox_path) / "encrypted" / pdf_path.name))
        return False

    title = _extract_title(md_text) or pdf_path.stem
    filename = make_vault_filename("pdf", title)
    vault_path = str(Path("Raw") / filename)
    full_path = Path(settings.vault_path) / vault_path

    content = f"# {title}\n\n**Source**: {pdf_path.name}\n\n{md_text}"
    full_path.write_text(content, encoding="utf-8")

    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        item_id = str(uuid.uuid4())
        await db.execute(
            """INSERT INTO items
               (id, source_id, source_type, title, status, parse_confidence,
                content_hash, vault_path, fetched_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (item_id, pdf_path.name, "pdf", title, "raw", confidence,
             file_hash, vault_path, datetime.utcnow().isoformat()),
        )
        await db.commit()

    shutil.move(str(pdf_path), str(Path(settings.pdf_inbox_path) / "done" / pdf_path.name))
    return True


def _fallback_extract(pdf_path: Path) -> str:
    """Basic text extraction fallback."""
    try:
        import fitz
        doc = fitz.open(str(pdf_path))
        pages = []
        for page in doc:
            pages.append(page.get_text())
        return "\n\n".join(pages)
    except Exception:
        return ""


def _extract_title(md_text: str) -> str | None:
    """Extract title from first H1 in markdown."""
    for line in md_text.split("\n")[:20]:
        if line.startswith("# "):
            return line[2:].strip()
    return None


def _start_watcher(inbox: Path) -> None:
    class Handler(FileSystemEventHandler):
        def on_created(self, event: FileSystemEvent) -> None:
            if not event.is_directory and event.src_path.endswith(".pdf"):
                with _lock:
                    _pending_files.append(Path(event.src_path))

    observer = Observer()
    observer.schedule(Handler(), str(inbox), recursive=False)
    observer.daemon = True
    observer.start()
    logger.info("watching_inbox", path=str(inbox))
