"""Query API service — OpenAI-compatible RAG endpoint.

Consumed by Open-WebUI as a custom OpenAI-compatible backend.
Implements the /v1/chat/completions endpoint with two-stage RAG:

Stage 1: Embed query → search viporia_toc → identify top clusters
Stage 2: Search viporia_chunks filtered by cluster → retrieve top-K chunks
Assembly: Build context prompt → send to LiteLLM → stream response

Also implements:
- /v1/models — list available models
- /health — service health
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
import uuid
from datetime import datetime
from typing import AsyncGenerator

sys.path.insert(0, "/app")

import structlog
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from shared.litellm_client import chat_complete, embed_single
from shared.models import HealthResponse
from shared.qdrant_client import ensure_collections, get_client, search_chunks, search_toc
from shared.settings import settings
from shared.utils import setup_logging

setup_logging("query")
logger = structlog.get_logger()

app = FastAPI(title="VIPORIA Query API")


# ── API key auth ─────────────────────────────────────────────────────────────

async def _verify_api_key(authorization: str = Header(default="")) -> None:
    """Validate Bearer token against QUERY_API_KEY env var."""
    expected = os.getenv("QUERY_API_KEY", "")
    if not expected:
        return  # No key configured — open access (warn at startup)
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    token = authorization[7:]
    if token != expected:
        raise HTTPException(status_code=403, detail="Invalid API key")


# ── OpenAI-compatible schemas ────────────────────────────────────────────────

class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    model: str = "viporia-rag"
    messages: list[ChatMessage]
    stream: bool = False
    temperature: float = 0.3
    max_tokens: int = 1000


# ── Endpoints ────────────────────────────────────────────────────────────────

@app.on_event("startup")
async def startup() -> None:
    if not os.getenv("QUERY_API_KEY"):
        logger.warning("query_api_key_not_set_endpoint_is_open")
    client = get_client()
    await ensure_collections(client)
    await client.close()


@app.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(service="query-api")


@app.get("/v1/models")
async def list_models() -> dict:
    """OpenAI-compatible model listing."""
    return {
        "object": "list",
        "data": [
            {
                "id": "viporia-rag",
                "object": "model",
                "created": int(time.time()),
                "owned_by": "viporia",
            },
            {
                "id": "viporia-rag-reason",
                "object": "model",
                "created": int(time.time()),
                "owned_by": "viporia",
            },
        ],
    }


@app.post("/v1/chat/completions")
async def chat_completions(req: ChatRequest, _: None = Depends(_verify_api_key)) -> JSONResponse | StreamingResponse:
    """OpenAI-compatible chat completions with vault RAG."""
    # Extract the user query from messages
    user_messages = [m for m in req.messages if m.role == "user"]
    if not user_messages:
        return JSONResponse({"error": "No user message"}, status_code=400)

    query = user_messages[-1].content
    model = (
        settings.model_query_reason
        if req.model == "viporia-rag-reason"
        else settings.model_query_fast
    )

    # Two-stage RAG
    context, sources = await _rag_retrieve(query)

    # Build augmented messages
    system_prompt = (
        "You are a knowledgeable assistant with access to the user's personal knowledge base. "
        "Answer questions based on the retrieved context. Cite specific notes when relevant. "
        "If the context doesn't contain relevant information, say so clearly."
    )

    if context:
        augmented_messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": (
                f"Question: {query}\n\n"
                f"Retrieved context from my knowledge base:\n\n{context}\n\n"
                "Please answer based on the above context."
            )},
        ]
    else:
        augmented_messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": query},
        ]

    response_content, cost = await chat_complete(
        model=model,
        messages=augmented_messages,
        temperature=req.temperature,
        max_tokens=req.max_tokens,
    )

    # Add source citations
    if sources:
        response_content += f"\n\n---\n📚 *Sources*: {', '.join(sources[:4])}"

    completion_id = f"chatcmpl-{uuid.uuid4().hex[:12]}"

    if req.stream:
        return StreamingResponse(
            _stream_response(completion_id, model, response_content),
            media_type="text/event-stream",
        )

    return JSONResponse({
        "id": completion_id,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": req.model,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": response_content},
            "finish_reason": "stop",
        }],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    })


async def _rag_retrieve(query: str) -> tuple[str, list[str]]:
    """Two-stage RAG: TOC → Chunks. Returns (context_text, source_titles)."""
    try:
        q_vector = await embed_single(settings.model_embed, query)
        client = get_client()

        # Stage 1: Identify relevant clusters via TOC
        toc_hits = await search_toc(client, q_vector, limit=3)
        top_cluster_ids = [h.payload.get("cluster_id") for h in toc_hits if h.payload]

        # Stage 2: Retrieve chunks within clusters
        all_chunks = []
        for cluster_id in top_cluster_ids:
            hits = await search_chunks(
                client, q_vector, limit=5,
                cluster_filter=cluster_id, score_threshold=0.4
            )
            all_chunks.extend(hits)

        # Fallback: global search if no cluster results
        if not all_chunks:
            all_chunks = await search_chunks(client, q_vector, limit=8, score_threshold=0.3)

        await client.close()

        if not all_chunks:
            return "", []

        context_parts = []
        sources = []
        for hit in all_chunks[:6]:
            payload = hit.payload
            if not payload:
                continue
            title = payload.get("title", "Unknown note")
            text = payload.get("text", "")[:600]
            context_parts.append(f"**{title}** (relevance: {hit.score:.2f})\n{text}")
            if title not in sources:
                sources.append(title)

        return "\n\n---\n\n".join(context_parts), sources

    except Exception as exc:
        logger.error("rag_failed", error=str(exc))
        return "", []


async def _stream_response(
    completion_id: str, model: str, content: str
) -> AsyncGenerator[str, None]:
    """Yield SSE chunks for streaming response."""
    words = content.split(" ")
    for i, word in enumerate(words):
        chunk = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": model,
            "choices": [{
                "index": 0,
                "delta": {"content": word + (" " if i < len(words) - 1 else "")},
                "finish_reason": None,
            }],
        }
        import json
        yield f"data: {json.dumps(chunk)}\n\n"
        await asyncio.sleep(0.01)

    # Final chunk
    final = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    }
    yield f"data: {json.dumps(final)}\n\n"
    yield "data: [DONE]\n\n"
