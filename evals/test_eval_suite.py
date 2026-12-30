"""Eval suite checking BOTH trajectory (right log/file inspected) AND deterministic outcome (tests pass)."""

from __future__ import annotations

import json
import statistics
from pathlib import Path

import pytest

from ci_agent.config import Settings
from ci_agent.db import LedgerStore, open_checkpointer
from ci_agent.graph import build_graph

DATASET_DIR = Path(__file__).resolve().parent / "dataset"
FIXTURES = sorted(p for p in DATASET_DIR.iterdir() if p.is_dir() and (p / "meta.json").exists())


def _run_fixture(fixture_dir: Path, tmp_path: Path) -> dict:
    db_path = tmp_path / f"{fixture_dir.name}.db"
    settings = Settings(
        llm_provider="mock",
        database_url=f"sqlite:///{db_path.as_posix()}",
        sandbox_backend="local",
        max_retries=3,
        local_trace_path=tmp_path / "traces.jsonl",
    )
    ledger = LedgerStore(settings)
    thread_id = f"eval/repo:{fixture_dir.name}:1"
    config = {"configurable": {"thread_id": thread_id}}

    with open_checkpointer(settings) as checkpointer:
        graph = build_graph(checkpointer=checkpointer, settings=settings, ledger=ledger)
        graph.invoke(
            {
                "thread_id": thread_id,
                "repo": "eval/repo",
                "run_id": fixture_dir.name,
                "attempt": 1,
                "repo_path": str(fixture_dir),
                "failing_test_cmd": "pytest -q",
            },
            config=config,
        )
        snap = graph.get_state(config)
        return dict(snap.values)


@pytest.mark.parametrize("fixture_dir", FIXTURES, ids=[f.name for f in FIXTURES])
def test_fixture_trajectory_and_outcome(fixture_dir: Path, tmp_path: Path) -> None:
    meta = json.loads((fixture_dir / "meta.json").read_text(encoding="utf-8"))
    state = _run_fixture(fixture_dir, tmp_path)

    # 1. Trajectory check: did the agent inspect logs and the expected suspect file?
    tools_used = {tc["tool"] for tc in state.get("tool_calls", [])}
    assert "get_workflow_logs" in tools_used
    assert "read_repo_file" in tools_used
    for expected_file in meta["suspect_files"]:
        assert expected_file in state.get("suspect_files", []), (
            f"Agent missed suspect file {expected_file} in {fixture_dir.name}"
        )

    # 2. Deterministic outcome check: sandbox confirmed the patch makes tests pass.
    assert state.get("reproduced") is True
    assert state.get("verification_passed") is True


def run_and_write_report(output_path: Path, work_dir: Path) -> dict:
    results = []
    for fixture_dir in FIXTURES:
        state = _run_fixture(fixture_dir, work_dir)
        results.append(
            {
                "fixture": fixture_dir.name,
                "passed": bool(state.get("verification_passed")),
                "retries": int(state.get("retry_count", 0)),
                "tokens_used": int(state.get("tokens_used", 0)),
                "cost_usd": float(state.get("cost_usd", 0.0)),
            }
        )
    pass_rate = sum(1 for r in results if r["passed"]) / max(len(results), 1)
    median_cost = statistics.median(r["cost_usd"] for r in results) if results else 0.0
    report = {
        "n_cases": len(results),
        "pass_at_1": round(pass_rate, 4),
        "median_cost_usd": round(median_cost, 6),
        "cases": results,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report
