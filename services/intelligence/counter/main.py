"""Counter-Signal Module.

Finds high-confidence belief nodes (7+ inbound links, tagged 'thesis'/'conclusion',
or echo-chamber clusters), generates steelman counter-positions, and writes to
_Inbox/counter-signals.md for human review.
"""

from __future__ import annotations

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
from shared.utils import parse_frontmatter, setup_logging

setup_logging("counter")
logger = structlog.get_logger()

app = FastAPI(title="VIPORIA Counter-Signal")
_last_run: str | None = None

THESIS_EXTRACTION_PROMPT = """In one sentence, what is the central claim or thesis of this note?
Note summary: {summary}
Note content excerpt: {excerpt}
Respond with ONLY the thesis sentence, nothing else."""

STEELMAN_PROMPT = """You are a critical thinking assistant. Generate a steelman (strongest possible version) of a counter-position.

Thesis: {thesis}

Counter-evidence found: {counter_evidence}

Write a 3-sentence steelman of the counter-position.
Rules:
- Present the STRONGEST version of the disagreement
- Do NOT strawman — engage with the best form of the argument
- Be specific, not vague
- Do not hedge excessively

Respond with the 3-sentence steelman only."""


@app.on_event("startup")
async def startup() -> None:
    await init_db(settings.pipeline_db_path)
    Path(settings.vault_path, "_Inbox").mkdir(parents=True, exist_ok=True)


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(service="counter", last_run=_last_run)


@app.post("/run", response_model=RunResponse)
async def run(req: RunRequest) -> RunResponse:
    global _last_run
    run_id = await start_pipeline_run(settings.pipeline_db_path, "counter")
    processed = failed = 0
    total_cost = 0.0

    try:
        candidates = await _find_high_confidence_notes()
        logger.info("counter_candidates", count=len(candidates))

        client = get_client()
        signals = []

        for candidate in candidates[:5]:
            try:
                signal, cost = await _generate_counter_signal(candidate, client)
                total_cost += cost
                if signal:
                    signals.append(signal)
                    if len(signals) >= settings.counter_signals_max:
                        break
            except Exception as exc:
                logger.error("counter_signal_failed", item=candidate.get("id"), error=str(exc))
                failed += 1

        await client.aclose()

        if signals:
            await _write_signals(signals)
            processed = len(signals)

        _last_run = datetime.utcnow().isoformat()
        await finish_pipeline_run(
            settings.pipeline_db_path, run_id, "success", processed, failed, cost_usd=total_cost
        )
        return RunResponse(run_id=run_id, pipeline="counter", status="success",
                           items_processed=processed, items_failed=failed, cost_usd=total_cost)

    except Exception as exc:
        logger.error("counter_run_failed", error=str(exc))
        await finish_pipeline_run(settings.pipeline_db_path, run_id, "failed", 0, 0, str(exc))
        return RunResponse(run_id=run_id, pipeline="counter", status="failed", error_summary=str(exc))


async def _find_high_confidence_notes() -> list[dict]:
    """Find notes that represent strong/high-confidence beliefs."""
    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        db.row_factory = aiosqlite.Row
        # Notes with 7+ inbound links
        async with db.execute(
            """SELECT i.*, COUNT(l.id) as inbound_count
               FROM items i
               JOIN links l ON l.target_note_id = i.id
               WHERE i.status='done'
               GROUP BY i.id
               HAVING inbound_count >= 7
               ORDER BY inbound_count DESC
               LIMIT 10"""
        ) as cur:
            by_links = [dict(r) for r in await cur.fetchall()]

    # Also check for thesis/conclusion tags by reading vault files
    thesis_notes = []
    processed_path = Path(settings.vault_path) / "Processed"
    if processed_path.exists():
        for md_file in list(processed_path.glob("*.md"))[:100]:
            try:
                content = md_file.read_text(encoding="utf-8")
                fm, _ = parse_frontmatter(content)
                tags = [t.lower() for t in fm.get("tags", [])]
                if "thesis" in tags or "conclusion" in tags:
                    thesis_notes.append({
                        "id": fm.get("viporia_id", ""),
                        "vault_path": str(Path("Processed") / md_file.name),
                        "title": fm.get("title", md_file.stem),
                        "inbound_count": 0,
                        "_fm": fm,
                    })
            except Exception:
                pass

    # Merge, deduplicate by id
    seen = set()
    combined = []
    for note in by_links + thesis_notes:
        nid = note.get("id")
        if nid and nid not in seen:
            seen.add(nid)
            combined.append(note)

    return combined[:10]


async def _generate_counter_signal(candidate: dict, client) -> tuple[str | None, float]:
    """Generate a counter-signal for a high-confidence note."""
    vault_path = candidate.get("vault_path", "")
    note_file = Path(settings.vault_path) / vault_path
    if not note_file.exists():
        return None, 0.0

    content = note_file.read_text(encoding="utf-8")
    fm, body = parse_frontmatter(content)
    summary = fm.get("summary", body[:300])
    title = fm.get("title", Path(vault_path).stem)
    note_stem = Path(vault_path).stem
    inbound_count = candidate.get("inbound_count", 0)

    # Extract thesis
    thesis_resp, cost1 = await chat_complete(
        model=settings.model_counter,
        messages=[{
            "role": "user",
            "content": THESIS_EXTRACTION_PROMPT.format(
                summary=summary[:300], excerpt=body[:500]
            ),
        }],
        temperature=0.1,
        max_tokens=150,
    )
    thesis = thesis_resp.strip()

    # Search vault for counter-evidence
    counter_vector = await embed_single(
        settings.model_embed, f"arguments against {thesis}"
    )
    counter_hits = await search_chunks(client, counter_vector, limit=5, score_threshold=0.5)
    counter_note_id = candidate.get("id")
    internal_evidence = [
        h.payload.get("text", "")[:300]
        for h in counter_hits
        if h.payload.get("note_id") != counter_note_id and h.score > 0.6
    ]

    counter_evidence = ""
    source_url = None

    if internal_evidence:
        counter_evidence = "\n".join(internal_evidence[:2])
    else:
        # Web search fallback
        query = f"{thesis} criticism counterargument"
        results = _web_search(query)
        if results:
            web_result = results[0]
            counter_evidence = f"{web_result.get('title', '')} — {web_result.get('body', '')[:400]}"
            source_url = web_result.get("href")

    if not counter_evidence:
        return None, cost1

    # Generate steelman
    steelman_resp, cost2 = await chat_complete(
        model=settings.model_counter,
        messages=[{
            "role": "user",
            "content": STEELMAN_PROMPT.format(
                thesis=thesis, counter_evidence=counter_evidence
            ),
        }],
        temperature=0.4,
        max_tokens=400,
    )
    steelman = steelman_resp.strip()

    # Score signal strength
    strength = 0.7  # Default for web-sourced signals
    if internal_evidence:
        strength = 0.85  # Higher for vault-sourced

    if strength < 0.5:
        return None, cost1 + cost2

    confidence_label = "very high" if inbound_count >= 12 else "high" if inbound_count >= 7 else "medium"

    md_parts = [
        f"### Counter-Signal: {title}",
        f"**Thesis**: [[{note_stem}]] — {title}",
        f"*Inbound links: {inbound_count} | Confidence: {confidence_label}*",
        "",
        f"**Counter-position**{' (<' + source_url + '>)' if source_url else ''}:",
        counter_evidence[:400],
        "",
        f"**Steelman**: {steelman}",
        "",
        "*[Add counter-note to vault] [Dismiss] [Research further]*",
    ]

    rec_md = "\n".join(md_parts)

    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        await db.execute(
            """INSERT INTO recommendations
               (id, rec_type, status, thesis_note_id, content_md, source_url, generated_at)
               VALUES (?,?,?,?,?,?,?)""",
            (str(uuid.uuid4()), "counter_signal", "pending",
             candidate.get("id"), rec_md, source_url, datetime.utcnow().isoformat()),
        )
        await db.commit()

    return rec_md, cost1 + cost2


def _web_search(query: str) -> list[dict]:
    """Search DuckDuckGo for counter-evidence."""
    try:
        from duckduckgo_search import DDGS
        results = DDGS().text(query, max_results=settings.web_search_max_results)
        return list(results)
    except Exception as exc:
        logger.warning("ddg_search_failed", error=str(exc))
        return []


async def _write_signals(signals: list[str]) -> None:
    """Write/append counter-signals to _Inbox/counter-signals.md."""
    signals_file = Path(settings.vault_path) / "_Inbox" / "counter-signals.md"
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")
    header = f"# Counter-Signal Report\n*Generated: {now} | {len(signals)} counter-signals*\n\n---\n\n"

    existing = ""
    if signals_file.exists():
        existing = signals_file.read_text(encoding="utf-8")

    new_section = header + "\n\n---\n\n".join(signals)
    if existing:
        new_section += "\n\n---\n\n**Previous signals:**\n\n" + existing

    signals_file.write_text(new_section, encoding="utf-8")
