# VIPORIA Documentation Audit

> Audit date: 2026-05-03
> Fixes applied: 2026-05-04
> Scope: All `.md` files + `.env.example` in root directory
> Files audited: ARCHITECTURE.md, SOLUTION.md, STACK.md, SCHEMA.md, PIPELINES.md, SCHEDULE.md, ROADMAP.md, CLAUDE.md, README.md, .env.example

---

## Fix Status

| ID | Title | Status |
|----|-------|--------|
| C1 | Pipeline timing contradiction | ✅ Fixed — PIPELINES.md aligned to SCHEDULE.md |
| C2 | SearxNG undefined | ✅ Fixed — replaced with `duckduckgo-search` lib in all files |
| C3 | Gemma4-9B doesn't exist | ✅ Fixed — corrected to Gemma 3 9B in SOLUTION.md |
| C4 | viporia_toc vector dim | ✅ Already present in SCHEMA.md — no change needed |
| H1 | note_id FK ambiguity | ✅ Already unambiguous in SQL — FK explicitly references items(id) |
| H2 | qdrant_ids type undefined | ✅ Already has `-- JSON array` comment in SCHEMA.md |
| H3 | Qwen2.5 models dated | ✅ Fixed — all model names updated to Qwen3 across all files |
| H4 | Open-WebUI + Uptime Kuma missing | ✅ Fixed — added as Docker services in STACK.md |
| H5 | rclone-python unreliable | ✅ Fixed — removed from deps, replaced with subprocess comment |
| H6 | sentence-transformers unused | ✅ Fixed — removed from deps |
| M1 | Reconciler timing conflict | ✅ Fixed — Sunday full run moved to 05:30 in SCHEDULE.md + ARCHITECTURE.md |
| M2 | Counter-signal belief metric | ✅ Already defined in PIPELINES.md (7+ inbound links threshold) |
| M3 | ROADMAP.md misleading checkmarks | ✅ Fixed — all `[x]` changed to `[ ]`, status legend added |
| M4 | Docker Engine version dated | ✅ Fixed — updated to 27.x+ in STACK.md and README.md |
| M5 | playwright install missing | ✅ Already in STACK.md External Tools section |
| M6 | LiteLLM prerequisite vague | ✅ Fixed — README.md now explains gateway requirement clearly |
| M7 | Sidecar framing inaccurate | ✅ Fixed — CLAUDE.md, ARCHITECTURE.md, README.md updated |
| M8 | Khoj vault write conflict | ✅ Fixed — resolution documented in ARCHITECTURE.md + CLAUDE.md |
| L4 | Telegram webhook HTTPS requirement | ✅ Fixed — documented in SOLUTION.md, STACK.md, env.example, README.md |
| L5 | MODEL_EMBED dimension warning | ✅ Fixed — warning comment added to env.example |

---

---

## Summary Scorecard

| File | Completeness | Accuracy | Internal Consistency | Cross-doc Consistency |
|---|---|---|---|---|
| ARCHITECTURE.md | ✅ Strong | ⚠️ Minor gaps | ✅ Good | ⚠️ SearxNG unresolved |
| SOLUTION.md | ✅ Strong | ❌ Gemma4 naming error | ✅ Good | ✅ Good |
| STACK.md | ⚠️ Missing services | ⚠️ Dated Docker version | ✅ Good | ❌ 3 services missing |
| SCHEMA.md | ⚠️ viporia_toc dim missing | ⚠️ Type ambiguity | ✅ Good | ⚠️ note_id ambiguity |
| PIPELINES.md | ✅ Strong | ✅ Good | ✅ Good | ❌ Timing contradicts SCHEDULE |
| SCHEDULE.md | ✅ Strong | ✅ Good | ✅ Good | ❌ Timing contradicts PIPELINES |
| ROADMAP.md | ✅ Strong | ⚠️ Misleading checkmarks | ✅ Good | ✅ Good |
| CLAUDE.md | ✅ Strong | ⚠️ Sidecar framing | ✅ Good | ✅ Good |
| README.md | ✅ Good | ⚠️ LiteLLM prerequisite vague | ✅ Good | ✅ Good |
| .env.example | ✅ Strong | ✅ Good | ✅ Good | ✅ Good |

---

## Critical Issues (Must Fix Before Build)

### C1 — Pipeline Timing Contradiction (PIPELINES.md vs SCHEDULE.md)

**Severity: Critical** — These are the canonical timing specs. A contradiction means the orchestrator will be built to the wrong schedule.

| Pipeline | PIPELINES.md says | SCHEDULE.md says |
|---|---|---|
| Counter-Signal | nightly 2am | 00:00 (midnight) |
| Orphan Bridge | nightly 3am | 01:00 (1am) |
| TOC Engine | nightly 4am | (implicit from chain) |

**Recommendation:** SCHEDULE.md is the authoritative timing document. Align PIPELINES.md to it. Counter-Signal → 00:00, Orphan Bridge → 01:00.

---

### C2 — SearxNG Referenced but Never Defined (ARCHITECTURE.md, PIPELINES.md)

**Severity: Critical** — Both the Orphan Bridge and Counter-Signal modules reference "web search" as a capability. ARCHITECTURE.md mentions a "web agent (Playwright + SearxNG)" in the intelligence layer. SearxNG does not appear in:
- STACK.md services list
- docker-compose service definitions
- .env.example
- ROADMAP.md v1 scope

Without SearxNG (or an alternative), the web search path in both intelligence modules is unbuildable.

**Recommendation:** Make a decision and document it. Options:
1. Add SearxNG as a Docker service in STACK.md + docker-compose, add `SEARXNG_URL` to .env.example
2. Replace with a free web search API (e.g. DuckDuckGo via `duckduckgo-search` Python lib — no API key, no infra)
3. Mark web search as v2 scope and restrict orphan/counter modules to vault-only search in v1

---

### C3 — Gemma4-9B Does Not Exist (SOLUTION.md)

**Severity: Critical** — SOLUTION.md justifies the Qwen2.5-14B selection partly by rejecting "Gemma4-9B (too small)". As of August 2025, Google's Gemma lineup is Gemma 1, Gemma 2, and Gemma 3. There is no "Gemma4" model.

**Recommendation:** Correct to "Gemma 3 9B" or "Gemma 2 9B" depending on which model was actually considered. The decision stands — just fix the name so the rationale is accurate.

---

### C4 — viporia_toc Vector Dimension Unspecified (SCHEMA.md)

**Severity: Critical** — SCHEMA.md fully specifies `viporia_chunks` as 768-dim (nomic-embed-text). The `viporia_toc` collection is defined with payloads but **no vector dimension is stated**. Qdrant collection creation will fail without this.

**Recommendation:** Specify 768-dim for `viporia_toc` (cluster summaries embedded with nomic-embed-text, same model). Add this to SCHEMA.md.

---

## High Issues (Fix Before Service Implementation)

### H1 — note_id Foreign Key Ambiguity (SCHEMA.md)

The `cluster_members` table uses a `note_id` column. The `items` table has both an `id` (UUID) and a `vault_path` (string). It is unclear whether `note_id` in `cluster_members` refers to `items.id` (UUID) or `items.vault_path`.

The same ambiguity exists in the `links` table (`source_note_id`, `target_note_id`) and `recommendations` table.

**Recommendation:** Standardize. Use `items.id` (UUID) as the foreign key throughout. Add a comment to SCHEMA.md making this explicit. The `vault_path` is mutable (notes can be renamed/moved) so it should not be used as a foreign key.

---

### H2 — qdrant_ids Column Type Undefined (SCHEMA.md)

The `items` table has a `qdrant_ids` column but its SQL type is not specified. This is a one-to-many relationship (one item → many chunks in Qdrant).

**Recommendation:** Specify `qdrant_ids TEXT` stored as a JSON array of UUID strings, or create a separate `item_chunks` join table (cleaner for querying). Document the choice.

---

### H3 — Qwen Models Are Dated — Qwen3 Is Available (SOLUTION.md, STACK.md, .env.example)

**Severity: High** — Qwen2.5 (14B and 32B) were the current generation at time of writing. Qwen3 was released in April 2025, which is before the build date of this project. Qwen3 models offer significantly better reasoning and instruction following at the same parameter counts.

Affected defaults in .env.example:
- `ENRICH_MODEL=qwen2.5:14b`
- `LINKER_MODEL=qwen2.5:32b`
- `TOC_MODEL=qwen2.5:14b`
- `ORPHAN_MODEL=qwen2.5:14b`
- `COUNTER_MODEL=qwen2.5:32b`

**Recommendation:** Evaluate Qwen3 14B and Qwen3 32B as drop-in replacements. Update .env.example defaults. Update SOLUTION.md rationale to reference Qwen3.

---

### H4 — Open-WebUI and Uptime Kuma Missing from STACK.md Services (STACK.md)

ROADMAP.md v1 scope includes both Open-WebUI and Uptime Kuma. ARCHITECTURE.md references Open-WebUI as the query interface. Neither appears in STACK.md's 13-service list or docker-compose plan.

**Recommendation:** Add both as Docker services in STACK.md:
- `open-webui`: image `ghcr.io/open-webui/open-webui:main`, port 3000
- `uptime-kuma`: image `louislam/uptime-kuma:latest`, port 3001 (or internal only)

---

### H5 — rclone-python Package Is Unreliable (STACK.md, services/vault/)

STACK.md lists `rclone-python` as a Python dependency for the vault service. This package (`rclone-python` on PyPI) is a thin, poorly-maintained wrapper. The standard production approach is to call the rclone binary directly via `subprocess`.

**Recommendation:** Remove `rclone-python` from dependencies. Use `subprocess.run(["rclone", "sync", ...])` in the vault service. The rclone binary is already listed as an external tool and will be on PATH.

---

### H6 — sentence-transformers Listed but Unused (STACK.md)

STACK.md Python dependencies include `sentence-transformers`. All embedding is done via LiteLLM calling nomic-embed-text on a remote node — sentence-transformers is not used anywhere in the described pipeline.

**Recommendation:** Remove `sentence-transformers` from dependencies unless there is a specific local fallback use case. If a local embedding fallback is desired, document it explicitly.

---

### H7 — Cross-Linker Dependency on Embeddings Not in Schedule (SCHEDULE.md)

PIPELINES.md correctly states that the cross-linker uses both embedding cosine scores AND Qwen reasoning. This means the cross-linker must run after embeddings are complete for the current batch.

SCHEDULE.md's dependency graph states the chain as: `Ingestion → Enrichment → Embedding → Linking → TOC → Reconciler → Sync`. This is correct but the daytime partial runs (06:00, 12:00, 18:00) show `Enrichment → Embedding → Linking` — which is also correct. However this dependency is never made explicit in a way the orchestrator can enforce (e.g. via a job completion check).

**Recommendation:** Add an explicit note to SCHEDULE.md that the orchestrator must gate each stage on the `/health` or `/run` response of the prior stage, not just a time offset. Consider documenting a minimum delay between Embedding complete and Linking start.

---

## Medium Issues (Address Before v1 Ship)

### M1 — Reconciler Timing Conflict (SCHEDULE.md)

The reconciler is described as the "single source of truth" for vault-Qdrant sync. However:
- Full ingestion + enrichment + embedding + linking chain can run until ~04:45
- TOC engine runs at 04:00
- Reconciler runs at 04:30 (Sunday full run)

On Sundays, the reconciler at 04:30 may start before the ingestion chain (ending at 04:45) completes, meaning it reconciles an incomplete state.

**Recommendation:** Push the Sunday reconciler to 05:30, or make it depend on all prior jobs completing rather than running on a fixed time.

---

### M2 — Counter-Signal "High-Confidence Belief" Has No Defined Metric (PIPELINES.md, SCHEMA.md)

PIPELINES.md says the counter-signal module "finds high-confidence beliefs." The `items` schema has a `quality_score` field but no "belief confidence" or "conviction score" field. There is no defined threshold or calculation for what makes a note a "high-confidence belief."

**Recommendation:** Either (a) repurpose `quality_score` with a threshold (e.g. `quality_score >= 0.8`) and document this in PIPELINES.md, or (b) add a `conviction_score` field to the `items` table in SCHEMA.md and define how the enricher calculates it.

---

### M3 — ROADMAP.md Checkmarks Are Misleading

All v1 items have ✅ checkmarks. This is a specification document for a system not yet built. The checkmarks imply completion.

**Recommendation:** Replace ✅ with a neutral marker (e.g. 📋 or `[ ]`) for v1 items and `[ ]` for v2 items. Reserve ✅ for items actually implemented. Consider adding a "Status" column: `spec` → `in-progress` → `done`.

---

### M4 — Docker Engine Version Is Dated (STACK.md)

STACK.md specifies Docker Engine 26.x. Docker Engine 27.x was released in mid-2024 and Docker Engine 28.x in early 2025. Specifying 26.x may cause installation scripts to pin an outdated version.

**Recommendation:** Update to `Docker Engine 27.x+` or simply `Docker Engine (latest stable)` to avoid chasing version numbers in documentation.

---

### M5 — Playwright chromium Install Step Not Captured (STACK.md, README.md)

`playwright` is listed as a Python dependency, but using Playwright requires a separate `playwright install chromium` command after pip install. This is not listed in README.md prerequisites or the (not-yet-built) setup.sh.

**Recommendation:** Add `playwright install chromium` to the setup.sh script and README.md setup steps.

---

### M6 — LiteLLM Gateway Prerequisite Is Vague (README.md)

README.md lists "LiteLLM" as a prerequisite with no indication that it runs as a separate gateway on a different machine (MS-01). A new user would try to pip install it and be confused.

**Recommendation:** Change the prerequisite to: "LiteLLM gateway running on a separate node (configured in `LITELLM_BASE_URL`). See SOLUTION.md for rationale." Link to SOLUTION.md.

---

### M7 — CLAUDE.md Sidecar Framing Is Architecturally Inaccurate (CLAUDE.md)

CLAUDE.md states: "VIPORIA runs as a sidecar extension to Khoj." This framing implies VIPORIA wraps or modifies Khoj. The actual architecture is co-location: VIPORIA and Khoj share a vault path and a LiteLLM gateway but are fully independent services with separate Qdrant collections, separate databases, and separate Docker stacks.

"Sidecar" has a specific meaning in container/microservice architecture (a helper container sharing resources with a primary container). VIPORIA is not that.

**Recommendation:** Change to: "VIPORIA co-exists with Khoj, sharing the Obsidian vault path and LiteLLM gateway. It does not modify or extend Khoj — both systems run independently." Update both CLAUDE.md and ARCHITECTURE.md introduction.

---

### M8 — Khoj Integration Points Lack Conflict Prevention (ARCHITECTURE.md)

ARCHITECTURE.md notes Khoj also writes to the vault. This violates the "one writer to vault" critical rule stated in CLAUDE.md. The rule says "only the `vault` service writes markdown files" but Khoj is acknowledged to also write to the vault.

**Recommendation:** Explicitly resolve this in ARCHITECTURE.md. Options:
1. Designate separate subdirectories (e.g. `Khoj/` prefix) that Khoj owns and VIPORIA never touches
2. Acknowledge the exception and document the risk
3. Configure Khoj to write to a different path and use rclone to merge — complex, probably not worth it

---

## Low Issues (Polish / Nice to Have)

### L1 — Netdata Not in Docker Compose Plan (STACK.md)

Netdata is listed under monitoring in STACK.md but not as a Docker service. It's typically installed on the host, not in Docker. This is fine but inconsistent with the "everything in Docker" approach.

**Recommendation:** Clarify whether Netdata runs on the host or in Docker, and document the installation method accordingly.

---

### L2 — WHISPER_MODEL Default Not Cross-Referenced (STACK.md vs .env.example)

STACK.md mentions "openai-whisper" as a dependency and SOLUTION.md says "Whisper medium." .env.example correctly defaults to `WHISPER_MODEL=medium`. But STACK.md doesn't state the recommended model, leaving someone reading only STACK.md without this context.

**Recommendation:** Add a note to STACK.md: "Default model: `medium` (see .env.example). `large-v3` for higher accuracy at the cost of ~3x compute."

---

### L3 — query-api Service Purpose Underspecified (STACK.md)

STACK.md lists `query-api` as a service on port 8000 but its role is not described beyond the port. ARCHITECTURE.md describes it as a two-stage RAG middleware sitting between Open-WebUI and Qdrant.

**Recommendation:** Add a one-line description for `query-api` in STACK.md service listing.

---

### L4 — Telegram Webhook vs Polling Not Resolved (STACK.md, PIPELINES.md)

STACK.md says "python-telegram-bot + FastAPI webhook" and the service uses port 8443. PIPELINES.md describes the bot logic correctly. But .env.example has `TELEGRAM_WEBHOOK_URL` as a required variable, which means the bot requires a publicly accessible HTTPS endpoint — which conflicts with "offline-first" and "self-hosted on Borgcube."

**Recommendation:** Consider documenting the HTTPS exposure requirement (e.g. Cloudflare Tunnel, ngrok, or a VPS reverse proxy). Alternatively, switch to polling mode (`python-telegram-bot` supports both) and remove the webhook infrastructure. Polling is simpler for a single-user bot on a private server.

---

### L5 — EMBED_MODEL Default Inconsistency (STACK.md vs .env.example)

STACK.md lists "nomic-embed-text" as the embedding model. .env.example sets `EMBED_MODEL=nomic-embed-text`. But the Qdrant collection is defined as 768-dim, which matches `nomic-embed-text v1`. If someone swaps to `nomic-embed-text-v1.5` (1024-dim) or another model, the Qdrant collection would need to be recreated.

**Recommendation:** Add a warning comment in SCHEMA.md and .env.example: "Changing EMBED_MODEL requires recreating Qdrant collections from scratch. nomic-embed-text v1 = 768-dim. Do not change after initial setup without a full re-index."

---

## Missing References Checklist

| Referenced In | What Is Referenced | Where It Should Be Defined | Status |
|---|---|---|---|
| ARCHITECTURE.md | SearxNG (web agent) | STACK.md services | ❌ Missing |
| ARCHITECTURE.md | Khoj version compatibility | STACK.md or SOLUTION.md | ❌ Undocumented |
| STACK.md | Open-WebUI Docker service | STACK.md services list | ❌ Missing |
| STACK.md | Uptime Kuma Docker service | STACK.md services list | ❌ Missing |
| README.md | scripts/setup.sh | scripts/ directory | ❌ Not yet built |
| README.md | scripts/health_check.sh | scripts/ directory | ❌ Not yet built |
| SCHEDULE.md | Python `schedule` library job IDs | PIPELINES.md or ORCHESTRATOR spec | ❌ Not documented |
| PIPELINES.md | `/run` endpoint contract | Each service API spec | ❌ Not documented |
| SCHEMA.md | viporia_toc vector dimension | SCHEMA.md | ❌ Missing |
| .env.example | `SEARXNG_URL` | .env.example | ❌ Missing (if SearxNG used) |
| CLAUDE.md | docker-compose.yml (in document map) | Root directory | ❌ Not yet built |

---

## Recommended Fix Priority Order

1. **C1** — Align pipeline timing (30 min — one doc edit)
2. **C2** — Decide on SearxNG vs DuckDuckGo and document (1 hr)
3. **C3** — Fix Gemma4 → Gemma 3 9B (5 min)
4. **C4** — Add viporia_toc vector dimension to SCHEMA.md (5 min)
5. **H1** — Clarify note_id foreign key type across SCHEMA.md (15 min)
6. **H2** — Specify qdrant_ids column type (15 min)
7. **H3** — Evaluate and update to Qwen3 model defaults (1 hr to evaluate, 15 min to document)
8. **H4** — Add Open-WebUI + Uptime Kuma to STACK.md (15 min)
9. **H5** — Remove rclone-python, document subprocess approach (10 min)
10. **H6** — Remove sentence-transformers (5 min)
11. **M3** — Fix ROADMAP.md checkmarks (10 min)
12. **M7** — Fix sidecar framing in CLAUDE.md + ARCHITECTURE.md (15 min)
13. **M8** — Resolve Khoj vault write conflict (20 min discussion + doc)
14. **L4** — Decide on Telegram webhook vs polling (15 min)
15. Remaining M and L items in any order

---

*Audit generated by Claude Code — 2026-05-03*
