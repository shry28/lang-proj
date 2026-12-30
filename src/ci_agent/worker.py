"""Durable execution helpers for starting, resuming, and recovering CI agent jobs."""

from __future__ import annotations

from typing import Any

from langgraph.types import Command

from ci_agent.config import Settings, get_settings
from ci_agent.db import LedgerStore, open_checkpointer
from ci_agent.graph import build_graph


def start_job(
    *,
    thread_id: str,
    repo: str,
    run_id: str,
    repo_path: str,
    failing_test_cmd: str = "pytest -q",
    attempt: int = 1,
    fixture_id: str | None = None,
    enforce_budgets: bool = True,
    settings: Settings | None = None,
    interrupt_before: list[str] | None = None,
) -> dict[str, Any]:
    """Start (or resume from last checkpoint) a CI remediation job."""
    cfg = settings or get_settings()
    ledger = LedgerStore(cfg)
    ledger.upsert_job(
        thread_id=thread_id,
        repo=repo,
        run_id=run_id,
        attempt=attempt,
        status="queued",
        payload={"repo_path": repo_path, "failing_test_cmd": failing_test_cmd, "fixture_id": fixture_id},
    )

    initial_state: dict[str, Any] = {
        "thread_id": thread_id,
        "repo": repo,
        "run_id": run_id,
        "attempt": attempt,
        "fixture_id": fixture_id,
        "repo_path": repo_path,
        "failing_test_cmd": failing_test_cmd,
        "enforce_budgets": enforce_budgets,
    }

    with open_checkpointer(cfg) as checkpointer:
        graph = build_graph(checkpointer=checkpointer, settings=cfg, ledger=ledger)
        config = {"configurable": {"thread_id": thread_id}}
        snapshot = graph.get_state(config)
        # If a checkpoint already exists with pending nodes, resume instead of re-starting!
        if snapshot.values and snapshot.next:
            result = graph.invoke(None, config=config)
        else:
            if interrupt_before:
                graph = graph.with_config({"interrupt_before": interrupt_before})
            result = graph.invoke(initial_state, config=config)
        return dict(result)


def resume_with_human_decision(
    *,
    thread_id: str,
    decision: str,
    comment: str = "",
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Resume a paused `interrupt()` thread after human approve/reject."""
    cfg = settings or get_settings()
    ledger = LedgerStore(cfg)
    with open_checkpointer(cfg) as checkpointer:
        graph = build_graph(checkpointer=checkpointer, settings=cfg, ledger=ledger)
        config = {"configurable": {"thread_id": thread_id}}
        result = graph.invoke(
            Command(resume={"decision": decision, "comment": comment}),
            config=config,
        )
        return dict(result)


def get_thread_state(thread_id: str, settings: Settings | None = None) -> dict[str, Any]:
    cfg = settings or get_settings()
    ledger = LedgerStore(cfg)
    with open_checkpointer(cfg) as checkpointer:
        graph = build_graph(checkpointer=checkpointer, settings=cfg, ledger=ledger)
        config = {"configurable": {"thread_id": thread_id}}
        snapshot = graph.get_state(config)
        return {
            "thread_id": thread_id,
            "next": list(snapshot.next),
            "values": dict(snapshot.values) if snapshot.values else {},
        }
