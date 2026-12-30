"""Langfuse observability & prompt versioning with automatic local JSONL fallback.

If `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are set, events, prompt versions,
and human/eval scores go straight to Langfuse Cloud (free Hobby plan).
Otherwise, everything is written to `traces/langfuse_fallback.jsonl` so the entire
project works offline for free from day one.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from ci_agent.config import Settings, get_settings

DEFAULT_PROMPTS: dict[str, str] = {
    "triage_failure": (
        "You are a senior CI reliability engineer. Analyze the failing CI log, git diff, "
        "and suspect source files. Return JSON with keys: "
        '`{"root_cause": "...", "error_category": "...", "suspect_files": ["..."]}`.'
    ),
    "propose_patch": (
        "You are a minimal-diff patch engineer. Produce ONLY a valid unified diff "
        "fixing the root cause without breaking existing tests. "
        "Return JSON with keys: "
        '`{"explanation": "...", "patch_diff": "--- a/...\\n+++ b/...\\n@@ ..."}`.'
    ),
}


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


class Tracer:
    """Thin wrapper over Langfuse SDK + local JSONL trace log."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._client: Any = None
        if self.settings.has_langfuse:
            try:
                from langfuse import Langfuse

                self._client = Langfuse(
                    public_key=self.settings.langfuse_public_key,
                    secret_key=self.settings.langfuse_secret_key,
                    host=self.settings.langfuse_host,
                )
            except Exception:
                self._client = None

    def new_trace_id(self) -> str:
        return uuid.uuid4().hex

    def get_prompt(self, name: str) -> tuple[str, str]:
        """Fetch prompt text and version label from Langfuse (or local default)."""
        if self._client is not None:
            try:
                prompt = self._client.get_prompt(name, label=self.settings.langfuse_prompt_label)
                return str(prompt.compile()), f"{name}:v{prompt.version}"
            except Exception:
                pass
        return DEFAULT_PROMPTS.get(name, ""), f"{name}:local-v1"

    def record_event(
        self,
        *,
        trace_id: str,
        name: str,
        payload: dict[str, Any],
        thread_id: str = "",
        prompt_version: str = "",
    ) -> None:
        entry = {
            "timestamp": _utc_now(),
            "trace_id": trace_id,
            "thread_id": thread_id,
            "event": name,
            "prompt_version": prompt_version,
            "payload": payload,
        }
        self.settings.local_trace_path.parent.mkdir(parents=True, exist_ok=True)
        with self.settings.local_trace_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")

        if self._client is not None:
            try:
                trace = self._client.trace(id=trace_id, name="ci-remediation-agent", session_id=thread_id)
                trace.span(
                    name=name,
                    metadata={"prompt_version": prompt_version},
                    output=payload,
                )
            except Exception:
                pass

    def record_score(
        self,
        *,
        trace_id: str,
        name: str,
        value: float,
        comment: str = "",
    ) -> None:
        entry = {
            "timestamp": _utc_now(),
            "trace_id": trace_id,
            "event": "score",
            "name": name,
            "value": value,
            "comment": comment,
        }
        self.settings.local_trace_path.parent.mkdir(parents=True, exist_ok=True)
        with self.settings.local_trace_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")

        if self._client is not None:
            try:
                self._client.score(
                    trace_id=trace_id,
                    name=name,
                    value=value,
                    comment=comment or None,
                )
            except Exception:
                pass

    def flush(self) -> None:
        if self._client is not None:
            try:
                self._client.flush()
            except Exception:
                pass
