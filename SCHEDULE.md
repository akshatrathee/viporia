# VIPORIA — Schedule & Orchestration

All cron jobs are managed by the `orchestrator` service. Jobs run sequentially within a dependency chain to avoid race conditions.

---

## Cron Schedule

```
┌─────────────────────────────────────────────────────────────────┐
│  TIME      PIPELINE              DEPENDENCY                     │
├─────────────────────────────────────────────────────────────────┤
│  00:00     Counter-Signal        None (reads vault, web)        │
│  01:00     Orphan Bridge         None (reads vault, web)        │
│  02:00     Ingestion (all)       None                           │
│  02:30     Enrichment            Ingestion complete             │
│  03:00     Embedding             Enrichment complete            │
│  03:30     Cross-Linking         Embedding complete             │
│  04:00     TOC Engine            Cross-Linking complete         │
│  04:30     Reconciler            TOC Engine complete            │
│  04:45     rclone sync           Reconciler complete            │
│                                                                 │
│  06:00     Ingestion (all)       Second daily pass              │
│  06:30     Enrichment            —                              │
│  07:00     Embedding             —                              │
│  07:30     Cross-Linking         —                              │
│                                                                 │
│  12:00     Ingestion (all)       Midday pass                    │
│  12:30     Enrichment            —                              │
│  13:00     Embedding             —                              │
│  13:30     Cross-Linking         —                              │
│                                                                 │
│  18:00     Ingestion (all)       Evening pass                   │
│  18:30     Enrichment            —                              │
│  19:00     Embedding             —                              │
│  19:30     Cross-Linking         —                              │
│                                                                 │
│  SUN 05:30 Reconciler (full)     Includes Claude API review      │
│             (delayed to allow full ingestion chain to finish)   │
└─────────────────────────────────────────────────────────────────┘
```

---

## Orchestrator Implementation

The orchestrator is a lightweight Python service using `schedule` + `subprocess` / internal API calls.

```python
# orchestrator/main.py — simplified logic

import schedule
import time
from job_runner import run_pipeline

def nightly_chain():
    """Full nightly pipeline chain with dependency gating.
    
    Counter-signal and orphan bridge run first (independent of ingestion chain).
    Each run_pipeline() call blocks until the service reports completion.
    """
    run_pipeline("counter-signal")   # starts 00:00 — independent, reads vault + web
    run_pipeline("orphan-bridge")    # starts 01:00 — independent, reads vault + web
    run_pipeline("ingestion-all")    # starts 02:00
    run_pipeline("enrichment")       # after ingestion completes
    run_pipeline("embedding")        # after enrichment completes
    run_pipeline("cross-linking")    # after embedding completes
    run_pipeline("toc-engine")       # after cross-linking completes (~04:00)
    run_pipeline("reconciler")       # after toc completes (~04:30)
    run_pipeline("rclone-sync")      # after reconciler completes (~04:45)

def partial_chain():
    """Daytime ingestion + processing (no intelligence layer)."""
    run_pipeline("ingestion-all")
    run_pipeline("enrichment")
    run_pipeline("embedding")
    run_pipeline("cross-linking")

schedule.every().day.at("00:00").do(nightly_chain)
schedule.every().day.at("06:00").do(partial_chain)
schedule.every().day.at("12:00").do(partial_chain)
schedule.every().day.at("18:00").do(partial_chain)

while True:
    schedule.run_pending()
    time.sleep(60)
```

**Pipeline runner** calls each service's `/run` endpoint via HTTP, waits for completion (polls `/health` until `last_run` timestamp advances), then checks status before proceeding to the next stage. If a stage fails, subsequent dependent stages are skipped for that cycle and the failure is logged.

**Important**: Stages are gated on actual job completion, not on fixed time offsets. The cron times above are *start times* — each stage waits for the prior stage's `/run` response before starting. Do not implement as fixed sleeps.

---

## Dependency Graph

```
Counter-Signal ─────────────────────────────────────────┐
Orphan Bridge ──────────────────────────────────────────┤
                                                        ▼
Ingestion ──► Enrichment ──► Embedding ──► Linking ──► TOC ──► Reconciler ──► Sync
```

Intelligence modules (counter-signal, orphan bridge) run independently of the ingestion chain — they only read from the vault and Qdrant, never writing to the pipeline state DB.

---

## Manual Triggers

Any pipeline can be triggered manually via:

```bash
# From Borgcube host
./scripts/manual_run.sh {pipeline_name}

# Via Telegram bot
/run ingestion
/run enrichment
/run toc
/run reconciler
/status           # show last run status for all pipelines
```

---

## Failure Handling

| Scenario | Behavior |
|----------|----------|
| Ingestion fails | Log failure, skip to next item, continue batch |
| LiteLLM unreachable | Retry 3x with backoff, then fail stage gracefully |
| Qdrant unreachable | Abort embedding/linking stage, log alert |
| rclone sync fails | Retry once, log failure, vault data is safe on disk |
| Counter-signal web search fails | Skip web search, use vault-only results |
| Orphan bridge web search fails | Generate vault-only recommendations |
| Full chain failure | Telegram alert: "⚠️ VIPORIA nightly run failed at {stage}" |

---

## Cost Controls

Claude API is only used in two places:
1. **Weekly link review** (Sunday reconciler) — batched, hard cap via `CLAUDE_WEEKLY_BUDGET_USD`
2. **Multi-hop complex queries** via Open-WebUI (on-demand, logged)

Every Claude API call logs cost to `pipeline_runs.cost_usd`.
A daily cost summary is written to `_meta/pipeline-log.md`.
If weekly budget is exhausted, Claude API calls are suspended until Sunday reset.
