"""Tests for the shared utility layer."""

from __future__ import annotations

import asyncio
import os

import pytest

os.environ.setdefault("PIPELINE_DB_PATH", "/tmp/test_viporia.db")
os.environ.setdefault("VAULT_PATH", "/tmp/test_vault")

import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from shared.utils import (
    content_hash,
    make_vault_filename,
    normalize_url,
    parse_frontmatter,
    render_frontmatter,
    semantic_chunks,
    slugify,
)


def test_slugify_basic():
    assert slugify("Hello World! Test 123") == "hello-world-test-123"


def test_slugify_unicode():
    result = slugify("Café & Résumé")
    assert " " not in result
    assert "&" not in result


def test_content_hash_deterministic():
    h1 = content_hash("abc123", "karakeep")
    h2 = content_hash("abc123", "karakeep")
    assert h1 == h2


def test_content_hash_different():
    h1 = content_hash("abc123", "karakeep")
    h2 = content_hash("abc123", "youtube")
    assert h1 != h2


def test_make_vault_filename():
    fn = make_vault_filename("karakeep", "My Great Article", "2026-05-04")
    assert fn.startswith("2026-05-04_karakeep_")
    assert fn.endswith(".md")


def test_normalize_url_strips_utm():
    url = "https://example.com/article?utm_source=twitter&utm_medium=social"
    result = normalize_url(url)
    assert "utm_source" not in result
    assert "example.com/article" in result


def test_normalize_url_strips_trailing_slash():
    url = "https://example.com/article/"
    result = normalize_url(url)
    assert not result.endswith("/")


def test_render_parse_frontmatter_roundtrip():
    data = {
        "title": "Test Note",
        "tags": ["ai", "llm"],
        "quality_score": 0.85,
    }
    rendered = render_frontmatter(data)
    assert rendered.startswith("---")

    parsed, body = parse_frontmatter(rendered + "\nSome body text.")
    assert parsed["title"] == "Test Note"
    assert parsed["tags"] == ["ai", "llm"]
    assert abs(parsed["quality_score"] - 0.85) < 0.001


def test_parse_frontmatter_no_frontmatter():
    content = "Just some markdown text without frontmatter."
    meta, body = parse_frontmatter(content)
    assert meta == {}
    assert body == content


def test_semantic_chunks_basic():
    text = "First paragraph.\n\nSecond paragraph.\n\nThird paragraph."
    chunks = semantic_chunks(text, target_tokens=20, min_tokens=1)
    assert len(chunks) >= 1
    for chunk in chunks:
        assert len(chunk) > 0


def test_semantic_chunks_short_text():
    text = "Very short text."
    chunks = semantic_chunks(text)
    assert len(chunks) == 1
    assert chunks[0] == text


@pytest.mark.asyncio
async def test_db_init(temp_db):
    from shared.db import init_db, start_pipeline_run, finish_pipeline_run, get_last_run

    await init_db(temp_db)

    run_id = await start_pipeline_run(temp_db, "test_pipeline")
    assert run_id

    await finish_pipeline_run(temp_db, run_id, "success", items_processed=5)

    last = await get_last_run(temp_db, "test_pipeline")
    assert last is not None
    assert last["status"] == "success"
    assert last["items_processed"] == 5
