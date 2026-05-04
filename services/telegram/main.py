"""Telegram bot service.

Two modes:
- Input mode: URL sent → queued for ingestion
- Query mode: Text query → two-stage RAG response

Commands:
  /status   — show pipeline last-run status
  /recommend — show latest orphan bridge recommendations (summary)
  /counter  — show latest counter-signals (summary)
  /run <pipeline> — manually trigger a pipeline
  /help     — show available commands

Supports both webhook mode (TELEGRAM_USE_POLLING=false, needs HTTPS via Cloudflare Tunnel)
and polling mode (TELEGRAM_USE_POLLING=true, simpler for private homelab).
"""

from __future__ import annotations

import asyncio
import re
import secrets as _secrets
import sys
import uuid
from datetime import datetime
from pathlib import Path

sys.path.insert(0, "/app")

import aiosqlite
import httpx
import structlog
import uvicorn
from fastapi import FastAPI, Request, Response
from telegram import Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from shared.db import get_last_run, init_db
from shared.litellm_client import chat_complete, embed_single
from shared.models import HealthResponse
from shared.qdrant_client import ensure_collections, get_client, search_chunks, search_toc
from shared.settings import settings
from shared.utils import parse_frontmatter, setup_logging

setup_logging("telegram")
logger = structlog.get_logger()

# FastAPI app for health endpoint + webhook
web_app = FastAPI(title="VIPORIA Telegram Bot")

# Telegram Application (set during startup)
_tg_app: Application | None = None

# Webhook secret (set during startup in webhook mode)
_WEBHOOK_SECRET: str = ""

PIPELINE_URLS = {
    "ingestion": settings.karakeep_service_url + "/run",
    "karakeep": settings.karakeep_service_url + "/run",
    "youtube": settings.youtube_service_url + "/run",
    "pdf": settings.pdf_service_url + "/run",
    "url": settings.url_service_url + "/run",
    "enrichment": settings.enricher_service_url + "/run",
    "embedding": settings.embedder_service_url + "/run",
    "linking": settings.linker_service_url + "/run",
    "toc": settings.toc_service_url + "/run",
    "orphan": settings.orphan_service_url + "/run",
    "counter": settings.counter_service_url + "/run",
    "reconciler": settings.reconciler_service_url + "/run",
}


def _is_allowed(user_id: int) -> bool:
    allowed = settings.allowed_user_ids
    if not allowed:
        logger.warning("telegram_allowed_users_not_configured_denying_all")
        return False
    return user_id in allowed


# ── Command handlers ─────────────────────────────────────────────────────────

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_allowed(update.effective_user.id):
        return
    await update.message.reply_text(
        "🧠 *VIPORIA Personal Epistemics Engine*\n\n"
        "Send me a URL to add it to the knowledge base.\n"
        "Send any text to query your knowledge graph.\n\n"
        "Commands: /help /status /recommend /counter",
        parse_mode="Markdown",
    )


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_allowed(update.effective_user.id):
        return
    await update.message.reply_text(
        "📖 *VIPORIA Commands*\n\n"
        "/status — pipeline last-run status\n"
        "/recommend — latest orphan bridge recommendations\n"
        "/counter — latest counter-signals\n"
        "/run <pipeline> — trigger a pipeline manually\n"
        "  Pipelines: ingestion, enrichment, embedding, linking, toc, orphan, counter, reconciler\n\n"
        "Or just send a URL or question!",
        parse_mode="Markdown",
    )


async def cmd_status(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_allowed(update.effective_user.id):
        return

    pipelines = [
        "karakeep", "youtube", "pdf", "url", "enrichment",
        "embedding", "linking", "toc", "orphan", "counter", "reconciler",
    ]
    lines = ["📊 *Pipeline Status*\n"]
    for pipeline in pipelines:
        run = await get_last_run(settings.pipeline_db_path, pipeline)
        if run:
            status = run.get("status", "?")
            last = (run.get("completed_at") or "")[:16]
            emoji = "✅" if status == "success" else "⚠️" if status == "partial" else "❌"
            lines.append(f"{emoji} `{pipeline}` — {last} ({status})")
        else:
            lines.append(f"⬜ `{pipeline}` — never run")

    await update.message.reply_text("\n".join(lines), parse_mode="Markdown")


async def cmd_recommend(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_allowed(update.effective_user.id):
        return

    rec_file = Path(settings.vault_path) / "_Inbox" / "orphan-recommendations.md"
    if not rec_file.exists():
        await update.message.reply_text("No orphan bridge recommendations yet.")
        return

    content = rec_file.read_text(encoding="utf-8")
    # Send first 2000 chars (Telegram message limit is 4096)
    preview = content[:2000] + ("..." if len(content) > 2000 else "")
    await update.message.reply_text(f"🔗 *Orphan Bridge Recommendations*\n\n{preview}",
                                     parse_mode="Markdown")


async def cmd_counter(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_allowed(update.effective_user.id):
        return

    sig_file = Path(settings.vault_path) / "_Inbox" / "counter-signals.md"
    if not sig_file.exists():
        await update.message.reply_text("No counter-signals generated yet.")
        return

    content = sig_file.read_text(encoding="utf-8")
    preview = content[:2000] + ("..." if len(content) > 2000 else "")
    await update.message.reply_text(f"⚡ *Counter-Signals*\n\n{preview}",
                                     parse_mode="Markdown")


async def cmd_run(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_allowed(update.effective_user.id):
        return

    args = ctx.args
    if not args:
        await update.message.reply_text("Usage: /run <pipeline_name>")
        return

    pipeline = args[0].lower()
    url = PIPELINE_URLS.get(pipeline)
    if not url:
        await update.message.reply_text(f"Unknown pipeline: {pipeline}")
        return

    await update.message.reply_text(f"⏳ Triggering `{pipeline}`...", parse_mode="Markdown")
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(url, json={})
            data = resp.json()
            status = data.get("status", "unknown")
            processed = data.get("items_processed", 0)
            emoji = "✅" if status == "success" else "❌"
            await update.message.reply_text(
                f"{emoji} `{pipeline}` — {status} ({processed} items)",
                parse_mode="Markdown",
            )
    except Exception as exc:
        logger.error("pipeline_trigger_failed", pipeline=pipeline, error=str(exc))
        await update.message.reply_text("❌ Pipeline trigger failed. Check /status for details.")


# ── Message handler ─────────────────────────────────────────────────────────

async def handle_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_allowed(update.effective_user.id):
        return

    text = update.message.text.strip()

    # URL detection → input mode
    if re.match(r"https?://", text):
        await _handle_url_input(update, text)
    else:
        await _handle_query(update, text)


async def _handle_url_input(update: Update, url: str) -> None:
    """Queue a URL for ingestion."""
    # Detect source type
    if "youtube.com" in url or "youtu.be" in url:
        source_type = "youtube"
        service_url = settings.youtube_service_url + "/ingest"
    elif url.lower().endswith(".pdf"):
        source_type = "pdf"
        service_url = None
    else:
        source_type = "url"
        service_url = settings.url_service_url + "/ingest"

    if service_url:
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                resp = await client.post(service_url, json={"url": url})
                data = resp.json()
                status = data.get("status", "queued")
        except Exception:
            status = "error"
    else:
        status = "unsupported"

    emoji = "✅" if status in ("queued", "success") else "⚠️"
    await update.message.reply_text(
        f"{emoji} *{status.upper()}*\n"
        f"📎 Source: `{source_type}`\n"
        f"🔗 {url[:100]}\n"
        f"⏱ Will be processed in next enrichment cycle (~4hrs)",
        parse_mode="Markdown",
    )


async def _handle_query(update: Update, query: str) -> None:
    """Run two-stage RAG and reply with answer."""
    await update.message.reply_text("🔍 Searching your knowledge graph...")

    try:
        # Stage 1: embed query, search TOC
        q_vector = await embed_single(settings.model_embed, query)
        client = get_client()

        toc_hits = await search_toc(client, q_vector, limit=3)
        top_clusters = [h.payload.get("cluster_id") for h in toc_hits if h.payload]

        # Stage 2: search chunks within top clusters
        all_chunks = []
        for cluster_id in top_clusters:
            hits = await search_chunks(
                client, q_vector, limit=5,
                cluster_filter=cluster_id, score_threshold=0.4
            )
            all_chunks.extend(hits)

        # If no cluster results, do a global search
        if not all_chunks:
            all_chunks = await search_chunks(client, q_vector, limit=8, score_threshold=0.3)

        await client.close()

        if not all_chunks:
            await update.message.reply_text(
                "🤷 No relevant notes found in your knowledge graph.\n\n"
                "Try adding more content via URL or PDF."
            )
            return

        # Build context
        context_parts = []
        source_titles = []
        for hit in all_chunks[:5]:
            payload = hit.payload
            text = payload.get("text", "")[:500]
            title = payload.get("title", "Unknown")
            context_parts.append(f"**{title}**\n{text}")
            if title not in source_titles:
                source_titles.append(title)

        context = "\n\n---\n\n".join(context_parts)

        # Generate answer
        response, _ = await chat_complete(
            model=settings.model_query_fast,
            messages=[
                {
                    "role": "system",
                    "content": "You are a knowledgeable assistant answering questions based on the user's personal knowledge base. Be concise and cite the relevant notes.",
                },
                {
                    "role": "user",
                    "content": f"Question: {query}\n\nRelevant notes from my knowledge base:\n\n{context}\n\nAnswer the question based on these notes.",
                },
            ],
            temperature=0.3,
            max_tokens=600,
        )

        cluster_names = [h.payload.get("cluster_name", "") for h in toc_hits if h.payload]
        clusters_str = " | ".join(c for c in cluster_names[:2] if c)

        reply = (
            f"🧠 *Found {len(all_chunks)} relevant notes*"
            + (f"\n📂 Clusters: {clusters_str}" if clusters_str else "")
            + f"\n\n{response[:1500]}"
            + f"\n\n📚 Sources: {', '.join(f'`{t}`' for t in source_titles[:3])}"
            + f"\n🔍 Full vault: {settings.open_webui_url}"
        )

        await update.message.reply_text(reply, parse_mode="Markdown")

    except Exception as exc:
        logger.error("query_failed", error=str(exc))
        await update.message.reply_text("❌ Something went wrong. Please try again later.")


# ── FastAPI health endpoint ───────────────────────────────────────────────────

@web_app.get("/health")
async def health() -> dict:
    return {"status": "ok", "service": "telegram"}


@web_app.post("/webhook")
async def webhook(request: Request) -> Response:
    """Receive Telegram webhook updates."""
    if _tg_app is None:
        return Response(status_code=503)
    # Validate Telegram secret token
    token_header = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if _WEBHOOK_SECRET and token_header != _WEBHOOK_SECRET:
        return Response(status_code=403)
    data = await request.json()
    update = Update.de_json(data, _tg_app.bot)
    await _tg_app.process_update(update)
    return Response(status_code=200)


# ── Startup ───────────────────────────────────────────────────────────────────

async def _build_telegram_app() -> Application:
    builder = ApplicationBuilder().token(settings.telegram_bot_token)
    tg_app = builder.build()

    tg_app.add_handler(CommandHandler("start", cmd_start))
    tg_app.add_handler(CommandHandler("help", cmd_help))
    tg_app.add_handler(CommandHandler("status", cmd_status))
    tg_app.add_handler(CommandHandler("recommend", cmd_recommend))
    tg_app.add_handler(CommandHandler("counter", cmd_counter))
    tg_app.add_handler(CommandHandler("run", cmd_run))
    tg_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    return tg_app


async def main() -> None:
    global _tg_app, _WEBHOOK_SECRET

    logger.info("telegram_bot_starting", polling=settings.telegram_use_polling)

    await init_db(settings.pipeline_db_path)

    if not settings.telegram_bot_token:
        logger.warning("telegram_token_not_configured")
        # Run just the web app for health checks
        config = uvicorn.Config(web_app, host="0.0.0.0", port=8443, log_level="info")
        server = uvicorn.Server(config)
        await server.serve()
        return

    _tg_app = await _build_telegram_app()
    await _tg_app.initialize()

    if settings.telegram_use_polling:
        logger.info("telegram_polling_mode")
        await _tg_app.start()
        # Run web app alongside polling in background
        config = uvicorn.Config(web_app, host="0.0.0.0", port=8443, log_level="warning")
        server = uvicorn.Server(config)
        try:
            await asyncio.gather(
                server.serve(),
                _tg_app.updater.start_polling(drop_pending_updates=True),
            )
        finally:
            await _tg_app.updater.stop()
            await _tg_app.stop()
            await _tg_app.shutdown()
    else:
        logger.info("telegram_webhook_mode", url=settings.telegram_webhook_url)
        _WEBHOOK_SECRET = _secrets.token_hex(16)
        await _tg_app.bot.set_webhook(
            url=f"{settings.telegram_webhook_url}/webhook",
            drop_pending_updates=True,
            secret_token=_WEBHOOK_SECRET,
        )
        await _tg_app.start()
        config = uvicorn.Config(web_app, host="0.0.0.0", port=8443, log_level="info")
        server = uvicorn.Server(config)
        try:
            await server.serve()
        finally:
            await _tg_app.stop()
            await _tg_app.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
