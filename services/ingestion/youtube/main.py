"""YouTube ingestion service.

Extracts transcripts via yt-dlp, falls back to Whisper offline transcription.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime
from pathlib import Path

sys.path.insert(0, "/app")

import aiosqlite
import structlog
from fastapi import FastAPI
from pydantic import BaseModel

from shared.db import finish_pipeline_run, init_db, start_pipeline_run
from shared.models import HealthResponse, ItemStatus, RunRequest, RunResponse, SourceType
from shared.settings import settings
from shared.utils import content_hash, make_vault_filename, setup_logging

setup_logging("youtube")
logger = structlog.get_logger()

app = FastAPI(title="VIPORIA YouTube Ingestion")

_last_run: str | None = None

MAX_DURATION_SECONDS = 7200  # 2 hours — flag longer videos for manual review


class IngestURLRequest(BaseModel):
    url: str


@app.on_event("startup")
async def startup() -> None:
    await init_db(settings.pipeline_db_path)
    Path(settings.vault_path, "Raw").mkdir(parents=True, exist_ok=True)


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(service="youtube", last_run=_last_run)


@app.post("/ingest")
async def ingest_url(req: IngestURLRequest) -> dict:
    """Queue a YouTube URL for ingestion."""
    video_id = _extract_video_id(req.url)
    if not video_id:
        return {"status": "error", "message": "Not a valid YouTube URL"}

    chash = content_hash(video_id, "youtube")
    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        async with db.execute("SELECT id FROM items WHERE content_hash=?", (chash,)) as cur:
            if await cur.fetchone():
                return {"status": "skipped", "message": "Already in pipeline"}
        item_id = str(uuid.uuid4())
        await db.execute(
            """INSERT INTO items (id, source_id, source_type, url, title, status,
               parse_confidence, content_hash, fetched_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (item_id, video_id, "youtube", req.url, req.url, "raw", 0.0, chash,
             datetime.utcnow().isoformat()),
        )
        await db.commit()
    return {"status": "queued", "item_id": item_id}


@app.post("/run", response_model=RunResponse)
async def run(req: RunRequest) -> RunResponse:
    global _last_run
    run_id = await start_pipeline_run(settings.pipeline_db_path, "youtube")
    processed = failed = 0

    try:
        async with aiosqlite.connect(settings.pipeline_db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM items WHERE source_type='youtube' AND status='raw' LIMIT 10"
            ) as cur:
                rows = [dict(r) for r in await cur.fetchall()]

        for row in rows:
            try:
                result = await _process_video(row["url"] or row["source_id"])
                if result is None:
                    continue

                title, transcript, metadata = result
                filename = make_vault_filename("youtube", title)
                vault_path = str(Path("Raw") / filename)
                full_path = Path(settings.vault_path) / vault_path
                full_path.write_text(transcript, encoding="utf-8")

                async with aiosqlite.connect(settings.pipeline_db_path) as db:
                    await db.execute(
                        "UPDATE items SET title=?, vault_path=?, status='raw', "
                        "parse_confidence=?, fetched_at=? WHERE id=?",
                        (title, vault_path, 1.0, datetime.utcnow().isoformat(), row["id"]),
                    )
                    await db.commit()
                processed += 1
            except Exception as exc:
                logger.error("video_failed", url=row.get("url"), error=str(exc))
                async with aiosqlite.connect(settings.pipeline_db_path) as db:
                    await db.execute(
                        "UPDATE items SET status='failed', failed_reason=?, retry_count=retry_count+1 WHERE id=?",
                        (str(exc)[:500], row["id"]),
                    )
                    await db.commit()
                failed += 1

        _last_run = datetime.utcnow().isoformat()
        await finish_pipeline_run(
            settings.pipeline_db_path, run_id, "success", processed, failed
        )
        return RunResponse(run_id=run_id, pipeline="youtube", status="success",
                           items_processed=processed, items_failed=failed)
    except Exception as exc:
        logger.error("run_failed", error=str(exc))
        await finish_pipeline_run(
            settings.pipeline_db_path, run_id, "failed", 0, 0, str(exc)
        )
        return RunResponse(run_id=run_id, pipeline="youtube", status="failed",
                           error_summary=str(exc))


async def _process_video(url: str) -> tuple[str, str, dict] | None:
    """Download metadata and transcript/audio for a YouTube video."""
    video_id = _extract_video_id(url)
    if video_id:
        canonical_url = f"https://www.youtube.com/watch?v={video_id}"
    else:
        canonical_url = url  # Fall back to original if can't extract ID

    with tempfile.TemporaryDirectory() as tmpdir:
        # Get video metadata
        info = await asyncio.to_thread(_get_video_info, canonical_url, tmpdir)
        if not info:
            raise ValueError(f"Could not fetch video info for {url}")

        duration = info.get("duration", 0)
        if duration > MAX_DURATION_SECONDS:
            raise ValueError(f"Video too long ({duration}s > {MAX_DURATION_SECONDS}s)")

        title = info.get("title", url)
        channel = info.get("uploader", "Unknown")
        published = info.get("upload_date", "")
        if published and len(published) == 8:
            published = f"{published[:4]}-{published[4:6]}-{published[6:]}"

        # Try to get existing transcript first
        transcript = await asyncio.to_thread(_download_transcript, canonical_url, tmpdir)

        if not transcript:
            # Fall back to Whisper
            audio_path = await asyncio.to_thread(_download_audio, canonical_url, tmpdir)
            if audio_path:
                transcript = _transcribe_whisper(audio_path)

        if not transcript:
            raise ValueError("No transcript available and Whisper failed")

        # Build markdown
        md = f"# {title}\n\n"
        md += f"**Channel**: {channel}  \n"
        md += f"**Published**: {published}  \n"
        md += f"**URL**: {url}\n\n"
        md += "## Transcript\n\n"
        md += transcript

        return title, md, {"channel": channel, "published": published}


def _get_video_info(url: str, tmpdir: str) -> dict | None:
    try:
        result = subprocess.run(
            ["yt-dlp", "--dump-json", "--no-download", url],
            capture_output=True, text=True, timeout=30, cwd=tmpdir
        )
        if result.returncode == 0:
            return json.loads(result.stdout)
    except Exception as exc:
        logger.warning("video_info_failed", error=str(exc))
    return None


def _download_transcript(url: str, tmpdir: str) -> str | None:
    try:
        result = subprocess.run(
            ["yt-dlp", "--write-auto-sub", "--sub-lang", "en",
             "--skip-download", "--sub-format", "vtt", "-o", "%(id)s", url],
            capture_output=True, text=True, timeout=60, cwd=tmpdir
        )
        vtt_files = list(Path(tmpdir).glob("*.vtt"))
        if vtt_files:
            raw = vtt_files[0].read_text(encoding="utf-8")
            return _clean_vtt(raw)
    except Exception:
        pass
    return None


def _clean_vtt(vtt: str) -> str:
    """Strip VTT timing markers and deduplicate lines."""
    lines = []
    seen = set()
    for line in vtt.split("\n"):
        line = line.strip()
        if not line or "-->" in line or line.startswith("WEBVTT") or re.match(r"^\d+$", line):
            continue
        line = re.sub(r"<[^>]+>", "", line)
        if line and line not in seen:
            seen.add(line)
            lines.append(line)
    return " ".join(lines)


def _download_audio(url: str, tmpdir: str) -> str | None:
    try:
        result = subprocess.run(
            ["yt-dlp", "--extract-audio", "--audio-format", "mp3",
             "--audio-quality", "5", "-o", "audio.%(ext)s", url],
            capture_output=True, text=True, timeout=300, cwd=tmpdir
        )
        audio = list(Path(tmpdir).glob("audio.*"))
        return str(audio[0]) if audio else None
    except Exception as exc:
        logger.warning("audio_download_failed", error=str(exc))
    return None


def _transcribe_whisper(audio_path: str) -> str | None:
    try:
        import whisper
        model = whisper.load_model(settings.whisper_model_size, download_root="/models")
        result = model.transcribe(audio_path, language="en")
        os.unlink(audio_path)
        return result.get("text", "")
    except Exception as exc:
        logger.error("whisper_failed", error=str(exc))
        return None


def _extract_video_id(url: str) -> str | None:
    patterns = [
        r"(?:v=|youtu\.be/)([a-zA-Z0-9_-]{11})",
        r"(?:embed/)([a-zA-Z0-9_-]{11})",
    ]
    for p in patterns:
        m = re.search(p, url)
        if m:
            return m.group(1)
    return None
