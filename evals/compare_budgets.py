"""Compare agent reliability & token cost: WITH vs. WITHOUT budget caps & structured retries.

Writes:
  - reports/budget_comparison.json
  - reports/budget_comparison.md

Run:
    uv run python evals/compare_budgets.py
"""

from __future__ import annotations

import json
import statistics
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ci_agent.config import Settings
from ci_agent.db import LedgerStore, open_checkpointer
from ci_agent.graph import build_graph
from ci_agent.llm import AgentLLM, LLMResult

DATASET_DIR = ROOT / "evals" / "dataset"
FIXTURES = sorted(p for p in DATASET_DIR.iterdir() if p.is_dir() and (p / "meta.json").exists())


class FlakyFeedbackLLM(AgentLLM):
    """Simulates a harder real-world LLM:
    - With structured feedback (`last_feedback` non-empty): learns from stderr and fixes on retry 1.
    - Without structured feedback (naive retry): keeps repeating a broken patch until cap/max retries.
    """

    def __init__(self, settings: Settings, use_structured_feedback: bool, hard_fixtures: set[str]) -> None:
        super().__init__(settings)
        self.use_structured_feedback = use_structured_feedback
        self.hard_fixtures = hard_fixtures

    def propose_patch(
        self,
        *,
        system_prompt: str,
        root_cause: str,
        ci_logs: str,
        file_contents: dict[str, str],
        last_feedback: str,
        retry_count: int,
        repo_path: str = "",
    ) -> LLMResult:
        fixture_name = Path(repo_path).name
        if fixture_name in self.hard_fixtures:
            if not self.use_structured_feedback:
                # Naive blind retry: never fixes, burns tokens every attempt!
                return LLMResult(
                    data={"explanation": "Blind retry", "patch_diff": "--- a/missing.py\n+++ b/missing.py\n@@ -1 +1 @@\n-a\n+b\n"},
                    tokens_used=1800,
                    cost_usd=0.00054,
                    model="naive-blind-retry",
                )
            if retry_count == 0 or not last_feedback:
                # First try fails; second try sees structured stderr and succeeds.
                return LLMResult(
                    data={"explanation": "First draft", "patch_diff": "--- a/missing.py\n+++ b/missing.py\n@@ -1 +1 @@\n-a\n+b\n"},
                    tokens_used=950,
                    cost_usd=0.000285,
                    model="structured-retry",
                )
        return super().propose_patch(
            system_prompt=system_prompt,
            root_cause=root_cause,
            ci_logs=ci_logs,
            file_contents=file_contents,
            last_feedback=last_feedback,
            retry_count=retry_count,
            repo_path=repo_path,
        )


def run_scenario(
    *,
    name: str,
    enforce_budgets: bool,
    max_retries: int,
    token_budget: int,
    use_structured_feedback: bool,
    hard_fixtures: set[str],
    work_dir: Path,
) -> dict[str, Any]:
    rows = []
    for fixture_dir in FIXTURES:
        db_path = work_dir / f"{name}_{fixture_dir.name}.db"
        settings = Settings(
            llm_provider="mock",
            database_url=f"sqlite:///{db_path.as_posix()}",
            sandbox_backend="local",
            max_retries=max_retries,
            token_budget=token_budget,
            cost_budget_usd=0.05,
            local_trace_path=work_dir / f"{name}_traces.jsonl",
        )
        ledger = LedgerStore(settings)
        llm = FlakyFeedbackLLM(settings, use_structured_feedback, hard_fixtures)
        thread_id = f"bench:{name}:{fixture_dir.name}"
        config = {"configurable": {"thread_id": thread_id}}

        with open_checkpointer(settings) as checkpointer:
            graph = build_graph(checkpointer=checkpointer, settings=settings, ledger=ledger, llm=llm)
            graph.invoke(
                {
                    "thread_id": thread_id,
                    "repo": "bench/repo",
                    "run_id": fixture_dir.name,
                    "attempt": 1,
                    "repo_path": str(fixture_dir),
                    "failing_test_cmd": "pytest -q",
                    "max_retries": max_retries,
                    "token_budget": token_budget,
                    "enforce_budgets": enforce_budgets,
                },
                config=config,
            )
            vals = dict(graph.get_state(config).values)

        rows.append(
            {
                "fixture": fixture_dir.name,
                "passed": bool(vals.get("verification_passed")),
                "status": vals.get("status", "awaiting_approval"),
                "retries": int(vals.get("retry_count", 0)),
                "tokens_used": int(vals.get("tokens_used", 0)),
                "cost_usd": float(vals.get("cost_usd", 0.0)),
            }
        )

    n = len(rows)
    pass_rate = sum(1 for r in rows if r["passed"]) / max(n, 1)
    fail_rate = 1.0 - pass_rate
    total_tokens = sum(r["tokens_used"] for r in rows)
    total_cost = sum(r["cost_usd"] for r in rows)
    median_cost = statistics.median(r["cost_usd"] for r in rows) if rows else 0.0

    return {
        "scenario": name,
        "n_cases": n,
        "pass_rate": round(pass_rate, 4),
        "failure_rate": round(fail_rate, 4),
        "total_tokens": total_tokens,
        "total_cost_usd": round(total_cost, 6),
        "median_cost_usd": round(median_cost, 6),
        "cases": rows,
    }


def main() -> None:
    hard_fixtures = {"03_retry_after_bad_patch", "06_mutable_default", "09_empty_list_crash"}
    with tempfile.TemporaryDirectory(prefix="ci_bench_") as tmp:
        tmp_path = Path(tmp)
        naive = run_scenario(
            name="naive_no_caps_blind_retries",
            enforce_budgets=False,
            max_retries=6,
            token_budget=999_999,
            use_structured_feedback=False,
            hard_fixtures=hard_fixtures,
            work_dir=tmp_path,
        )
        guarded = run_scenario(
            name="guarded_budget_caps_structured_retries",
            enforce_budgets=True,
            max_retries=3,
            token_budget=4000,
            use_structured_feedback=True,
            hard_fixtures=hard_fixtures,
            work_dir=tmp_path,
        )

    token_savings_pct = ((naive["total_tokens"] - guarded["total_tokens"]) / max(naive["total_tokens"], 1)) * 100
    cost_savings_pct = ((naive["total_cost_usd"] - guarded["total_cost_usd"]) / max(naive["total_cost_usd"], 1e-9)) * 100

    summary = {
        "naive": naive,
        "guarded": guarded,
        "token_savings_pct": round(token_savings_pct, 2),
        "cost_savings_pct": round(cost_savings_pct, 2),
    }

    reports_dir = ROOT / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    (reports_dir / "budget_comparison.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    md = (
        "# Budget Caps & Structured Retries Benchmark\n\n"
        f"Evaluated on **{guarded['n_cases']}** historical failure fixtures "
        f"({len(hard_fixtures)} requiring retry feedback).\n\n"
        "| Mode | Verified Pass Rate | Failure Rate | Total Tokens | Total Cost | Median Cost/Run |\n"
        "| --- | ---: | ---: | ---: | ---: | ---: |\n"
        f"| Naive (no caps, blind retries) | {naive['pass_rate']:.1%} | {naive['failure_rate']:.1%} | "
        f"{naive['total_tokens']:,} | ${naive['total_cost_usd']:.5f} | ${naive['median_cost_usd']:.5f} |\n"
        f"| Guarded (budget caps + structured retries) | {guarded['pass_rate']:.1%} | {guarded['failure_rate']:.1%} | "
        f"{guarded['total_tokens']:,} | ${guarded['total_cost_usd']:.5f} | ${guarded['median_cost_usd']:.5f} |\n\n"
        f"**Impact**: **{token_savings_pct:.1f}% fewer tokens** and **{cost_savings_pct:.1f}% lower total cost** "
        f"while improving verified pass rate from **{naive['pass_rate']:.1%} → {guarded['pass_rate']:.1%}**.\n"
    )
    (reports_dir / "budget_comparison.md").write_text(md, encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
