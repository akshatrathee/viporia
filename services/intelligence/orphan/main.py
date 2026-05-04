"""Orphan Bridge Module.

Finds notes with zero inbound/outbound links, then:
1. Finds nearest linked neighbor via Qdrant
2. Looks for a bridge note that links to both
3. If no internal bridge, searches DuckDuckGo for bridging content
4. Generates 3-5 recommendations written to _Inbox/orphan-recommendations.md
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

setup_logging("orphan")
logger = structlog.get_logger()

app = FastAPI(title="VIPORIA Orphan Bridge")
_last_run: str | None = None


@app.on_event("startup")
async def startup() -> None:
    await init_db(settings.pipeline_db_path)
    Path(settings.vault_path, "_Inbox").mkdir(parents=True, exist_ok=True)


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(service="orphan", last_run=_last_run)


@app.post("/run", response_model=RunResponse)
async def run(req: RunRequest) -> RunResponse:
    global _last_run
    run_id = await start_pipeline_run(settings.pipeline_db_path, "orphan")
    processed = failed = 0
    total_cost = 0.0

    try:
        orphans = await _find_orphans()
        logger.info("orphans_found", count=len(orphans))

        if not orphans:
            _last_run = datetime.utcnow().isoformat()
            await finish_pipeline_run(settings.pipeline_db_path, run_id, "success", 0, 0)
            return RunResponse(run_id=run_id, pipeline="orphan", status="success")

        client = get_client()
        recommendations = []

        orphan_ids = {o["id"] for o in orphans}
        for orphan in orphans[:20]:
            try:
                rec, cost = await _generate_recommendation(orphan, client, orphan_ids)
                total_cost += cost
                if rec:
                    recommendations.append(rec)
                    if len(recommendations) >= settings.orphan_recommendations_max:
                        break
            except Exception as exc:
                logger.error("orphan_rec_failed", item=orphan.get("id"), error=str(exc))
                failed += 1

        await client.aclose()

        if recommendations:
            await _write_recommendations(recommendations)
            processed = len(recommendations)

        _last_run = datetime.utcnow().isoformat()
        await finish_pipeline_run(
            settings.pipeline_db_path, run_id, "success", processed, failed, cost_usd=total_cost
        )
        return RunResponse(run_id=run_id, pipeline="orphan", status="success",
                           items_processed=processed, items_failed=failed, cost_usd=total_cost)

    except Exception as exc:
        logger.error("orphan_run_failed", error=str(exc))
        await finish_pipeline_run(settings.pipeline_db_path, run_id, "failed", 0, 0, str(exc))
        return RunResponse(run_id=run_id, pipeline="orphan", status="failed", error_summary=str(exc))


async def _find_orphans() -> list[dict]:
    """Find notes with no inbound or outbound links."""
    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """SELECT * FROM items
               WHERE status='done'
               AND id NOT IN (SELECT source_note_id FROM links)
               AND id NOT IN (SELECT target_note_id FROM links)
               LIMIT 20"""
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def _generate_recommendation(orphan: dict, client, orphan_ids: set[str]) -> tuple[str | None, float]:
    """Generate a bridge recommendation for an orphan note."""
    vault_path = orphan.get("vault_path", "")
    note_file = Path(settings.vault_path) / vault_path
    if not note_file.exists():
        return None, 0.0

    content = note_file.read_text(encoding="utf-8")
    fm, body = parse_frontmatter(content)
    summary = fm.get("summary", body[:300])
    tags = fm.get("tags", [])
    entities = fm.get("entities", {})
    orphan_stem = Path(vault_path).stem

    orphan_vector = await embed_single(settings.model_embed, summary)

    # Find nearest linked neighbor (exclude other orphans)
    all_orphan_ids = orphan_ids
    neighbors = await search_chunks(client, orphan_vector, limit=20, score_threshold=0.5)

    neighbor = None
    bridge = None
    neighbor_payload = None

    for hit in neighbors:
        payload = hit.payload
        note_id = payload.get("note_id")
        if not note_id or note_id == orphan["id"] or note_id in all_orphan_ids:
            continue
        # Check this note has links
        async with aiosqlite.connect(settings.pipeline_db_path) as db:
            async with db.execute(
                "SELECT COUNT(*) FROM links WHERE source_note_id=? OR target_note_id=?",
                (note_id, note_id),
            ) as cur:
                row = await cur.fetchone()
                link_count = row[0] if row else 0
        if link_count > 0:
            neighbor = note_id
            neighbor_payload = payload
            break

    if not neighbor:
        logger.info("no_neighbor_found", orphan=orphan["id"])
        return None, 0.0

    # Look for bridge candidate: note linked to neighbor with similarity to orphan
    bridge_note = None
    bridge_payload = None
    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """SELECT DISTINCT target_note_id as nid FROM links WHERE source_note_id=?
               UNION SELECT DISTINCT source_note_id as nid FROM links WHERE target_note_id=?""",
            (neighbor, neighbor),
        ) as cur:
            linked_ids = [r["nid"] for r in await cur.fetchall() if r["nid"] != orphan["id"]]

    if linked_ids:
        best_score = 0.0
        # Search for orphan's vector across all notes in the linked set
        all_candidates = await search_chunks(client, orphan_vector, limit=30, score_threshold=0.3)
        for hit in all_candidates:
            note_id_hit = hit.payload.get("note_id")
            if note_id_hit in set(linked_ids) and hit.score > best_score:
                best_score = hit.score
                bridge_note = note_id_hit
                bridge_payload = hit.payload

    # If no internal bridge, try web search
    web_source = None
    if not bridge_note:
        topics = entities.get("topics", tags)[:3]
        query = " ".join(topics) + " " + summary[:100]
        try:
            web_results = _web_search(query)
            if web_results:
                web_source = web_results[0]
        except Exception as exc:
            logger.warning("web_search_failed", error=str(exc))

    # Build recommendation markdown
    neighbor_title = neighbor_payload.get("title", neighbor) if neighbor_payload else neighbor
    neighbor_stem = None
    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT vault_path, title FROM items WHERE id=?", (neighbor,)) as cur:
            nrow = await cur.fetchone()
            if nrow:
                neighbor_stem = Path(nrow["vault_path"]).stem
                neighbor_title = nrow["title"] or neighbor_title

    orphan_title = fm.get("title", orphan_stem)

    md_parts = [
        f"### Recommendation: Orphan — {orphan_title}",
        f"**Orphan**: [[{orphan_stem}]] — {orphan_title}",
        f"**Nearest linked note**: [[{neighbor_stem or neighbor}]] — {neighbor_title}",
    ]

    why_text = ""
    cost = 0.0

    if bridge_note and bridge_payload:
        bridge_title = bridge_payload.get("title", bridge_note)
        bridge_stem = None
        async with aiosqlite.connect(settings.pipeline_db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT vault_path, title FROM items WHERE id=?", (bridge_note,)) as cur:
                brow = await cur.fetchone()
                if brow:
                    bridge_stem = Path(brow["vault_path"]).stem
                    bridge_title = brow["title"] or bridge_title

        md_parts.append(f"**Bridge note**: [[{bridge_stem or bridge_note}]] — {bridge_title}")

        resp, cost = await chat_complete(
            model=settings.model_orphan,
            messages=[{
                "role": "user",
                "content": f"""Orphan note summary: {summary[:300]}
Neighbor note summary: {neighbor_payload.get('text', '')[:300] if neighbor_payload else ''}
Bridge note summary: {bridge_payload.get('text', '')[:300]}

In 2-3 sentences, explain why reading the bridge note would connect the orphan note
to the broader knowledge graph. Be specific about the conceptual connection."""
            }],
            temperature=0.3,
            max_tokens=256,
        )
        why_text = resp.strip()
    elif web_source:
        md_parts.append(f"**Suggested web source**: {web_source.get('href', '')} — {web_source.get('title', '')}")
        why_text = f"External source found via web search that may bridge this topic to the knowledge graph."

    if why_text:
        md_parts.append(f"\n**Why**: {why_text}")

    md_parts.append("\n*[Approve and add to vault] [Skip] [Search for more]*")

    rec_md = "\n".join(md_parts)

    # Store in DB
    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        await db.execute(
            """INSERT INTO recommendations
               (id, rec_type, status, orphan_note_id, bridge_note_id, content_md, generated_at)
               VALUES (?,?,?,?,?,?,?)""",
            (str(uuid.uuid4()), "orphan_bridge", "pending",
             orphan["id"], bridge_note, rec_md, datetime.utcnow().isoformat()),
        )
        await db.commit()

    return rec_md, cost


def _web_search(query: str) -> list[dict]:
    """Search DuckDuckGo for bridging content."""
    try:
        from duckduckgo_search import DDGS
        results = DDGS().text(query, max_results=settings.web_search_max_results)
        return list(results)
    except Exception as exc:
        logger.warning("ddg_search_failed", error=str(exc))
        return []


async def _write_recommendations(recommendations: list[str]) -> None:
    """Write/append recommendations to _Inbox/orphan-recommendations.md."""
    inbox_file = Path(settings.vault_path) / "_Inbox" / "orphan-recommendations.md"
    now = datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")
    header = f"# Orphan Bridge Recommendations\n*Generated: {now} | {len(recommendations)} recommendations*\n\n---\n\n"

    existing = ""
    if inbox_file.exists():
        existing = inbox_file.read_text(encoding="utf-8")

    new_section = header + "\n\n---\n\n".join(recommendations)
    if existing:
        new_section += "\n\n---\n\n**Previous recommendations:**\n\n" + existing

    inbox_file.write_text(new_section, encoding="utf-8")
