"""Shared utilities: slugify, chunking, frontmatter, logging."""

from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from datetime import datetime
from typing import Any

import structlog
import yaml


def setup_logging(service_name: str) -> None:
    """Configure structlog for JSON output."""
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(20),
        logger_factory=structlog.PrintLoggerFactory(),
    )
    structlog.contextvars.bind_contextvars(service=service_name)


def slugify(text: str) -> str:
    """Convert text to a URL-safe slug."""
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^\w\s-]", "", text).strip().lower()
    return re.sub(r"[-\s]+", "-", text)[:80]


def content_hash(source_id: str, source_type: str) -> str:
    """SHA256 hash for deduplication."""
    return hashlib.sha256(f"{source_id}:{source_type}".encode()).hexdigest()


def make_vault_filename(source_type: str, title: str, date: str | None = None) -> str:
    """Generate a vault-standard filename."""
    date = date or datetime.utcnow().strftime("%Y-%m-%d")
    slug = slugify(title)
    return f"{date}_{source_type}_{slug}.md"


def semantic_chunks(
    text: str,
    target_tokens: int = 512,
    overlap_tokens: int = 64,
    min_tokens: int = 100,
) -> list[str]:
    """Split text into semantic chunks by paragraph boundary.

    Uses a rough 1 token ≈ 4 chars heuristic to avoid a tokenizer dependency.
    """
    target_chars = target_tokens * 4
    overlap_chars = overlap_tokens * 4
    min_chars = min_tokens * 4

    paragraphs = [p.strip() for p in re.split(r"\n\n+", text) if p.strip()]
    chunks: list[str] = []
    current = ""

    for para in paragraphs:
        if len(current) + len(para) < target_chars:
            current = (current + "\n\n" + para).strip()
        else:
            if len(current) >= min_chars:
                chunks.append(current)
            current = current[-overlap_chars:] + "\n\n" + para if current else para

    if len(current) >= min_chars:
        chunks.append(current)
    elif chunks:
        chunks[-1] += "\n\n" + current

    return chunks or [text]


def render_frontmatter(data: dict[str, Any]) -> str:
    """Render a YAML frontmatter block."""
    return "---\n" + yaml.dump(data, allow_unicode=True, default_flow_style=False) + "---\n"


def parse_frontmatter(content: str) -> tuple[dict[str, Any], str]:
    """Parse YAML frontmatter from a markdown file. Returns (meta, body)."""
    if not content.startswith("---"):
        return {}, content
    parts = content.split("---", 2)
    if len(parts) < 3:
        return {}, content
    try:
        meta = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError:
        meta = {}
    return meta, parts[2].strip()


def normalize_url(url: str) -> str:
    """Strip tracking params and normalize URL for deduplication."""
    from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

    parsed = urlparse(url)
    tracking = {
        "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
        "fbclid", "gclid", "ref", "source",
    }
    qs = {k: v for k, v in parse_qs(parsed.query).items() if k not in tracking}
    clean = parsed._replace(query=urlencode(qs, doseq=True), fragment="")
    return urlunparse(clean).rstrip("/")
