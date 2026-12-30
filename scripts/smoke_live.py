"""Live end-to-end smoke test for PostgreSQL + Gemini + Langfuse + Sandbox.

Never prints any secret values. Run:
    uv run python scripts/smoke_live.py
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

from langgraph.types import Command

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ci_agent.config import get_settings
from ci_agent.db import LedgerStore, open_checkpointer
from ci_agent.graph import build_graph
from ci_agent.observability import Tracer
from ci_agent.sandbox.runner import docker_is_available


def main() -> int:
    s = get_settings()
    print("=== LIVE CONFIG CHECK ===")
    print(f"  llm_provider   : {s.llm_provider} ({s.llm_model})")
    print(f"  has_gemini_key : {bool(s.gemini_api_key)}")
    print(f"  is_postgres    : {s.is_postgres}")
    print(f"  has_langfuse   : {s.has_langfuse}")
    print(f"  docker_running : {docker_is_available()}")

    print("\n=== 1. TESTING DATABASE (Ledger + Checkpointer) ===")
    ledger = LedgerStore(s)
    with open_checkpointer(s) as cp:
        print(f"  [OK] Checkpointer initialized: {type(cp).__name__}")

    print("\n=== 2. TESTING LANGFUSE CLIENT ===")
    tracer = Tracer(s)
    print(f"  [OK] Langfuse SDK active: {tracer._client is not None}")

    print("\n=== 3. RUNNING LIVE END-TO-END GRAPH ON 01_off_by_one ===")
    fixture_dir = ROOT / "evals" / "dataset" / "01_off_by_one"
    run_id = f"live-{uuid.uuid4().hex[:8]}"
    thread_id = f"shry28/lang-proj:{run_id}:1"
    config = {"configurable": {"thread_id": thread_id}}

    ledger.upsert_job(
        thread_id=thread_id,
        repo="shry28/lang-proj",
        run_id=run_id,
        attempt=1,
        status="queued",
    )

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
        snap = graph.get_state(config)
        vals = dict(snap.values)
        print(f"  paused_at          : {snap.next}")
        print(f"  root_cause         : {vals.get('root_cause', '')[:120]}")
        print(f"  reproduced         : {vals.get('reproduced')}")
        print(f"  verification_passed: {vals.get('verification_passed')}")
        print(f"  retries_used       : {vals.get('retry_count')}")
        print(f"  tokens_used        : {vals.get('tokens_used')}")
        print(f"  cost_usd           : ${vals.get('cost_usd', 0.0):.6f}")
        print(f"  trace_id           : {vals.get('trace_id')}")
        print(f"  repro_output       : {vals.get('repro_output', '')[:200]!r}")
        print(f"  verify_output      : {vals.get('verification_output', '')[:200]!r}")

        if snap.next == ("human_approval",):
            final = graph.invoke(
                Command(resume={"decision": "approve", "comment": "Live smoke test approved!"}),
                config=config,
            )
            print(f"  final_status       : {final.get('status')}")
            print(f"  pr_url             : {final.get('pr_url')}")
            print("\nSUCCESS: Live Postgres + Gemini + Langfuse end-to-end run PASSED!")
            return 0

        print(f"\nRun stopped at status={vals.get('status')} summary={vals.get('summary')}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
