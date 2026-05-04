"""Vault Writer and rclone Sync service.

Provides:
- /health — service status
- /run — trigger rclone sync to Google Drive
- /sync — explicit sync endpoint

The vault write operations happen in-process by other services that mount
the vault_data volume. This service solely manages:
1. Vault directory structure initialization
2. rclone sync to Google Drive (triggered after pipeline runs)
3. _meta/pipeline-log.md generation
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, "/app")

import aiosqlite
import structlog
from fastapi import FastAPI

from shared.db import get_last_run, init_db
from shared.models import HealthResponse, RunRequest, RunResponse
from shared.settings import settings
from shared.utils import setup_logging

setup_logging("vault")
logger = structlog.get_logger()

app = FastAPI(title="VIPORIA Vault Service")
_last_run: str | None = None

VAULT_FOLDERS = ["Raw", "Inbox", "Processed", "Linked", "_Inbox", "_meta", "Khoj"]
PIPELINES = [
    "karakeep", "youtube", "pdf", "url", "enrichment",
    "embedding", "linking", "toc", "orphan", "counter", "reconciler",
]


@app.on_event("startup")
async def startup() -> None:
    await init_db(settings.pipeline_db_path)
    _init_vault_structure()


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(service="vault", last_run=_last_run)


@app.post("/run", response_model=RunResponse)
async def run(req: RunRequest) -> RunResponse:
    """Trigger rclone sync and update pipeline-log.md."""
    global _last_run

    try:
        await _write_pipeline_log()

        if settings.vault_sync_after_write:
            result = _run_rclone_sync()
            status = "success" if result else "partial"
        else:
            status = "success"

        _last_run = datetime.utcnow().isoformat()
        return RunResponse(run_id="vault-sync", pipeline="vault-sync", status=status)

    except Exception as exc:
        logger.error("vault_sync_failed", error=str(exc))
        return RunResponse(run_id="vault-sync", pipeline="vault-sync",
                           status="failed", error_summary=str(exc))


@app.post("/sync")
async def sync() -> dict:
    """Explicit rclone sync trigger."""
    success = _run_rclone_sync()
    return {"status": "success" if success else "failed", "synced_at": datetime.utcnow().isoformat()}


def _init_vault_structure() -> None:
    """Ensure all required vault folders exist."""
    vault = Path(settings.vault_path)
    for folder in VAULT_FOLDERS:
        (vault / folder).mkdir(parents=True, exist_ok=True)
    logger.info("vault_initialized", path=settings.vault_path)


def _run_rclone_sync() -> bool:
    """Run rclone sync from vault to Google Drive. Returns True on success."""
    if not settings.vault_rclone_remote:
        logger.warning("rclone_remote_not_configured")
        return False

    cmd = [
        "rclone", "sync",
        settings.vault_path,
        settings.vault_rclone_remote,
        "--transfers", "8",
        "--checkers", "8",
        "--contimeout", "60s",
        "--timeout", "300s",
        "--retries", "3",
        "--low-level-retries", "10",
        "--log-level", "INFO",
    ]

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if result.returncode == 0:
            logger.info("rclone_sync_success")
            return True
        else:
            logger.error("rclone_sync_failed", stderr=result.stderr[:500])
            return False
    except subprocess.TimeoutExpired:
        logger.error("rclone_sync_timeout")
        return False
    except FileNotFoundError:
        logger.error("rclone_not_found")
        return False


async def _write_pipeline_log() -> None:
    """Write last-run status for all pipelines to _meta/pipeline-log.md."""
    lines = [
        "# VIPORIA Pipeline Log",
        f"*Generated: {datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}*",
        "",
        "| Pipeline | Last Run | Status | Processed | Failed | Cost USD |",
        "|----------|----------|--------|-----------|--------|----------|",
    ]

    for pipeline in PIPELINES:
        run = await get_last_run(settings.pipeline_db_path, pipeline)
        if run:
            lines.append(
                f"| {pipeline} | {run.get('completed_at', '')[:16]} | "
                f"{run.get('status', '-')} | {run.get('items_processed', 0)} | "
                f"{run.get('items_failed', 0)} | ${run.get('cost_usd', 0):.4f} |"
            )
        else:
            lines.append(f"| {pipeline} | — | never run | — | — | — |")

    log_file = Path(settings.vault_path) / "_meta" / "pipeline-log.md"
    log_file.write_text("\n".join(lines), encoding="utf-8")
