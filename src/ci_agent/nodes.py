"""LangGraph node implementations and conditional routing logic."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from langgraph.types import interrupt

from ci_agent.config import Settings
from ci_agent.db import LedgerStore
from ci_agent.llm import AgentLLM
from ci_agent.observability import Tracer
from ci_agent.sandbox import SandboxRunner
from ci_agent.state import AgentState, ToolCallRecord
from ci_agent.tools.readonly import (
    get_git_diff,
    get_workflow_logs,
    infer_suspect_files,
    list_repo_files,
    read_repo_file,
)
from ci_agent.tools.write import open_pull_request


def _record(step: str, tool: str, args_summary: str, status: Literal["ok", "error"] = "ok") -> ToolCallRecord:
    return {
        "step": step,
        "tool": tool,
        "args_summary": args_summary,
        "status": status,
        "timestamp": datetime.now(UTC).isoformat(),
    }


def make_nodes(
    *,
    settings: Settings,
    tracer: Tracer,
    ledger: LedgerStore,
    sandbox: SandboxRunner,
    llm: AgentLLM,
) -> dict[str, Any]:
    """Create graph node callables bound to concrete infrastructure dependencies."""

    def fetch_context(state: AgentState) -> dict[str, Any]:
        thread_id = state["thread_id"]
        trace_id = state.get("trace_id") or tracer.new_trace_id()
        repo = state["repo"]
        run_id = state["run_id"]
        repo_path = state.get("repo_path", "")

        ci_logs = get_workflow_logs(repo, run_id, repo_path=repo_path, github_token=settings.github_token)
        git_diff = get_git_diff(repo_path=repo_path)
        files = list_repo_files(repo_path) if repo_path else []
        suspects = infer_suspect_files(ci_logs, files)

        contents: dict[str, str] = {}
        tool_calls: list[ToolCallRecord] = [
            _record("fetch_context", "get_workflow_logs", f"{repo}:{run_id}"),
            _record("fetch_context", "get_git_diff", repo_path or repo),
            _record("fetch_context", "list_repo_files", f"{len(files)} files"),
        ]
        for rel in suspects:
            if repo_path:
                try:
                    contents[rel] = read_repo_file(repo_path, rel)
                    tool_calls.append(_record("fetch_context", "read_repo_file", rel))
                except Exception as exc:
                    tool_calls.append(_record("fetch_context", "read_repo_file", f"{rel}: {exc}", "error"))

        tracer.record_event(
            trace_id=trace_id,
            thread_id=thread_id,
            name="fetch_context",
            payload={"suspect_files": suspects, "log_chars": len(ci_logs)},
        )
        ledger.update_job_status(thread_id, "running")

        return {
            "trace_id": trace_id,
            "ci_logs": ci_logs,
            "git_diff": git_diff,
            "suspect_files": suspects,
            "file_contents": contents,
            "status": "running",
            "retry_count": state.get("retry_count", 0),
            "max_retries": state.get("max_retries", settings.max_retries),
            "tokens_used": state.get("tokens_used", 0),
            "token_budget": state.get("token_budget", settings.token_budget),
            "cost_usd": state.get("cost_usd", 0.0),
            "cost_budget_usd": state.get("cost_budget_usd", settings.cost_budget_usd),
            "enforce_budgets": state.get("enforce_budgets", True),
            "tool_calls": tool_calls,
            "completed_steps": ["fetch_context"],
        }

    def triage_failure(state: AgentState) -> dict[str, Any]:
        prompt_text, prompt_version = tracer.get_prompt("triage_failure")
        repo_path = state.get("repo_path", "")
        files = list_repo_files(repo_path) if repo_path else list(state.get("file_contents", {}).keys())

        result = llm.triage(
            system_prompt=prompt_text,
            ci_logs=state.get("ci_logs", ""),
            git_diff=state.get("git_diff", ""),
            available_files=files,
            file_contents=state.get("file_contents", {}),
            repo_path=repo_path,
        )

        suspects = result.data.get("suspect_files") or state.get("suspect_files", [])
        contents = dict(state.get("file_contents", {}))
        tool_calls = [_record("triage_failure", "llm.triage", f"model={result.model}")]
        for rel in suspects:
            if repo_path and rel not in contents:
                try:
                    contents[rel] = read_repo_file(repo_path, rel)
                    tool_calls.append(_record("triage_failure", "read_repo_file", rel))
                except Exception:
                    pass

        tracer.record_event(
            trace_id=state["trace_id"],
            thread_id=state["thread_id"],
            name="triage_failure",
            prompt_version=prompt_version,
            payload={
                "error_category": result.data.get("error_category", "unknown"),
                "suspect_files": suspects,
                "tokens_used": result.tokens_used,
                "cost_usd": result.cost_usd,
            },
        )

        return {
            "root_cause": result.data.get("root_cause", ""),
            "error_category": result.data.get("error_category", "unknown"),
            "suspect_files": suspects,
            "file_contents": contents,
            "tokens_used": state.get("tokens_used", 0) + result.tokens_used,
            "cost_usd": round(state.get("cost_usd", 0.0) + result.cost_usd, 6),
            "tool_calls": tool_calls,
            "completed_steps": ["triage_failure"],
        }

    def reproduce_in_sandbox(state: AgentState) -> dict[str, Any]:
        cmd = state.get("failing_test_cmd") or "pytest -q"
        res = sandbox.run_tests(state["repo_path"], command=cmd, patch_diff=None)
        # Reproducing a CI failure means the tests *fail* as expected.
        reproduced = not res.passed
        tracer.record_event(
            trace_id=state["trace_id"],
            thread_id=state["thread_id"],
            name="reproduce_in_sandbox",
            payload={
                "backend": res.backend,
                "exit_code": res.exit_code,
                "reproduced": reproduced,
                "duration_seconds": res.duration_seconds,
            },
        )
        return {
            "reproduced": reproduced,
            "repro_output": res.combined_output[-2000:],
            "tool_calls": [_record("reproduce_in_sandbox", f"sandbox:{res.backend}", cmd)],
            "completed_steps": ["reproduce_in_sandbox"],
        }

    def propose_patch(state: AgentState) -> dict[str, Any]:
        prompt_text, prompt_version = tracer.get_prompt("propose_patch")
        retry_count = state.get("retry_count", 0)
        result = llm.propose_patch(
            system_prompt=prompt_text,
            root_cause=state.get("root_cause", ""),
            ci_logs=state.get("ci_logs", ""),
            file_contents=state.get("file_contents", {}),
            last_feedback=state.get("last_feedback", ""),
            retry_count=retry_count,
            repo_path=state.get("repo_path", ""),
        )
        patch_diff = str(result.data.get("patch_diff", "")).strip()
        explanation = str(result.data.get("explanation", "")).strip()

        tracer.record_event(
            trace_id=state["trace_id"],
            thread_id=state["thread_id"],
            name="propose_patch",
            prompt_version=prompt_version,
            payload={
                "retry_count": retry_count,
                "patch_chars": len(patch_diff),
                "tokens_used": result.tokens_used,
                "cost_usd": result.cost_usd,
            },
        )
        return {
            "proposed_patch": patch_diff,
            "patch_explanation": explanation,
            "tokens_used": state.get("tokens_used", 0) + result.tokens_used,
            "cost_usd": round(state.get("cost_usd", 0.0) + result.cost_usd, 6),
            "tool_calls": [_record("propose_patch", "llm.propose_patch", f"retry={retry_count}")],
            "completed_steps": ["propose_patch"],
        }

    def verify_patch(state: AgentState) -> dict[str, Any]:
        cmd = state.get("failing_test_cmd") or "pytest -q"
        patch_diff = state.get("proposed_patch", "")
        res = sandbox.run_tests(state["repo_path"], command=cmd, patch_diff=patch_diff)
        passed = res.passed
        retry_count = state.get("retry_count", 0)
        feedback = ""
        if not passed:
            retry_count += 1
            feedback = (
                f"Attempt {retry_count} failed inside {res.backend} sandbox (exit {res.exit_code}).\n"
                f"Output:\n{res.combined_output[-1500:]}\n"
                "Adjust the diff minimally to fix this exact failure."
            )

        tracer.record_event(
            trace_id=state["trace_id"],
            thread_id=state["thread_id"],
            name="verify_patch",
            payload={
                "backend": res.backend,
                "passed": passed,
                "exit_code": res.exit_code,
                "duration_seconds": res.duration_seconds,
            },
        )
        tracer.record_score(
            trace_id=state["trace_id"],
            name="verified_patch",
            value=1.0 if passed else 0.0,
            comment=f"retry={state.get('retry_count', 0)}",
        )
        return {
            "verification_passed": passed,
            "verification_output": res.combined_output[-2000:],
            "retry_count": retry_count,
            "last_feedback": feedback,
            "tool_calls": [
                _record(
                    "verify_patch",
                    f"sandbox:{res.backend}",
                    f"passed={passed}",
                    "ok" if passed else "error",
                )
            ],
            "completed_steps": ["verify_patch"],
        }

    def human_approval(state: AgentState) -> dict[str, Any]:
        """Durable HITL gate: pauses execution in Postgres/SQLite until a human clicks Approve/Reject."""
        ledger.update_job_status(state["thread_id"], "awaiting_approval")
        decision_payload = interrupt(
            {
                "thread_id": state["thread_id"],
                "repo": state["repo"],
                "run_id": state["run_id"],
                "root_cause": state.get("root_cause", ""),
                "proposed_patch": state.get("proposed_patch", ""),
                "patch_explanation": state.get("patch_explanation", ""),
                "verification_output": state.get("verification_output", ""),
                "tokens_used": state.get("tokens_used", 0),
                "cost_usd": state.get("cost_usd", 0.0),
                "message": "Review verified patch and approve/reject before opening PR.",
            }
        )
        decision = str(decision_payload.get("decision", "reject")).lower()
        if decision not in ("approve", "reject"):
            decision = "reject"
        comment = str(decision_payload.get("comment", ""))

        tracer.record_score(
            trace_id=state["trace_id"],
            name="human_decision",
            value=1.0 if decision == "approve" else 0.0,
            comment=comment,
        )
        return {
            "human_decision": decision,  # type: ignore[typeddict-item]
            "human_comment": comment,
            "completed_steps": ["human_approval"],
        }

    def open_pr_node(state: AgentState) -> dict[str, Any]:
        """Write-only action executed strictly AFTER human approval."""
        pr_res = open_pull_request(
            thread_id=state["thread_id"],
            repo=state["repo"],
            run_id=state["run_id"],
            root_cause=state.get("root_cause", ""),
            patch_diff=state.get("proposed_patch", ""),
            patch_explanation=state.get("patch_explanation", ""),
            ledger=ledger,
            settings=settings,
        )
        ledger.update_job_status(state["thread_id"], "pr_opened")
        tracer.record_event(
            trace_id=state["trace_id"],
            thread_id=state["thread_id"],
            name="open_pr",
            payload={
                "pr_url": pr_res["pr_url"],
                "deduplicated": pr_res["deduplicated"],
                "dry_run": pr_res["dry_run"],
            },
        )
        tracer.flush()
        return {
            "pr_url": pr_res["pr_url"],
            "branch_name": pr_res["branch_name"],
            "action_idempotency_key": pr_res["idempotency_key"],
            "status": "pr_opened",
            "summary": f"Opened PR {pr_res['pr_url']} (dry_run={pr_res['dry_run']}).",
            "tool_calls": [_record("open_pr", "open_pull_request", pr_res["pr_url"])],
            "completed_steps": ["open_pr"],
        }

    def report_failure(state: AgentState) -> dict[str, Any]:
        if state.get("human_decision") == "reject":
            status: Any = "rejected"
            summary = f"Human rejected patch. Comment: {state.get('human_comment', '')}"
        elif state.get("enforce_budgets", True) and (
            state.get("tokens_used", 0) >= state.get("token_budget", settings.token_budget)
            or state.get("cost_usd", 0.0) >= state.get("cost_budget_usd", settings.cost_budget_usd)
        ):
            status = "failed_budget"
            summary = (
                f"Stopped by budget guardrail (tokens={state.get('tokens_used', 0)}, "
                f"cost=${state.get('cost_usd', 0.0):.4f})."
            )
        elif not state.get("reproduced", True):
            status = "failed_unreproducible"
            summary = "Tests passed in sandbox; failure could not be reproduced."
        else:
            status = "failed_verification"
            summary = (
                f"Exhausted {state.get('retry_count', 0)} patch attempt(s) without passing sandbox tests."
            )

        ledger.update_job_status(state["thread_id"], status)
        tracer.record_score(
            trace_id=state["trace_id"],
            name="cost_usd",
            value=float(state.get("cost_usd", 0.0)),
        )
        tracer.record_event(
            trace_id=state["trace_id"],
            thread_id=state["thread_id"],
            name="report_failure",
            payload={"status": status, "summary": summary},
        )
        tracer.flush()
        return {
            "status": status,
            "summary": summary,
            "completed_steps": ["report_failure"],
        }

    return {
        "fetch_context": fetch_context,
        "triage_failure": triage_failure,
        "reproduce_in_sandbox": reproduce_in_sandbox,
        "propose_patch": propose_patch,
        "verify_patch": verify_patch,
        "human_approval": human_approval,
        "open_pr": open_pr_node,
        "report_failure": report_failure,
    }


def route_after_reproduce(state: AgentState) -> Literal["propose_patch", "report_failure"]:
    return "propose_patch" if state.get("reproduced") else "report_failure"


def route_after_verify(state: AgentState) -> Literal["human_approval", "propose_patch", "report_failure"]:
    if state.get("verification_passed"):
        return "human_approval"

    enforce = state.get("enforce_budgets", True)
    retry_count = state.get("retry_count", 0)
    max_retries = state.get("max_retries", 3)
    tokens_used = state.get("tokens_used", 0)
    token_budget = state.get("token_budget", 25_000)
    cost_usd = state.get("cost_usd", 0.0)
    cost_budget_usd = state.get("cost_budget_usd", 0.25)

    if enforce and (tokens_used >= token_budget or cost_usd >= cost_budget_usd):
        return "report_failure"
    if retry_count < max_retries:
        return "propose_patch"
    return "report_failure"


def route_after_approval(state: AgentState) -> Literal["open_pr", "report_failure"]:
    return "open_pr" if state.get("human_decision") == "approve" else "report_failure"
