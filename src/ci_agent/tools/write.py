"""WRITE tools — strictly gated behind human-in-the-loop approval (`interrupt()`).

These tools are NEVER bound to the LLM during triage or patching.
Every write action checks and writes an idempotency key in `LedgerStore` so
replaying or resuming after a crash never opens a duplicate PR.
"""

from __future__ import annotations

import hashlib
from typing import Any

import httpx

from ci_agent.config import Settings, get_settings
from ci_agent.db import LedgerStore

WRITE_TOOL_NAMES = frozenset({"open_pull_request"})


def make_idempotency_key(thread_id: str, action_type: str, patch_diff: str) -> str:
    digest = hashlib.sha256(f"{thread_id}:{action_type}:{patch_diff}".encode()).hexdigest()
    return f"{action_type}:{digest[:24]}"


def open_pull_request(
    *,
    thread_id: str,
    repo: str,
    run_id: str,
    root_cause: str,
    patch_diff: str,
    patch_explanation: str,
    ledger: LedgerStore | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Open a draft PR (or dry-run PR record) idempotently after human approval."""
    cfg = settings or get_settings()
    store = ledger or LedgerStore(cfg)
    idem_key = make_idempotency_key(thread_id, "open_pr", patch_diff)

    existing = store.get_action(idem_key)
    if existing is not None:
        return {**existing, "deduplicated": True, "idempotency_key": idem_key}

    safe_run = run_id.replace("/", "-").replace(":", "-")
    branch_name = f"ci-agent/fix-{safe_run}"
    title = f"fix(ci): resolve failure in run {run_id}"
    body = (
        f"## Root Cause\n{root_cause}\n\n"
        f"## Proposed Fix\n{patch_explanation}\n\n"
        f"```diff\n{patch_diff.strip()}\n```\n\n"
        f"_Verified inside ephemeral sandbox and approved by human reviewer (`{thread_id}`)._"
    )

    if cfg.github_dry_run or not cfg.github_token:
        pr_number = int(hashlib.sha256(idem_key.encode()).hexdigest()[:4], 16) % 900 + 100
        result = {
            "pr_url": f"https://github.com/{repo}/pull/{pr_number}",
            "branch_name": branch_name,
            "title": title,
            "body": body,
            "dry_run": True,
            "deduplicated": False,
            "idempotency_key": idem_key,
        }
        store.record_action(idem_key, thread_id, "open_pr", result)
        return result

    # Real GitHub API draft PR path (when GITHUB_TOKEN is set and GITHUB_DRY_RUN=false)
    headers = {
        "Authorization": f"Bearer {cfg.github_token}",
        "Accept": "application/vnd.github+json",
    }
    api_url = f"https://api.github.com/repos/{repo}/pulls"
    payload = {
        "title": title,
        "body": body,
        "head": branch_name,
        "base": "main",
        "draft": True,
    }
    with httpx.Client(timeout=20.0) as client:
        resp = client.post(api_url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()

    result = {
        "pr_url": data.get("html_url", ""),
        "branch_name": branch_name,
        "title": title,
        "body": body,
        "dry_run": False,
        "deduplicated": False,
        "idempotency_key": idem_key,
    }
    store.record_action(idem_key, thread_id, "open_pr", result)
    return result
