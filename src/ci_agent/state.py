"""Typed LangGraph state schema for the CI remediation agent."""

from __future__ import annotations

import operator
from typing import Annotated, Any, Literal

from typing_extensions import TypedDict


class ToolCallRecord(TypedDict):
    """Audit record of a tool invocation for trajectory evals and idempotency proof."""

    step: str
    tool: str
    args_summary: str
    status: Literal["ok", "error"]
    timestamp: str


class AgentState(TypedDict, total=False):
    # Identity & routing
    thread_id: str
    repo: str
    run_id: str
    attempt: int
    fixture_id: str | None  # Set when running local historical failure fixtures
    repo_path: str  # Local path to repo/fixture workspace for sandbox execution
    trace_id: str

    # Context gathered by read-only tools
    ci_logs: str
    git_diff: str
    suspect_files: list[str]
    file_contents: dict[str, str]
    failing_test_cmd: str

    # Triage & reproduction
    root_cause: str
    error_category: str
    reproduced: bool
    repro_output: str

    # Patching & verification
    proposed_patch: str  # Unified diff
    patch_explanation: str
    verification_passed: bool
    verification_output: str
    last_feedback: str  # Structured feedback fed back on retry

    # Budgets & structured retries
    retry_count: int
    max_retries: int
    tokens_used: int
    token_budget: int
    cost_usd: float
    cost_budget_usd: float
    enforce_budgets: bool

    # Human-in-the-loop (HITL)
    human_decision: Literal["pending", "approve", "reject"]
    human_comment: str

    # Write action output (only populated after HITL approval)
    pr_url: str
    branch_name: str
    action_idempotency_key: str

    # Terminal status
    status: Literal[
        "running",
        "awaiting_approval",
        "pr_opened",
        "rejected",
        "failed_budget",
        "failed_unreproducible",
        "failed_verification",
        "error",
    ]
    summary: str

    # Append-only audit logs
    tool_calls: Annotated[list[ToolCallRecord], operator.add]
    completed_steps: Annotated[list[str], operator.add]
    errors: Annotated[list[str], operator.add]
    metadata: dict[str, Any]
