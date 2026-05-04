"""Shared Pydantic models used across all VIPORIA services."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class SourceType(str, Enum):
    karakeep = "karakeep"
    youtube = "youtube"
    pdf = "pdf"
    url = "url"


class ItemStatus(str, Enum):
    raw = "raw"
    enriching = "enriching"
    embedding = "embedding"
    linking = "linking"
    done = "done"
    failed = "failed"


class PipelineStatus(str, Enum):
    running = "running"
    success = "success"
    failed = "failed"
    partial = "partial"


class RecommendationType(str, Enum):
    orphan_bridge = "orphan_bridge"
    counter_signal = "counter_signal"


class RecommendationStatus(str, Enum):
    pending = "pending"
    approved = "approved"
    dismissed = "dismissed"


class RawItem(BaseModel):
    """Normalized output from any ingestion parser."""

    source_id: str
    source_type: SourceType
    raw_markdown: str
    title: str
    url: str | None = None
    author: str | None = None
    published_at: str | None = None
    fetched_at: str = Field(default_factory=lambda: datetime.utcnow().isoformat())
    parse_confidence: float = 1.0
    status: ItemStatus = ItemStatus.raw


class EnrichedMetadata(BaseModel):
    """Output from the enrichment stage."""

    summary: str
    entities: dict[str, list[str]] = Field(
        default_factory=lambda: {"people": [], "orgs": [], "topics": [], "dates": []}
    )
    tags: list[str] = Field(default_factory=list)
    quality_score: float = 0.5


class ChunkPayload(BaseModel):
    """Qdrant point payload for a note chunk."""

    note_id: str
    chunk_index: int
    text: str
    title: str
    source_type: str
    url: str | None = None
    tags: list[str] = Field(default_factory=list)
    entities: dict[str, list[str]] = Field(default_factory=dict)
    cluster_id: str | None = None
    quality_score: float = 0.5
    fetched_at: str = ""


class LinkRecord(BaseModel):
    """A confirmed cross-link between two notes."""

    source_note_id: str
    target_note_id: str
    confidence: float
    link_reason: str
    embedding_score: float
    entity_overlap: float = 0.0
    tag_overlap: float = 0.0
    review_needed: bool = False


class HealthResponse(BaseModel):
    """Standard health check response."""

    status: str = "ok"
    service: str = ""
    last_run: str | None = None
    version: str = "1.0.0"


class RunRequest(BaseModel):
    """Request body for triggering a pipeline run."""

    force: bool = False
    limit: int | None = None


class RunResponse(BaseModel):
    """Response from a pipeline run trigger."""

    run_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    pipeline: str
    status: PipelineStatus
    items_processed: int = 0
    items_failed: int = 0
    error_summary: str | None = None
    cost_usd: float = 0.0
