#!/usr/bin/env bash
set -euo pipefail

BASE_URL="${1:-http://localhost}"

SERVICES=(
    "8001:karakeep"
    "8002:youtube"
    "8003:pdf"
    "8004:url"
    "8005:enricher"
    "8006:embedder"
    "8007:linker"
    "8008:toc"
    "8009:orphan"
    "8010:counter"
    "8011:vault"
    "8012:reconciler"
    "6333:qdrant-rest"
)

echo "=== VIPORIA Health Check ==="
echo ""

all_ok=true
for entry in "${SERVICES[@]}"; do
    port="${entry%%:*}"
    name="${entry##*:}"

    if [ "$name" = "qdrant-rest" ]; then
        url="$BASE_URL:$port/healthz"
    else
        url="$BASE_URL:$port/health"
    fi

    if curl -sf --max-time 5 "$url" >/dev/null 2>&1; then
        echo "  ✓ $name ($port)"
    else
        echo "  ✗ $name ($port) — UNREACHABLE"
        all_ok=false
    fi
done

echo ""
if $all_ok; then
    echo "All services healthy."
    exit 0
else
    echo "Some services are unhealthy. Run: docker compose ps"
    exit 1
fi
