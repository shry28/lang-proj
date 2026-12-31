# Durable HITL CI Remediation Agent (LangGraph + Langfuse)

An autonomous **CI Failure Triage & Safe Patch Agent** built to demonstrate real agent reliability: durable checkpointing, kill-and-resume crash recovery, ephemeral sandboxed verification, read-only vs. write tool separation, human-in-the-loop `interrupt()` approval, Langfuse observability/prompt versioning, and a GitHub Actions eval regression gate.

Everything runs **100% free and locally** out of the box (offline `mock` LLM + local SQLite/Docker Postgres + built-in Web Approval UI + local JSONL trace fallback). You can plug in free-tier **Google Gemini**, **Docker Postgres**, and **Langfuse Cloud** keys whenever you're ready.

## Quickstart (Zero Paid Keys Needed)

```powershell
# 1. Install dependencies (uses uv + Python 3.12)
uv sync --extra dev

# 2. Run all unit, integration, and eval tests
uv run pytest -v

# 3. Run the 60-second kill-and-resume demo!
uv run python scripts/demo_kill_resume.py

# 4. Run the budget caps vs. naive retries benchmark
uv run python evals/compare_budgets.py

# 5. Prove the regression gate blocks a bad prompt/model change
uv run python scripts/demo_regression_gate.py

# 6. Run the regression gate (same command GitHub Actions runs)
uv run python evals/check_regression.py
```

## Live Eval Results (`gemini-2.5-flash` + Docker + PostgreSQL + Langfuse)

From `uv run python scripts/run_live_eval.py` across **10** historical-style failure fixtures:

- **Verified Patch Rate**: **100.0%** (10/10)
- **pass@1**: **100.0%** (10/10, 0 retries needed)
- **Total Tokens**: 7,808
- **Total Cost**: $0.00234 (**$0.00023 median cost / run**)

| Fixture | Category | Verified | pass@1 | Retries | Tokens | Cost |
| --- | --- | :---: | :---: | ---: | ---: | ---: |
| `01_off_by_one` | off_by_one | ✅ | ✅ | 0 | 968 | $0.00029 |
| `02_type_error_none` | none_handling | ✅ | ✅ | 0 | 718 | $0.00022 |
| `03_retry_after_bad_patch` | logic_error_with_retry | ✅ | ✅ | 0 | 930 | $0.00028 |
| `04_key_error` | key_error | ✅ | ✅ | 0 | 763 | $0.00023 |
| `05_zero_division` | zero_division | ✅ | ✅ | 0 | 761 | $0.00023 |
| `06_mutable_default` | mutable_default_arg | ✅ | ✅ | 0 | 754 | $0.00023 |
| `07_case_sensitivity` | case_sensitivity | ✅ | ✅ | 0 | 741 | $0.00022 |
| `08_boundary_condition` | boundary_condition | ✅ | ✅ | 0 | 726 | $0.00022 |
| `09_empty_list_crash` | empty_input | ✅ | ✅ | 0 | 697 | $0.00021 |
| `10_rounding_error` | formatting_precision | ✅ | ✅ | 0 | 750 | $0.00022 |

## Benchmark Results (Budget Caps vs. Naive Retries)

From `uv run python evals/compare_budgets.py` (10 fixtures, 3 requiring structured retry feedback):

| Mode | Verified Pass Rate | Failure Rate | Total Tokens | Total Cost | Median Cost/Run |
| --- | ---: | ---: | ---: | ---: | ---: |
| Naive (no caps, blind retries) | 70.0% | 30.0% | 41,360 | $0.01241 | $0.00033 |
| Guarded (budget caps + structured retries) | 100.0% | 0.0% | 14,270 | $0.00428 | $0.00033 |

**Impact**: **65.5% fewer tokens** and **65.5% lower total cost** while raising verified pass rate from **70.0% → 100.0%**.

## Resume Bullet (Ready to Copy)

> Built a durable CI-failure remediation agent using LangGraph + PostgreSQL checkpointing and HITL `interrupt()` gates with ephemeral Docker sandboxing (`--network=none`), achieving **100% verified patch rate (10/10 pass@1, $0.00023 median cost/run)** on **10** Python/pytest failure fixtures with `gemini-2.5-flash`. Instrumented Langfuse v5 tracing, prompt versioning, and a GitHub Actions regression gate (trajectory + deterministic test evals + 15% cost cap), blocking regressions in CI and cutting simulated retry token cost **65.5%**.

## Run the Web Approval UI Locally

```powershell
# Optional: copy .env.example to .env and tweak settings
Copy-Item .env.example .env

# Start FastAPI server (serves the HITL Web Approval UI at http://127.0.0.1:8000)
uv run uvicorn ci_agent.api:app --reload
```

Then open **http://127.0.0.1:8000** in your browser. Trigger a sample fixture failure with:

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/demo/trigger `
  -ContentType "application/json" `
  -Body '{"fixture_dir":"evals/dataset/03_retry_after_bad_patch","repo":"demo/repo","run_id":"run-1"}'
```

## Upgrade Step-by-Step to the Full Stack (All Free)

1. **Real PostgreSQL Checkpointing**: Run `docker compose up -d postgres` and set `DATABASE_URL=postgresql://ci_agent:ci_agent_dev@localhost:5432/ci_agent` in `.env`.
2. **Real Docker Sandboxing**: Start Docker Desktop and set `SANDBOX_BACKEND=docker` (or leave `auto` — it detects Docker automatically).
3. **Real LLM (Free Tier)**: Create a free key in Google AI Studio, then set `LLM_PROVIDER=gemini` and `GEMINI_API_KEY=...` in `.env`.
4. **Langfuse Tracing & Prompt Versioning (Free Hobby Plan)**: Create a free account at Langfuse Cloud, paste `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` into `.env`.
5. **Expand Eval Suite**: Add more failing repo folders under `evals/dataset/` following `01_off_by_one/` until you hit 40–60 curated historical failures, then update `evals/baseline.json`.

## Architecture

- `src/ci_agent/state.py` — Typed `AgentState` with retry/token/cost budgets and append-only audit logs.
- `src/ci_agent/db.py` — `PostgresSaver` / `SqliteSaver` checkpointer + `jobs` & `action_ledger` tables for idempotency.
- `src/ci_agent/sandbox/` — Ephemeral test runner (Docker `--network=none` + local temp-dir fallback) & safe pure-Python unified diff applier.
- `src/ci_agent/tools/` — Physically separated `readonly.py` and approval-gated `write.py` tools.
- `src/ci_agent/graph.py` & `nodes.py` — LangGraph workflow with `interrupt()` before any write action.
- `src/ci_agent/observability.py` — Langfuse tracing, prompt versioning, and HITL/eval score logging.
- `src/ci_agent/api.py` — HMAC-verified GitHub webhook receiver + built-in HITL Web Approval UI.
- `scripts/demo_kill_resume.py` — Crashes the worker mid-run, restarts on the same `thread_id`, and proves zero duplicate completed steps.
- `evals/` & `.github/workflows/agent-eval.yml` — Trajectory + deterministic outcome evals and CI regression gate (`pass@1` drop or `>15%` median cost jump fails the PR).
