"""Qdrant client wrapper with collection initialization."""

from __future__ import annotations

import os
from typing import Any

import structlog
from qdrant_client import AsyncQdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    MatchValue,
    PayloadSchemaType,
    PointStruct,
    VectorParams,
)

logger = structlog.get_logger()

QDRANT_HOST = os.getenv("QDRANT_HOST", "localhost")
QDRANT_PORT = int(os.getenv("QDRANT_PORT", "6333"))
COLLECTION_CHUNKS = os.getenv("QDRANT_COLLECTION", "viporia_chunks")
COLLECTION_TOC = os.getenv("QDRANT_TOC_COLLECTION", "viporia_toc")
VECTOR_DIM = 768  # nomic-embed-text v1 — do not change without full re-index


def get_client() -> AsyncQdrantClient:
    """Return a configured AsyncQdrantClient.

    Callers are responsible for closing the client when done.
    Use ``await client.aclose()`` (not ``client.close()``).
    """
    return AsyncQdrantClient(host=QDRANT_HOST, port=QDRANT_PORT)


async def ensure_collections(client: AsyncQdrantClient) -> None:
    """Create Qdrant collections if they do not exist."""
    existing = {c.name for c in (await client.get_collections()).collections}

    if COLLECTION_CHUNKS not in existing:
        await client.create_collection(
            COLLECTION_CHUNKS,
            vectors_config=VectorParams(size=VECTOR_DIM, distance=Distance.COSINE),
        )
        for field, schema in [
            ("source_type", PayloadSchemaType.KEYWORD),
            ("cluster_id", PayloadSchemaType.KEYWORD),
            ("tags", PayloadSchemaType.KEYWORD),
            ("quality_score", PayloadSchemaType.FLOAT),
        ]:
            await client.create_payload_index(COLLECTION_CHUNKS, field, schema)
        logger.info("created_collection", name=COLLECTION_CHUNKS)

    if COLLECTION_TOC not in existing:
        await client.create_collection(
            COLLECTION_TOC,
            vectors_config=VectorParams(size=VECTOR_DIM, distance=Distance.COSINE),
        )
        logger.info("created_collection", name=COLLECTION_TOC)


async def upsert_chunks(
    client: AsyncQdrantClient,
    points: list[PointStruct],
) -> None:
    """Upsert a batch of points into viporia_chunks."""
    await client.upsert(collection_name=COLLECTION_CHUNKS, points=points)


async def search_chunks(
    client: AsyncQdrantClient,
    query_vector: list[float],
    limit: int = 15,
    cluster_filter: str | None = None,
    score_threshold: float = 0.0,
) -> list[Any]:
    """Search viporia_chunks with optional cluster filter."""
    query_filter = None
    if cluster_filter:
        query_filter = Filter(
            must=[FieldCondition(key="cluster_id", match=MatchValue(value=cluster_filter))]
        )
    result = await client.query_points(
        collection_name=COLLECTION_CHUNKS,
        query=query_vector,
        limit=limit,
        query_filter=query_filter,
        score_threshold=score_threshold,
        with_payload=True,
    )
    return result.points


async def search_toc(
    client: AsyncQdrantClient,
    query_vector: list[float],
    limit: int = 5,
) -> list[Any]:
    """Search viporia_toc for relevant clusters."""
    result = await client.query_points(
        collection_name=COLLECTION_TOC,
        query=query_vector,
        limit=limit,
        with_payload=True,
    )
    return result.points


async def delete_by_note_id(client: AsyncQdrantClient, note_id: str) -> None:
    """Delete all chunks belonging to a note."""
    await client.delete(
        collection_name=COLLECTION_CHUNKS,
        points_selector=Filter(
            must=[FieldCondition(key="note_id", match=MatchValue(value=note_id))]
        ),
    )
