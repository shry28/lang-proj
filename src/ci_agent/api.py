"""FastAPI webhook receiver, HITL approval endpoints, and built-in Web Approval UI."""

from __future__ import annotations

import hashlib
import hmac
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from ci_agent.config import get_settings
from ci_agent.db import LedgerStore
from ci_agent.worker import get_thread_state, resume_with_human_decision, start_job

app = FastAPI(title="Durable HITL CI Remediation Agent", version="0.1.0")


class TriggerFixtureRequest(BaseModel):
    fixture_dir: str
    repo: str = "demo/sample-repo"
    run_id: str = "run-local-1"
    failing_test_cmd: str = "pytest -q"


class DecisionRequest(BaseModel):
    comment: str = ""


def _verify_github_signature(secret: str, body: bytes, signature: str | None) -> bool:
    if not secret or not signature:
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


@app.get("/health")
def health() -> dict[str, Any]:
    cfg = get_settings()
    return {
        "status": "ok",
        "llm_provider": cfg.llm_provider,
        "database": "postgres" if cfg.is_postgres else "sqlite",
        "sandbox_backend": cfg.sandbox_backend,
        "langfuse_enabled": cfg.has_langfuse,
    }


@app.get("/threads")
def list_threads() -> dict[str, Any]:
    ledger = LedgerStore(get_settings())
    return {"threads": ledger.list_jobs()}


@app.get("/threads/{thread_id}")
def read_thread(thread_id: str) -> dict[str, Any]:
    state = get_thread_state(thread_id, get_settings())
    if not state["values"]:
        raise HTTPException(status_code=404, detail=f"Thread not found: {thread_id}")
    return state


@app.post("/demo/trigger")
def trigger_fixture(req: TriggerFixtureRequest) -> dict[str, Any]:
    fixture_path = Path(req.fixture_dir).resolve()
    if not fixture_path.exists():
        raise HTTPException(status_code=400, detail=f"Fixture dir not found: {req.fixture_dir}")
    thread_id = f"{req.repo}:{req.run_id}:1"
    result = start_job(
        thread_id=thread_id,
        repo=req.repo,
        run_id=req.run_id,
        repo_path=str(fixture_path),
        failing_test_cmd=req.failing_test_cmd,
        fixture_id=fixture_path.name,
        settings=get_settings(),
    )
    return {"thread_id": thread_id, "status": result.get("status", "awaiting_approval"), "state": result}


@app.post("/webhooks/github")
async def github_webhook(
    request: Request,
    x_hub_signature_256: str | None = Header(default=None),
    x_github_event: str | None = Header(default=None),
) -> dict[str, Any]:
    cfg = get_settings()
    raw_body = await request.body()
    if not _verify_github_signature(cfg.github_webhook_secret, raw_body, x_hub_signature_256):
        raise HTTPException(status_code=401, detail="Invalid GitHub webhook signature")

    payload = await request.json()
    if x_github_event != "workflow_run":
        return {"ignored": True, "reason": f"event={x_github_event}"}

    wf = payload.get("workflow_run") or {}
    if wf.get("conclusion") != "failure":
        return {"ignored": True, "reason": f"conclusion={wf.get('conclusion')}"}

    repo = (payload.get("repository") or {}).get("full_name", "unknown/repo")
    run_id = str(wf.get("id", "0"))
    attempt = int(wf.get("run_attempt", 1))
    thread_id = f"{repo}:{run_id}:{attempt}"

    ledger = LedgerStore(cfg)
    ledger.upsert_job(
        thread_id=thread_id,
        repo=repo,
        run_id=run_id,
        attempt=attempt,
        status="queued",
        payload={"html_url": wf.get("html_url", ""), "head_sha": wf.get("head_sha", "")},
    )
    return {"accepted": True, "thread_id": thread_id, "status": "queued"}


@app.post("/threads/{thread_id}/approve")
def approve_thread(thread_id: str, req: DecisionRequest) -> dict[str, Any]:
    result = resume_with_human_decision(
        thread_id=thread_id,
        decision="approve",
        comment=req.comment,
        settings=get_settings(),
    )
    return {"thread_id": thread_id, "status": result.get("status"), "pr_url": result.get("pr_url", "")}


@app.post("/threads/{thread_id}/reject")
def reject_thread(thread_id: str, req: DecisionRequest) -> dict[str, Any]:
    result = resume_with_human_decision(
        thread_id=thread_id,
        decision="reject",
        comment=req.comment,
        settings=get_settings(),
    )
    return {"thread_id": thread_id, "status": result.get("status"), "summary": result.get("summary", "")}


@app.get("/", response_class=HTMLResponse)
def approval_ui() -> str:
    return """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>CI Remediation Agent — HITL Approval</title>
  <style>
    body { font-family: system-ui, sans-serif; max-width: 960px; margin: 2rem auto; padding: 0 1rem; background: #0f172a; color: #e2e8f0; }
    h1 { margin-bottom: 0.25rem; }
    .sub { color: #94a3b8; margin-bottom: 1.5rem; }
    .card { background: #1e293b; border: 1px solid #334155; border-radius: 10px; padding: 1.25rem; margin-bottom: 1rem; }
    pre { background: #020617; padding: 0.85rem; border-radius: 8px; overflow-x: auto; font-size: 0.85rem; color: #cbd5e1; }
    .badge { display: inline-block; padding: 0.2rem 0.6rem; border-radius: 999px; font-size: 0.75rem; font-weight: 600; background: #334155; }
    .awaiting_approval { background: #f59e0b; color: #0f172a; }
    .pr_opened { background: #10b981; color: #052e16; }
    .rejected, .failed_budget, .failed_verification { background: #ef4444; color: #fff; }
    button { cursor: pointer; border: none; border-radius: 6px; padding: 0.55rem 1rem; font-weight: 600; margin-right: 0.5rem; }
    .btn-approve { background: #10b981; color: #052e16; }
    .btn-reject { background: #ef4444; color: #fff; }
    .btn-refresh { background: #38bdf8; color: #082f49; }
    input[type="text"] { background: #0f172a; border: 1px solid #475569; color: #e2e8f0; padding: 0.5rem; border-radius: 6px; width: 320px; }
  </style>
</head>
<body>
  <h1>CI Remediation Agent</h1>
  <p class="sub">Human-in-the-Loop Approval Dashboard (LangGraph + Langfuse)</p>
  <button class="btn-refresh" onclick="loadThreads()">Refresh</button>
  <div id="list" style="margin-top:1rem;">Loading threads...</div>
  <script>
    async function loadThreads() {
      const res = await fetch('/threads');
      const data = await res.json();
      const el = document.getElementById('list');
      if (!data.threads.length) {
        el.innerHTML = '<div class="card">No jobs yet. Run <code>scripts/demo_kill_resume.py</code> or POST <code>/demo/trigger</code>.</div>';
        return;
      }
      const cards = [];
      for (const t of data.threads) {
        const stRes = await fetch('/threads/' + encodeURIComponent(t.thread_id));
        const st = stRes.ok ? await stRes.json() : { values: {} };
        const v = st.values || {};
        const actions = t.status === 'awaiting_approval'
          ? `<div style="margin-top:0.75rem;">
               <input type="text" id="c-${encodeURIComponent(t.thread_id)}" placeholder="Optional reviewer comment" />
               <button class="btn-approve" onclick="decide('${t.thread_id}', 'approve')">Approve &amp; Open PR</button>
               <button class="btn-reject" onclick="decide('${t.thread_id}', 'reject')">Reject</button>
             </div>`
          : '';
        cards.push(`
          <div class="card">
            <div style="display:flex;justify-content:space-between;align-items:center;">
              <strong>${t.thread_id}</strong>
              <span class="badge ${t.status}">${t.status}</span>
            </div>
            <p><strong>Root cause:</strong> ${v.root_cause || 'n/a'}</p>
            <p><strong>Tokens / Cost:</strong> ${v.tokens_used || 0} tokens / $${(v.cost_usd || 0).toFixed(4)} | <strong>PR:</strong> ${v.pr_url || 'pending'}</p>
            ${v.proposed_patch ? `<pre>${v.proposed_patch.replaceAll('<','&lt;')}</pre>` : ''}
            ${actions}
          </div>
        `);
      }
      el.innerHTML = cards.join('');
    }
    async function decide(threadId, decision) {
      const comment = document.getElementById('c-' + encodeURIComponent(threadId))?.value || '';
      await fetch(`/threads/${encodeURIComponent(threadId)}/${decision}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ comment })
      });
      await loadThreads();
    }
    loadThreads();
  </script>
</body>
</html>"""
