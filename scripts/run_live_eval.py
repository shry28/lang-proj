"""Run the full 10-fixture eval suite against the LIVE stack (Gemini + Docker + Postgres + Langfuse).

Writes:
  - reports/live_gemini_eval.json
  - reports/live_gemini_eval.md

Run:
    uv run python scripts/run_live_eval.py
"""

from __future__ import annotations

import json
import statistics
import sys
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ci_agent.config import get_settings
from ci_agent.db import LedgerStore, open_checkpointer
from ci_agent.graph import build_graph
from ci_agent.observability import Tracer

DATASET_DIR = ROOT / "evals" / "dataset"
FIXTURES = sorted(p for p in DATASET_DIR.iterdir() if p.is_dir() and (p / "meta.json").exists())


def main() -> int:
    s = get_settings()
    if s.llm_provider != "gemini" or not s.gemini_api_key:
        print("ERROR: Set LLM_PROVIDER=gemini and GEMINI_API_KEY in .env first.")
        return 1

    ledger = LedgerStore(s)
    tracer = Tracer(s)
    batch_id = uuid.uuid4().hex[:6]
    results: list[dict[str, Any]] = []

    print(f"=== LIVE EVAL ({s.llm_model} | postgres={s.is_postgres} | langfuse={tracer._client is not None}) ===")
    for idx, fixture_dir in enumerate(FIXTURES, start=1):
        meta = json.loads((fixture_dir / "meta.json").read_text(encoding="utf-8"))
        run_id = f"eval-{batch_id}-{fixture_dir.name}"
        thread_id = f"shry28/lang-proj:{run_id}:1"
        config = {"configurable": {"thread_id": thread_id}}

        ledger.upsert_job(
            thread_id=thread_id,
            repo="shry28/lang-proj",
            run_id=run_id,
            attempt=1,
            status="queued",
        )

        print(f"[{idx}/{len(FIXTURES)}] {fixture_dir.name} ...", end=" ", flush=True)
        try:
            with open_checkpointer(s) as cp:
                graph = build_graph(checkpointer=cp, settings=s, ledger=ledger, tracer=tracer)
                graph.invoke(
                    {
                        "thread_id": thread_id,
                        "repo": "shry28/lang-proj",
                        "run_id": run_id,
                        "attempt": 1,
                        "repo_path": str(fixture_dir),
                        "failing_test_cmd": "pytest -q",
                    },
                    config=config,
                )
                vals = dict(graph.get_state(config).values)

            passed = bool(vals.get("verification_passed"))
            retries = int(vals.get("retry_count", 0))
            tokens = int(vals.get("tokens_used", 0))
            cost = float(vals.get("cost_usd", 0.0))
            inspected = set(vals.get("file_contents", {}).keys()) | set(vals.get("suspect_files", []))
            traj_ok = all(f in inspected for f in meta.get("suspect_files", []))
            pass_at_1 = passed and retries == 0

            row = {
                "fixture": fixture_dir.name,
                "category": meta.get("error_category", ""),
                "verified_patch": passed,
                "pass_at_1": pass_at_1,
                "trajectory_ok": traj_ok,
                "retries": retries,
                "tokens_used": tokens,
                "cost_usd": round(cost, 6),
                "trace_id": vals.get("trace_id", ""),
            }
            print(
                f"{'PASS' if passed else 'FAIL'} "
                f"(retries={retries}, tokens={tokens}, cost=${cost:.5f}, traj={'OK' if traj_ok else 'MISS'})"
            )
        except Exception as exc:
            row = {
                "fixture": fixture_dir.name,
                "category": meta.get("error_category", ""),
                "verified_patch": False,
                "pass_at_1": False,
                "trajectory_ok": False,
                "retries": 0,
                "tokens_used": 0,
                "cost_usd": 0.0,
                "error": str(exc),
            }
            print(f"ERROR: {exc}")
        results.append(row)

    tracer.flush()

    n = len(results)
    verified_rate = sum(1 for r in results if r["verified_patch"]) / max(n, 1)
    pass1_rate = sum(1 for r in results if r["pass_at_1"]) / max(n, 1)
    traj_rate = sum(1 for r in results if r["trajectory_ok"]) / max(n, 1)
    total_tokens = sum(r["tokens_used"] for r in results)
    total_cost = sum(r["cost_usd"] for r in results)
    median_cost = statistics.median(r["cost_usd"] for r in results) if results else 0.0

    summary = {
        "model": s.llm_model,
        "n_cases": n,
        "verified_patch_rate": round(verified_rate, 4),
        "pass_at_1": round(pass1_rate, 4),
        "trajectory_accuracy": round(traj_rate, 4),
        "total_tokens": total_tokens,
        "total_cost_usd": round(total_cost, 6),
        "median_cost_usd": round(median_cost, 6),
        "cases": results,
    }

    reports_dir = ROOT / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    (reports_dir / "live_gemini_eval.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    lines = [
        f"# Live Eval Report — `{s.llm_model}` + Docker + PostgreSQL + Langfuse",
        "",
        f"- **Cases**: {n}",
        f"- **Verified Patch Rate**: **{verified_rate:.1%}** ({sum(r['verified_patch'] for r in results)}/{n})",
        f"- **pass@1**: **{pass1_rate:.1%}** ({sum(r['pass_at_1'] for r in results)}/{n})",
        f"- **Trajectory Accuracy** (right suspect file inspected): **{traj_rate:.1%}**",
        f"- **Total Tokens**: {total_tokens:,}",
        f"- **Total Cost**: ${total_cost:.5f}",
        f"- **Median Cost / Run**: ${median_cost:.5f}",
        "",
        "| Fixture | Category | Verified | pass@1 | Trajectory | Retries | Tokens | Cost |",
        "| --- | --- | :---: | :---: | :---: | ---: | ---: | ---: |",
    ]
    for r in results:
        lines.append(
            f"| `{r['fixture']}` | {r['category']} | "
            f"{'✅' if r['verified_patch'] else '❌'} | "
            f"{'✅' if r['pass_at_1'] else '❌'} | "
            f"{'✅' if r['trajectory_ok'] else '❌'} | "
            f"{r['retries']} | {r['tokens_used']:,} | ${r['cost_usd']:.5f} |"
        )
    md = "\n".join(lines) + "\n"
    (reports_dir / "live_gemini_eval.md").write_text(md, encoding="utf-8")
    print("\n" + md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
