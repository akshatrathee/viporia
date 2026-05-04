"""LiteLLM gateway client with retry logic and cost tracking."""

from __future__ import annotations

import json
from typing import Any

import httpx
import structlog
from tenacity import retry, stop_after_attempt, wait_exponential

logger = structlog.get_logger()


def _base_url() -> str:
    from shared.settings import settings
    return settings.litellm_base_url


def _api_key() -> str:
    from shared.settings import settings
    return settings.litellm_api_key


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=30))
async def chat_complete(
    model: str,
    messages: list[dict[str, str]],
    temperature: float = 0.1,
    max_tokens: int = 2048,
    response_format: dict | None = None,
) -> tuple[str, float]:
    """Send a chat completion request. Returns (content, cost_usd)."""
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if response_format:
        payload["response_format"] = response_format

    async with httpx.AsyncClient(timeout=120.0) as client:
        response = await client.post(
            f"{_base_url()}/chat/completions",
            headers={
                "Authorization": f"Bearer {_api_key()}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
        response.raise_for_status()
        data = response.json()

    content = data["choices"][0]["message"]["content"]
    cost = data.get("usage", {}).get("_cost_usd", 0.0)
    return content, cost


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=30))
async def embed(model: str, texts: list[str]) -> list[list[float]]:
    """Generate embeddings for a list of texts."""
    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.post(
            f"{_base_url()}/embeddings",
            headers={
                "Authorization": f"Bearer {_api_key()}",
                "Content-Type": "application/json",
            },
            json={"model": model, "input": texts},
        )
        response.raise_for_status()
        data = response.json()

    return [item["embedding"] for item in data["data"]]


async def embed_single(model: str, text: str) -> list[float]:
    """Convenience wrapper for a single text embedding."""
    results = await embed(model, [text])
    return results[0]


def parse_json_response(content: str) -> dict[str, Any]:
    """Parse JSON from LLM response, handling markdown code blocks."""
    content = content.strip()
    if content.startswith("```"):
        lines = content.split("\n")
        content = "\n".join(lines[1:-1] if lines[-1] == "```" else lines[1:])
    return json.loads(content)
