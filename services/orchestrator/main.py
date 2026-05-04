"""Orchestrator service.

Runs a cron-based scheduler that triggers pipeline services via HTTP.
Each stage gates on the prior stage's completion, not fixed time offsets.

Schedule:
  00:00 — Counter-Signal (independent)
  01:00 — Orphan Bridge (independent)
  02:00 — Ingestion (all 4 sources)
  02:30+ — Enrichment → Embedding → Linking → TOC → Reconciler → Sync (chained)

  06:00, 12:00, 18:00 — Partial chain: Ingestion → Enrichment → Embedding → Linking
"""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from datetime import datetime

sys.path.insert(0, "/app")

import httpx
import schedule
import structlog
import uvicorn
from fastapi import FastAPI

from shared.models import HealthResponse
from shared.settings import settings
from shared.utils import setup_logging

setup_logging("orchestrator")
logger = structlog.get_logger()

app = FastAPI(title="VIPORIA Orchestrator")

PIPELINE_URLS = {
    "karakeep": f"{settings.karakeep_service_url}/run",
    "youtube": f"{settings.youtube_service_url}/run",
    "pdf": f"{settings.pdf_service_url}/run",
    "url": f"{settings.url_service_url}/run",
    "enrichment": f"{settings.enricher_service_url}/run",
    "embedding": f"{settings.embedder_service_url}/run",
    "linking": f"{settings.linker_service_url}/run",
    "toc": f"{settings.toc_service_url}/run",
    "orphan": f"{settings.orphan_service_url}/run",
    "counter": f"{settings.counter_service_url}/run",
    "reconciler": f"{settings.reconciler_service_url}/run",
    "vault-sync": f"{settings.vault_service_url}/run",
}

_last_run_status: dict[str, str] = {}
_last_activity: str | None = None
_running = False


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(service="orchestrator", last_run=_last_activity)


@app.get("/status")
async def status() -> dict:
    return {"pipeline_status": _last_run_status, "running": _running}


async def run_pipeline(name: str, timeout: int = 1800) -> bool:
    """POST to a pipeline's /run endpoint and wait for completion.

    Returns True if the pipeline succeeded or partially succeeded.
    """
    url = PIPELINE_URLS.get(name)
    if not url:
        logger.error("unknown_pipeline", name=name)
        return False

    logger.info("pipeline_start", pipeline=name)
    start = datetime.utcnow()

    global _last_activity
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, json={})
            resp.raise_for_status()
            data = resp.json()
            status_val = data.get("status", "unknown")
            _last_run_status[name] = status_val
            duration = (datetime.utcnow() - start).total_seconds()
            logger.info("pipeline_done", pipeline=name, status=status_val,
                        duration_s=round(duration, 1))
            _last_activity = datetime.utcnow().isoformat()
            return status_val in ("success", "partial")
    except Exception as exc:
        logger.error("pipeline_error", pipeline=name, error=str(exc))
        _last_run_status[name] = "error"
        _last_activity = datetime.utcnow().isoformat()
        return False


async def run_ingestion_all() -> bool:
    """Run all ingestion sources concurrently."""
    results = await asyncio.gather(
        run_pipeline("karakeep"),
        run_pipeline("youtube"),
        run_pipeline("pdf"),
        run_pipeline("url"),
        return_exceptions=True,
    )
    for r in results:
        if isinstance(r, Exception):
            logger.error("ingestion_pipeline_exception", error=str(r))
    return any(r is True for r in results)


async def nightly_chain() -> None:
    """Full nightly pipeline chain."""
    global _running
    if _running:
        logger.warning("chain_already_running")
        return
    _running = True
    logger.info("nightly_chain_start")

    try:
        # Intelligence modules run independently but sequentially per SCHEDULE.md
        # Counter at 00:00, Orphan at 01:00
        await run_pipeline("counter")
        await asyncio.sleep(3600)  # 1-hour gap between intelligence modules
        await run_pipeline("orphan")

        # Ingestion chain — sequential with gating
        await run_ingestion_all()

        ok = await run_pipeline("enrichment")
        if not ok:
            logger.warning("enrichment_failed_skipping_chain")
            return

        ok = await run_pipeline("embedding")
        if not ok:
            logger.warning("embedding_failed_skipping_chain")
            return

        await run_pipeline("linking")
        await run_pipeline("toc")
        await run_pipeline("reconciler")
        await run_pipeline("vault-sync")

    except Exception as exc:
        logger.error("nightly_chain_error", error=str(exc))
    finally:
        _running = False
        logger.info("nightly_chain_complete")


async def partial_chain() -> None:
    """Daytime ingestion + processing (no intelligence layer)."""
    global _running
    if _running:
        return
    _running = True
    try:
        await run_ingestion_all()
        if await run_pipeline("enrichment"):
            if await run_pipeline("embedding"):
                await run_pipeline("linking")
    except Exception as exc:
        logger.error("partial_chain_error", error=str(exc))
    finally:
        _running = False


def _run_in_loop(coro) -> None:
    """Run a coroutine in a new event loop (called from schedule thread)."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(coro)
    loop.close()


def _schedule_jobs() -> None:
    """Set up the cron schedule."""
    schedule.every().day.at("00:00").do(lambda: _run_in_loop(nightly_chain()))
    schedule.every().day.at("06:00").do(lambda: _run_in_loop(partial_chain()))
    schedule.every().day.at("12:00").do(lambda: _run_in_loop(partial_chain()))
    schedule.every().day.at("18:00").do(lambda: _run_in_loop(partial_chain()))
    logger.info("schedule_configured")


def _scheduler_thread() -> None:
    """Run the schedule loop in a background thread."""
    _schedule_jobs()
    while True:
        schedule.run_pending()
        time.sleep(30)


if __name__ == "__main__":
    # Start scheduler in background thread
    t = threading.Thread(target=_scheduler_thread, daemon=True)
    t.start()
    logger.info("orchestrator_started")
    uvicorn.run(app, host="0.0.0.0", port=8000)
