"""TOC Engine service.

Reads all processed note frontmatter, clusters by tags/entities,
generates cluster summaries via Qwen3-14B, writes _TOC.md and
Linked/ cluster index notes. Also upserts cluster summaries to
viporia_toc Qdrant collection for two-stage RAG.
"""

from __future__ import annotations

import sys
import uuid
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, "/app")

import aiosqlite
import structlog
from fastapi import FastAPI
from qdrant_client.models import PointStruct

from shared.db import finish_pipeline_run, init_db, start_pipeline_run
from shared.litellm_client import chat_complete, embed_single, parse_json_response
from shared.models import HealthResponse, RunRequest, RunResponse
from shared.qdrant_client import ensure_collections, get_client
from shared.settings import settings
from shared.utils import parse_frontmatter, render_frontmatter, setup_logging

setup_logging("toc")
logger = structlog.get_logger()

app = FastAPI(title="VIPORIA TOC Engine")
_last_run: str | None = None

CLUSTER_SUMMARY_SYSTEM = """You are a knowledge graph assistant. Given a list of note summaries and key entities,
write a 2-sentence description of what this cluster of notes is collectively about.
Respond ONLY with valid JSON."""

CLUSTER_SUMMARY_TEMPLATE = """Cluster name: {name}
Note summaries:
{summaries}

Key entities across notes: {entities}

Respond with JSON: {{"summary": "2-sentence description of what this cluster is about"}}"""


@app.on_event("startup")
async def startup() -> None:
    await init_db(settings.pipeline_db_path)
    client = get_client()
    await ensure_collections(client)
    await client.aclose()
    Path(settings.vault_path, "Linked").mkdir(parents=True, exist_ok=True)
    Path(settings.vault_path, "_meta").mkdir(parents=True, exist_ok=True)


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(service="toc", last_run=_last_run)


@app.post("/run", response_model=RunResponse)
async def run(req: RunRequest) -> RunResponse:
    global _last_run
    run_id = await start_pipeline_run(settings.pipeline_db_path, "toc")
    processed = failed = 0
    total_cost = 0.0

    try:
        notes = _read_all_processed_notes()
        logger.info("toc_notes_loaded", count=len(notes))

        if not notes:
            _last_run = datetime.utcnow().isoformat()
            await finish_pipeline_run(settings.pipeline_db_path, run_id, "success", 0, 0)
            return RunResponse(run_id=run_id, pipeline="toc", status="success")

        clusters = _cluster_notes(notes)
        logger.info("toc_clusters", count=len(clusters))

        client = get_client()
        toc_lines = [
            "# VIPORIA Knowledge Graph",
            f"*Last updated: {datetime.utcnow().strftime('%Y-%m-%d %H:%M')} | "
            f"{len(notes)} notes | {len(clusters)} clusters*",
            "",
            "---",
            "",
        ]

        async with aiosqlite.connect(settings.pipeline_db_path) as db:
            # Clear old cluster memberships
            await db.execute("DELETE FROM cluster_members")
            await db.commit()

            toc_points: list[PointStruct] = []

            for cluster_name, cluster_notes in sorted(
                clusters.items(), key=lambda x: -len(x[1])
            ):
                try:
                    cluster_id = await _get_or_create_cluster(db, cluster_name)
                    key_entities = _extract_key_entities(cluster_notes)
                    top_notes = sorted(
                        cluster_notes, key=lambda n: n.get("quality_score", 0), reverse=True
                    )[:10]

                    # Generate cluster summary via LLM
                    summaries_text = "\n".join(
                        f"- {n.get('summary', n.get('title', ''))[:200]}"
                        for n in top_notes
                    )
                    entities_text = ", ".join(key_entities[:8])

                    resp, cost = await chat_complete(
                        model=settings.model_toc,
                        messages=[
                            {"role": "system", "content": CLUSTER_SUMMARY_SYSTEM},
                            {"role": "user", "content": CLUSTER_SUMMARY_TEMPLATE.format(
                                name=cluster_name,
                                summaries=summaries_text[:2000],
                                entities=entities_text,
                            )},
                        ],
                        temperature=0.1,
                        max_tokens=256,
                    )
                    total_cost += cost
                    cluster_data = parse_json_response(resp)
                    cluster_summary = cluster_data.get("summary", f"Notes about {cluster_name}.")

                    # Update cluster in DB
                    now = datetime.utcnow().isoformat()
                    await db.execute(
                        """UPDATE clusters SET name=?, key_entities=?, note_count=?, last_updated=?
                           WHERE id=?""",
                        (cluster_name, str(key_entities), len(cluster_notes),
                         now, cluster_id),
                    )

                    # Add cluster members
                    for note in cluster_notes:
                        note_id = note.get("viporia_id")
                        if note_id:
                            await db.execute(
                                "INSERT OR IGNORE INTO cluster_members (cluster_id, note_id) VALUES (?,?)",
                                (cluster_id, note_id),
                            )

                            # Update note's cluster_id in items table
                            await db.execute(
                                "UPDATE items SET cluster_id=? WHERE id=?",
                                (cluster_id, note_id),
                            )

                            # Write cluster_id and cluster name back to note frontmatter
                            note_item_row = None
                            async with db.execute(
                                "SELECT vault_path FROM items WHERE id=?", (note_id,)
                            ) as cur2:
                                note_item_row = await cur2.fetchone()
                            if note_item_row and note_item_row[0]:
                                note_full_path = Path(settings.vault_path) / note_item_row[0]
                                if note_full_path.exists():
                                    try:
                                        note_content = note_full_path.read_text(encoding="utf-8")
                                        note_fm, note_body = parse_frontmatter(note_content)
                                        note_fm["cluster"] = cluster_name
                                        note_fm["cluster_id"] = cluster_id
                                        note_full_path.write_text(
                                            render_frontmatter(note_fm) + "\n" + note_body,
                                            encoding="utf-8"
                                        )
                                    except Exception as exc:
                                        logger.warning(
                                            "frontmatter_update_failed",
                                            note_id=note_id,
                                            error=str(exc),
                                        )

                    await db.commit()

                    # Build TOC section
                    toc_lines.append(f"## Cluster: {cluster_name}")
                    toc_lines.append(
                        f"*{len(cluster_notes)} notes | Updated: "
                        f"{datetime.utcnow().strftime('%Y-%m-%d')} | "
                        f"Key entities: {', '.join(key_entities[:3])}*"
                    )
                    toc_lines.append("")
                    toc_lines.append(cluster_summary)
                    toc_lines.append("")

                    for note in top_notes:
                        vault_path = note.get("_vault_path", "")
                        stem = Path(vault_path).stem if vault_path else ""
                        summary = note.get("summary", "")[:120]
                        if stem:
                            toc_lines.append(f"- [[{stem}]] — {summary}")

                    toc_lines.append("")
                    toc_lines.append("---")
                    toc_lines.append("")

                    # Upsert to viporia_toc Qdrant collection
                    toc_vector = await embed_single(
                        settings.model_embed,
                        f"{cluster_name}: {cluster_summary}"
                    )
                    toc_points.append(PointStruct(
                        id=str(uuid.uuid5(uuid.NAMESPACE_DNS, cluster_id)),
                        vector=toc_vector,
                        payload={
                            "cluster_id": cluster_id,
                            "cluster_name": cluster_name,
                            "summary": cluster_summary,
                            "note_count": len(cluster_notes),
                            "key_entities": key_entities,
                            "last_updated": datetime.utcnow().isoformat(),
                        },
                    ))

                    # Write Linked/ cluster index note
                    _write_cluster_index(cluster_id, cluster_name, cluster_notes, key_entities)
                    processed += 1

                except Exception as exc:
                    logger.error("cluster_failed", cluster=cluster_name, error=str(exc))
                    failed += 1

        if toc_points:
            await client.upsert(
                collection_name=settings.qdrant_toc_collection,
                points=toc_points,
            )
        await client.aclose()

        # Write _TOC.md atomically
        toc_content = "\n".join(toc_lines)
        toc_tmp = Path(settings.vault_path) / "_TOC.md.tmp"
        toc_final = Path(settings.vault_path) / "_TOC.md"
        toc_tmp.write_text(toc_content, encoding="utf-8")
        toc_tmp.replace(toc_final)

        _last_run = datetime.utcnow().isoformat()
        await finish_pipeline_run(
            settings.pipeline_db_path, run_id, "success", processed, failed, cost_usd=total_cost
        )
        return RunResponse(run_id=run_id, pipeline="toc", status="success",
                           items_processed=processed, items_failed=failed, cost_usd=total_cost)

    except Exception as exc:
        logger.error("toc_failed", error=str(exc))
        await finish_pipeline_run(settings.pipeline_db_path, run_id, "failed", 0, 0, str(exc))
        return RunResponse(run_id=run_id, pipeline="toc", status="failed", error_summary=str(exc))


def _read_all_processed_notes() -> list[dict]:
    """Read frontmatter from all notes in Processed/ only (not Linked/ cluster indexes)."""
    notes = []
    folder_path = Path(settings.vault_path) / "Processed"
    if not folder_path.exists():
        return notes
    for md_file in folder_path.glob("*.md"):
        try:
            content = md_file.read_text(encoding="utf-8")
            fm, _ = parse_frontmatter(content)
            if fm and fm.get("type") != "cluster-index":
                fm["_vault_path"] = str(Path("Processed") / md_file.name)
                notes.append(fm)
        except Exception:
            pass
    return notes


def _cluster_notes(notes: list[dict]) -> dict[str, list[dict]]:
    """Group notes into clusters by existing cluster field or top tag."""
    clusters: dict[str, list[dict]] = defaultdict(list)
    for note in notes:
        cluster = note.get("cluster") or ""
        if not cluster:
            tags = note.get("tags", [])
            cluster = tags[0].replace("-", " ").title() if tags else "Uncategorized"
        clusters[cluster].append(note)
    return dict(clusters)


def _extract_key_entities(notes: list[dict]) -> list[str]:
    """Find the most common entities across a cluster of notes."""
    counts: dict[str, int] = defaultdict(int)
    for note in notes:
        entities = note.get("entities", {})
        for category in ["people", "orgs", "topics"]:
            for entity in entities.get(category, []):
                counts[entity] += 1
    return sorted(counts, key=lambda k: -counts[k])[:8]


async def _get_or_create_cluster(db: aiosqlite.Connection, name: str) -> str:
    """Return existing cluster ID or create new one."""
    db.row_factory = aiosqlite.Row
    async with db.execute("SELECT id FROM clusters WHERE name=?", (name,)) as cur:
        row = await cur.fetchone()
        if row:
            return row["id"]
    cluster_id = str(uuid.uuid4())
    await db.execute(
        "INSERT INTO clusters (id, name, last_updated) VALUES (?,?,?)",
        (cluster_id, name, datetime.utcnow().isoformat()),
    )
    await db.commit()
    return cluster_id


def _write_cluster_index(
    cluster_id: str, cluster_name: str, notes: list[dict], key_entities: list[str]
) -> None:
    """Write a Linked/ cluster index note."""
    fm = {
        "type": "cluster-index",
        "cluster_id": cluster_id,
        "cluster_name": cluster_name,
        "note_count": len(notes),
        "last_updated": datetime.utcnow().strftime("%Y-%m-%d"),
        "key_entities": key_entities[:5],
    }
    lines = [
        render_frontmatter(fm),
        f"# {cluster_name}",
        "",
        f"*{len(notes)} notes | Last updated: {datetime.utcnow().strftime('%Y-%m-%d')}*",
        "",
        "## Notes in this cluster",
        "",
    ]
    for note in sorted(notes, key=lambda n: n.get("quality_score", 0), reverse=True):
        vault_path = note.get("_vault_path", "")
        stem = Path(vault_path).stem if vault_path else ""
        summary = note.get("summary", "")[:100]
        if stem:
            lines.append(f"- [[{stem}]] — {summary}")

    safe_name = cluster_name.replace("/", "-").replace(" ", "-").lower()
    cluster_file = Path(settings.vault_path) / "Linked" / f"_cluster-{safe_name}.md"
    cluster_file.write_text("\n".join(lines), encoding="utf-8")
