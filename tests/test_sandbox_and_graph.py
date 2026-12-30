"""Unit and integration tests for sandbox safety, tool separation, durability, and HITL."""

from __future__ import annotations

from pathlib import Path

import pytest
from langgraph.types import Command

from ci_agent.config import Settings
from ci_agent.db import LedgerStore, open_checkpointer
from ci_agent.graph import build_graph
from ci_agent.sandbox import PatchApplyError, SandboxRunner, apply_unified_diff
from ci_agent.tools.readonly import READONLY_TOOL_NAMES
from ci_agent.tools.write import WRITE_TOOL_NAMES, open_pull_request

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_01 = ROOT / "evals" / "dataset" / "01_off_by_one"
FIXTURE_03 = ROOT / "evals" / "dataset" / "03_retry_after_bad_patch"


def test_readonly_and_write_tools_are_disjoint() -> None:
    assert READONLY_TOOL_NAMES.isdisjoint(WRITE_TOOL_NAMES)


def test_patch_applier_blocks_path_traversal(tmp_path: Path) -> None:
    bad_diff = "--- a/../evil.py\n+++ b/../evil.py\n@@ -1 +1 @@\n-x\n+y\n"
    with pytest.raises(PatchApplyError):
        apply_unified_diff(tmp_path, bad_diff)


def test_sandbox_reproduces_failure_and_verifies_fix() -> None:
    settings = Settings(sandbox_backend="local")
    runner = SandboxRunner(settings)

    before = runner.run_tests(FIXTURE_01, command="pytest -q", patch_diff=None)
    assert not before.passed

    good_diff = (
        "--- a/pagination.py\n"
        "+++ b/pagination.py\n"
        "@@ -1,5 +1,5 @@\n"
        " def paginate(items: list[int], page: int, page_size: int) -> list[int]:\n"
        '     """Return 1-indexed page of items."""\n'
        "-    start = page * page_size\n"
        "+    start = (page - 1) * page_size\n"
        "     end = start + page_size\n"
        "     return items[start:end]\n"
    )
    after = runner.run_tests(FIXTURE_01, command="pytest -q", patch_diff=good_diff)
    assert after.passed


def test_structured_retry_succeeds_after_bad_first_patch(tmp_path: Path) -> None:
    db_path = tmp_path / "retry.db"
    settings = Settings(
        llm_provider="mock",
        database_url=f"sqlite:///{db_path.as_posix()}",
        sandbox_backend="local",
        max_retries=3,
    )
    ledger = LedgerStore(settings)
    thread_id = "test/repo:retry-1:1"
    config = {"configurable": {"thread_id": thread_id}}

    with open_checkpointer(settings) as checkpointer:
        graph = build_graph(checkpointer=checkpointer, settings=settings, ledger=ledger)
        graph.invoke(
            {
                "thread_id": thread_id,
                "repo": "test/repo",
                "run_id": "retry-1",
                "attempt": 1,
                "repo_path": str(FIXTURE_03),
                "failing_test_cmd": "pytest -q",
            },
            config=config,
        )
        snap = graph.get_state(config)
        assert snap.next == ("human_approval",)
        assert snap.values["verification_passed"] is True
        assert snap.values["retry_count"] == 1  # failed once, succeeded on retry!

        res = graph.invoke(Command(resume={"decision": "reject", "comment": "test reject"}), config=config)
        assert res["status"] == "rejected"
        assert res.get("pr_url", "") == ""


def test_idempotent_open_pull_request_deduplicates(tmp_path: Path) -> None:
    db_path = tmp_path / "idem.db"
    settings = Settings(database_url=f"sqlite:///{db_path.as_posix()}", github_dry_run=True)
    ledger = LedgerStore(settings)

    first = open_pull_request(
        thread_id="demo/repo:1:1",
        repo="demo/repo",
        run_id="1",
        root_cause="off by one",
        patch_diff="--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-1\n+2\n",
        patch_explanation="fix",
        ledger=ledger,
        settings=settings,
    )
    second = open_pull_request(
        thread_id="demo/repo:1:1",
        repo="demo/repo",
        run_id="1",
        root_cause="off by one",
        patch_diff="--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-1\n+2\n",
        patch_explanation="fix",
        ledger=ledger,
        settings=settings,
    )
    assert first["deduplicated"] is False
    assert second["deduplicated"] is True
    assert first["pr_url"] == second["pr_url"]


def test_budget_cap_stops_runaway_retries(tmp_path: Path) -> None:
    db_path = tmp_path / "budget.db"
    settings = Settings(
        llm_provider="mock",
        database_url=f"sqlite:///{db_path.as_posix()}",
        sandbox_backend="local",
        max_retries=5,
        token_budget=500,  # tiny cap forces budget stop
    )
    ledger = LedgerStore(settings)
    thread_id = "test/repo:budget-1:1"
    config = {"configurable": {"thread_id": thread_id}}

    with open_checkpointer(settings) as checkpointer:
        graph = build_graph(checkpointer=checkpointer, settings=settings, ledger=ledger)
        res = graph.invoke(
            {
                "thread_id": thread_id,
                "repo": "test/repo",
                "run_id": "budget-1",
                "attempt": 1,
                "repo_path": str(FIXTURE_03),
                "failing_test_cmd": "pytest -q",
                "token_budget": 500,
                "enforce_budgets": True,
            },
            config=config,
        )
        assert res["status"] == "failed_budget"
        assert res["retry_count"] == 1  # stopped before spinning through all 5 retries
