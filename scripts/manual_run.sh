#!/usr/bin/env bash
set -euo pipefail

PIPELINE="${1:-}"
BASE_URL="${2:-http://localhost}"

if [ -z "$PIPELINE" ]; then
    echo "Usage: ./scripts/manual_run.sh <pipeline> [base_url]"
    echo ""
    echo "Pipelines:"
    echo "  ingestion-karakeep"
    echo "  ingestion-youtube"
    echo "  ingestion-pdf"
    echo "  ingestion-url"
    echo "  enrichment"
    echo "  embedding"
    echo "  linking"
    echo "  toc"
    echo "  orphan"
    echo "  counter"
    echo "  reconciler"
    echo "  vault-sync"
    exit 1
fi

PORT_MAP=(
    "ingestion-karakeep:8001"
    "ingestion-youtube:8002"
    "ingestion-pdf:8003"
    "ingestion-url:8004"
    "enrichment:8005"
    "embedding:8006"
    "linking:8007"
    "toc:8008"
    "orphan:8009"
    "counter:8010"
    "reconciler:8012"
    "vault-sync:8011"
)

port=""
for entry in "${PORT_MAP[@]}"; do
    name="${entry%%:*}"
    p="${entry##*:}"
    if [ "$name" = "$PIPELINE" ]; then
        port="$p"
        break
    fi
done

if [ -z "$port" ]; then
    echo "Unknown pipeline: $PIPELINE"
    exit 1
fi

echo "→ Triggering $PIPELINE on port $port..."
RESPONSE=$(curl -sf -X POST "$BASE_URL:$port/run" -H "Content-Type: application/json" -d '{}')
echo "Response: $RESPONSE"
