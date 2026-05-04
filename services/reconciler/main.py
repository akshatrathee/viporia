"""Reconciler service.

Nightly sync check between Qdrant and Obsidian vault:
- Notes in vault but not Qdrant → re-queue for embedding
- Notes in Qdrant but not vault → delete from Qdrant
- Low-quality note flagging
- Orphan cluster culling
- Weekly Claude API link review (Sunday runs)
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, "/app")

import aiosqlite
import structlog
from fastapi import FastAPI
from qdrant_client.models import FieldCondition, Filter, MatchValue

from shared.db import finish_pipeline_run, init_db, start_pipeline_run
from shared.models import HealthResponse, RunRequest, RunResponse
from shared.qdrant_client import delete_by_note_id, get_client
from shared.settings import settings
from shared.utils import parse_frontmatter, setup_logging

setup_logging("reconciler")
logger = structlog.get_logger()

app = FastAPI(title="VIPORIA Reconciler")
_last_run: str | None = None

LOW_QUALITY_THRESHOLD = 0.3


@app.on_event("startup")
async def startup() -> None:
    await init_db(settings.pipeline_db_path)
    Path(settings.vault_path, "_meta").mkdir(parents=True, exist_ok=True)


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(service="reconciler", last_run=_last_run)


@app.post("/run", response_model=RunResponse)
async def run(req: RunRequest) -> RunResponse:
    global _last_run
    run_id = await start_pipeline_run(settings.pipeline_db_path, "reconciler")
    processed = failed = 0
    total_cost = 0.0
    report_lines: list[str] = []

    try:
        is_sunday = datetime.now(timezone.utc).weekday() == 6

        # 1. Vault ↔ Qdrant sync check
        re_queued, deleted = await _sync_check(report_lines)
        processed += re_queued + deleted

        # 2. Orphan cluster culling
        culled = await _cull_orphan_clusters(report_lines)

        # 3. Quality audit
        flagged = await _quality_audit(report_lines)

        # 4. Weekly Claude API link review (Sunday only)
        if is_sunday:
            cost = await _weekly_link_review(report_lines)
            total_cost += cost

        # Write sync status report
        await _write_sync_status(report_lines)

        _last_run = datetime.utcnow().isoformat()
        await finish_pipeline_run(
            settings.pipeline_db_path, run_id, "success", processed, failed, cost_usd=total_cost
        )
        return RunResponse(run_id=run_id, pipeline="reconciler", status="success",
                           items_processed=processed, items_failed=failed, cost_usd=total_cost)

    except Exception as exc:
        logger.error("reconciler_failed", error=str(exc))
        await finish_pipeline_run(settings.pipeline_db_path, run_id, "failed", 0, 0, str(exc))
        return RunResponse(run_id=run_id, pipeline="reconciler", status="failed",
                           error_summary=str(exc))


async def _sync_check(report: list[str]) -> tuple[int, int]:
    """Check vault ↔ Qdrant consistency. Returns (re_queued, deleted)."""
    report.append("## Vault ↔ Qdrant Sync Check")

    # Collect all vault note IDs
    vault_note_ids: set[str] = set()
    for folder in ["Processed", "Linked"]:
        folder_path = Path(settings.vault_path) / folder
        if not folder_path.exists():
            continue
        for md_file in folder_path.glob("*.md"):
            try:
                content = md_file.read_text(encoding="utf-8")
                fm, _ = parse_frontmatter(content)
                note_id = fm.get("viporia_id")
                if note_id:
                    vault_note_ids.add(note_id)
            except Exception:
                pass

    # Collect all note IDs in Qdrant
    client = get_client()
    qdrant_note_ids: set[str] = set()
    try:
        offset = None
        while True:
            scroll_result = await client.scroll(
                collection_name=settings.qdrant_collection,
                limit=1000,
                offset=offset,
                with_payload=["note_id"],
            )
            points = scroll_result[0]
            next_offset = scroll_result[1]
            for point in points:
                note_id = point.payload.get("note_id") if point.payload else None
                if note_id:
                    qdrant_note_ids.add(note_id)
            if next_offset is None:
                break
            offset = next_offset
    finally:
        await client.aclose()

    # In vault but not Qdrant → re-queue
    missing_from_qdrant = vault_note_ids - qdrant_note_ids
    re_queued = 0
    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        for note_id in missing_from_qdrant:
            await db.execute(
                "UPDATE items SET status='embedding' WHERE id=? AND status='done'",
                (note_id,),
            )
            re_queued += 1
        await db.commit()

    # In Qdrant but not vault → delete from Qdrant
    stale_in_qdrant = qdrant_note_ids - vault_note_ids
    deleted = 0
    if stale_in_qdrant:
        client = get_client()
        try:
            for note_id in stale_in_qdrant:
                await delete_by_note_id(client, note_id)
                async with aiosqlite.connect(settings.pipeline_db_path) as db:
                    await db.execute("DELETE FROM links WHERE source_note_id=? OR target_note_id=?",
                                     (note_id, note_id))
                    await db.commit()
                deleted += 1
        finally:
            await client.aclose()

    report.append(f"- Vault notes: {len(vault_note_ids)}")
    report.append(f"- Qdrant notes: {len(qdrant_note_ids)}")
    report.append(f"- Re-queued for embedding: {re_queued}")
    report.append(f"- Deleted from Qdrant (stale): {deleted}")
    return re_queued, deleted


async def _cull_orphan_clusters(report: list[str]) -> int:
    """Remove clusters with no member notes."""
    report.append("\n## Cluster Audit")
    culled = 0
    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """SELECT c.id, c.name FROM clusters c
               LEFT JOIN cluster_members cm ON c.id = cm.cluster_id
               WHERE cm.cluster_id IS NULL"""
        ) as cur:
            empty = [dict(r) for r in await cur.fetchall()]

        for cluster in empty:
            await db.execute("DELETE FROM clusters WHERE id=?", (cluster["id"],))
            # Delete cluster index note
            safe_name = cluster["name"].replace("/", "-").replace("..", "-").replace(" ", "-").lower()
            cluster_file = Path(settings.vault_path) / "Linked" / f"_cluster-{safe_name}.md"
            # Verify no path traversal
            try:
                cluster_file.relative_to(Path(settings.vault_path) / "Linked")
            except ValueError:
                logger.warning("path_traversal_attempt", cluster_name=cluster["name"])
                continue
            if cluster_file.exists():
                cluster_file.unlink()
            culled += 1
            report.append(f"- Culled empty cluster: {cluster['name']}")

        await db.commit()

    report.append(f"- Total clusters culled: {culled}")
    return culled


async def _quality_audit(report: list[str]) -> int:
    """Flag low-quality notes in confidence report."""
    report.append("\n## Quality Audit")
    low_quality = []
    perm_failed = []

    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM items WHERE parse_confidence < ? AND status='done'",
            (LOW_QUALITY_THRESHOLD,),
        ) as cur:
            low_quality = [dict(r) for r in await cur.fetchall()]

        # Mark permanently failed items
        async with db.execute(
            "SELECT * FROM items WHERE retry_count >= 5 AND status != 'done'"
        ) as cur:
            perm_failed = [dict(r) for r in await cur.fetchall()]

        for item in perm_failed:
            await db.execute(
                "UPDATE items SET status='failed', failed_reason='Max retries exceeded' WHERE id=?",
                (item["id"],),
            )
        await db.commit()

    report.append(f"- Low quality notes (score < {LOW_QUALITY_THRESHOLD}): {len(low_quality)}")
    report.append(f"- Permanently failed items: {len(perm_failed)}")

    if low_quality:
        conf_lines = [
            "# VIPORIA Confidence Report",
            f"*Generated: {datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}*",
            f"*{len(low_quality)} low-quality notes flagged*",
            "",
            "| Note | Source | Quality | Reason |",
            "|------|--------|---------|--------|",
        ]
        for item in low_quality:
            conf_lines.append(
                f"| {item.get('title', item['id'])[:50]} | {item['source_type']} | "
                f"{item['parse_confidence']:.2f} | Low confidence parse |"
            )
        conf_file = Path(settings.vault_path) / "_meta" / "confidence-report.md"
        conf_file.write_text("\n".join(conf_lines), encoding="utf-8")

    return len(low_quality)


async def _weekly_link_review(report: list[str]) -> float:
    """Use Claude API to review flagged low-confidence links. Returns cost."""
    report.append("\n## Weekly Link Review (Claude API)")

    if not settings.anthropic_api_key:
        report.append("- Skipped: ANTHROPIC_API_KEY not configured")
        return 0.0

    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """SELECT l.*,
                      sa.title as source_title, sa.vault_path as source_path,
                      ta.title as target_title, ta.vault_path as target_path
               FROM links l
               JOIN items sa ON l.source_note_id = sa.id
               JOIN items ta ON l.target_note_id = ta.id
               WHERE l.review_needed=1 AND l.reviewed_at IS NULL
               LIMIT 50"""
        ) as cur:
            flagged = [dict(r) for r in await cur.fetchall()]

    if not flagged:
        report.append("- No links flagged for review")
        return 0.0

    # Check weekly budget
    now = datetime.utcnow()
    week_start = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    async with aiosqlite.connect(settings.pipeline_db_path) as db:
        async with db.execute(
            "SELECT SUM(cost_usd) FROM pipeline_runs WHERE started_at >= ? AND status='success'",
            (week_start.isoformat(),),
        ) as cur:
            row = await cur.fetchone()
            week_cost = row[0] or 0.0

    if week_cost >= settings.claude_weekly_budget_usd:
        report.append(
            f"- Skipped: weekly budget exhausted "
            f"(${week_cost:.2f}/${settings.claude_weekly_budget_usd:.2f})"
        )
        return 0.0

    import anthropic
    client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
    total_cost = 0.0
    reviewed = 0

    # Build batch prompt
    link_descriptions = []
    for link in flagged[:20]:
        link_descriptions.append(
            f"Link {link['id'][:8]}:\n"
            f"  Source: {link.get('source_title', link['source_note_id'])}\n"
            f"  Target: {link.get('target_title', link['target_note_id'])}\n"
            f"  Current reason: {link.get('link_reason', 'none')}\n"
            f"  Confidence: {link.get('confidence', 0):.2f}"
        )

    batch_prompt = (
        "Review these knowledge graph links and for each one respond with:\n"
        "- link_id: (first 8 chars)\n"
        "- valid: true/false\n"
        "- confidence: 0.0-1.0\n"
        "- reason: one sentence\n\n"
        + "\n\n".join(link_descriptions)
        + "\n\nRespond as a JSON array."
    )

    try:
        response = client.messages.create(
            model="claude-haiku-4-5",
            max_tokens=2000,
            messages=[{"role": "user", "content": batch_prompt}],
        )
        cost_estimate = (
            response.usage.input_tokens * 0.00000025 +
            response.usage.output_tokens * 0.00000125
        )
        total_cost = cost_estimate

        try:
            review_results = json.loads(response.content[0].text)
            async with aiosqlite.connect(settings.pipeline_db_path) as db:
                for result in review_results:
                    lid_prefix = result.get("link_id", "")
                    for link in flagged:
                        if link["id"].startswith(lid_prefix):
                            new_conf = float(result.get("confidence", link["confidence"]))
                            new_reason = result.get("reason", link.get("link_reason", ""))
                            await db.execute(
                                """UPDATE links SET confidence=?, link_reason=?,
                                   review_needed=0, reviewed_at=? WHERE id=?""",
                                (new_conf, new_reason, datetime.utcnow().isoformat(), link["id"]),
                            )
                            reviewed += 1
                            break
                await db.commit()
        except Exception as exc:
            logger.warning("link_review_parse_failed", error=str(exc))

    except Exception as exc:
        logger.error("claude_api_failed", error=str(exc))

    report.append(f"- Links reviewed: {reviewed}")
    report.append(f"- API cost: ${total_cost:.4f}")
    return total_cost


async def _write_sync_status(report_lines: list[str]) -> None:
    """Write reconciliation report to _meta/sync-status.md."""
    content = [
        "# VIPORIA Sync Status",
        f"*Last reconciliation: {datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}*",
        "",
    ] + report_lines
    sync_file = Path(settings.vault_path) / "_meta" / "sync-status.md"
    sync_file.write_text("\n".join(content), encoding="utf-8")
