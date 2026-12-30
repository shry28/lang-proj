"""LangGraph assembly for the Durable HITL CI Remediation Agent."""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph

from ci_agent.config import Settings, get_settings
from ci_agent.db import LedgerStore
from ci_agent.llm import AgentLLM
from ci_agent.nodes import (
    make_nodes,
    route_after_approval,
    route_after_reproduce,
    route_after_verify,
)
from ci_agent.observability import Tracer
from ci_agent.sandbox import SandboxRunner
from ci_agent.state import AgentState


def build_graph(
    *,
    checkpointer: BaseCheckpointSaver[Any],
    settings: Settings | None = None,
    tracer: Tracer | None = None,
    ledger: LedgerStore | None = None,
    sandbox: SandboxRunner | None = None,
    llm: AgentLLM | None = None,
):
    """Compile the CI remediation StateGraph with durable checkpointing."""
    cfg = settings or get_settings()
    nodes = make_nodes(
        settings=cfg,
        tracer=tracer or Tracer(cfg),
        ledger=ledger or LedgerStore(cfg),
        sandbox=sandbox or SandboxRunner(cfg),
        llm=llm or AgentLLM(cfg),
    )

    builder = StateGraph(AgentState)
    for name, fn in nodes.items():
        builder.add_node(name, fn)

    builder.add_edge(START, "fetch_context")
    builder.add_edge("fetch_context", "triage_failure")
    builder.add_edge("triage_failure", "reproduce_in_sandbox")
    builder.add_conditional_edges(
        "reproduce_in_sandbox",
        route_after_reproduce,
        {"propose_patch": "propose_patch", "report_failure": "report_failure"},
    )
    builder.add_edge("propose_patch", "verify_patch")
    builder.add_conditional_edges(
        "verify_patch",
        route_after_verify,
        {
            "human_approval": "human_approval",
            "propose_patch": "propose_patch",
            "report_failure": "report_failure",
        },
    )
    builder.add_conditional_edges(
        "human_approval",
        route_after_approval,
        {"open_pr": "open_pr", "report_failure": "report_failure"},
    )
    builder.add_edge("open_pr", END)
    builder.add_edge("report_failure", END)

    return builder.compile(checkpointer=checkpointer)
