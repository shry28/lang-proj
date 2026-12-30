"""60-second Kill-and-Resume Demo!

Proves durable execution & idempotency:
1. Starts a CI remediation run backed by the configured checkpoint DB.
2. Intentionally crashes the worker mid-run (right after `triage_failure` is checkpointed).
3. Restarts a brand-new worker process on the SAME `thread_id`.
4. Asserts the resumed worker picks up at `reproduce_in_sandbox` WITHOUT re-running
   `fetch_context` or `triage_failure` (zero duplicate completed tool calls).
5. Approves the verified patch via HITL resume and verifies idempotent PR creation.

Run:
    uv run python scripts/demo_kill_resume.py
"""

from __future__ import annotations

import sys
from pathlib import Path

from langgraph.types import Command

# Allow running directly without installing package
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ci_agent.config import Settings
from ci_agent.db import LedgerStore, open_checkpointer
from ci_agent.graph import build_graph


def main() -> None:
    db_file = ROOT / ".tmp_kill_resume_demo.db"
    if db_file.exists():
        db_file.unlink()

    fixture_dir = ROOT / "evals" / "dataset" / "01_off_by_one"
    settings = Settings(
        llm_provider="mock",
        database_url=f"sqlite:///{db_file.as_posix()}",
        sandbox_backend="local",
        github_dry_run=True,
    )
    thread_id = "demo/repo:run-kill-resume:1"
    config = {"configurable": {"thread_id": thread_id}}
    ledger = LedgerStore(settings)

    print("=== STEP 1: Worker #1 starts and crashes after `triage_failure` ===")
    with open_checkpointer(settings) as checkpointer:
        graph = build_graph(checkpointer=checkpointer, settings=settings, ledger=ledger)
        try:
            for event in graph.stream(
                {
                    "thread_id": thread_id,
                    "repo": "demo/repo",
                    "run_id": "run-kill-resume",
                    "attempt": 1,
                    "repo_path": str(fixture_dir),
                    "failing_test_cmd": "pytest -q",
                },
                config=config,
                stream_mode="updates",
            ):
                node_name = next(iter(event.keys()))
                print(f"  [worker-1] completed node: {node_name}")
                if node_name == "triage_failure":
                    raise RuntimeError("SIMULATED WORKER CRASH (SIGKILL)!")
        except RuntimeError as exc:
            print(f"  [worker-1] CRASHED: {exc}")

    print("\n=== STEP 2: Worker #2 restarts from checkpoint (same thread_id) ===")
    with open_checkpointer(settings) as checkpointer:
        graph = build_graph(checkpointer=checkpointer, settings=settings, ledger=ledger)
        snap = graph.get_state(config)
        print(f"  [worker-2] loaded checkpoint -> next node: {snap.next}")
        print(f"  [worker-2] already completed steps: {snap.values.get('completed_steps')}")

        for event in graph.stream(None, config=config, stream_mode="updates"):
            node_name = next(iter(event.keys()))
            print(f"  [worker-2] completed node: {node_name}")

        paused = graph.get_state(config)
        print(f"  [worker-2] paused for HITL approval at: {paused.next}")
        assert paused.next == ("human_approval",)

    print("\n=== STEP 3: Human clicks APPROVE -> resumes to idempotent PR write ===")
    with open_checkpointer(settings) as checkpointer:
        graph = build_graph(checkpointer=checkpointer, settings=settings, ledger=ledger)
        final_state = graph.invoke(
            Command(resume={"decision": "approve", "comment": "Looks minimal and tests pass!"}),
            config=config,
        )

    steps = final_state["completed_steps"]
    print(f"\nCompleted steps: {steps}")
    print(f"PR opened: {final_state['pr_url']}")
    assert steps.count("fetch_context") == 1, "fetch_context should run ONCE!"
    assert steps.count("triage_failure") == 1, "triage_failure should run ONCE!"
    assert steps.count("open_pr") == 1, "open_pr should run ONCE!"
    print("\nSUCCESS: Resumed cleanly from checkpoint with ZERO duplicate completed steps!")

    if db_file.exists():
        db_file.unlink()


if __name__ == "__main__":
    main()
