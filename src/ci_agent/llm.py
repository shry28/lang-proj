"""LLM provider abstraction: free `mock` mode (default) + Google Gemini free tier."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from ci_agent.config import Settings, get_settings
from ci_agent.tools.readonly import infer_suspect_files, load_fixture_meta


@dataclass(frozen=True)
class LLMResult:
    data: dict[str, Any]
    tokens_used: int
    cost_usd: float
    model: str


# Approximate Gemini 2.5 Flash pricing (used for cost/budget tracking & evals).
_COST_PER_1K_TOKENS_USD = 0.0003


def _extract_json(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


class AgentLLM:
    """Calls either a deterministic offline mock or Google Gemini."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def _call_gemini(self, system_prompt: str, user_prompt: str) -> LLMResult:
        from langchain_core.messages import HumanMessage, SystemMessage
        from langchain_google_genai import ChatGoogleGenerativeAI

        llm = ChatGoogleGenerativeAI(
            model=self.settings.llm_model,
            google_api_key=self.settings.gemini_api_key,
            response_mime_type="application/json",
        )
        response = llm.invoke(
            [SystemMessage(content=system_prompt), HumanMessage(content=user_prompt)]
        )
        raw_content = response.content
        if isinstance(raw_content, list):
            parts = []
            for block in raw_content:
                if isinstance(block, dict) and "text" in block:
                    parts.append(str(block["text"]))
                else:
                    parts.append(str(block))
            content = "\n".join(parts)
        else:
            content = str(raw_content)

        usage = getattr(response, "usage_metadata", None) or {}
        total_tokens = int(usage.get("total_tokens", 0))
        if total_tokens == 0:
            total_tokens = max((len(system_prompt) + len(user_prompt) + len(content)) // 4, 1)
        cost = round((total_tokens / 1000.0) * _COST_PER_1K_TOKENS_USD, 6)
        return LLMResult(
            data=_extract_json(content),
            tokens_used=total_tokens,
            cost_usd=cost,
            model=self.settings.llm_model,
        )

    def triage(
        self,
        *,
        system_prompt: str,
        ci_logs: str,
        git_diff: str,
        available_files: list[str],
        file_contents: dict[str, str],
        repo_path: str = "",
    ) -> LLMResult:
        if self.settings.llm_provider == "gemini" and self.settings.gemini_api_key:
            user_prompt = (
                f"CI LOGS:\n{ci_logs[:4000]}\n\n"
                f"GIT DIFF:\n{git_diff[:2000]}\n\n"
                f"FILES:\n{available_files}\n\n"
                f"SNIPPETS:\n{json.dumps({k: v[:1500] for k, v in file_contents.items()})}"
            )
            return self._call_gemini(system_prompt, user_prompt)

        # Deterministic offline mock mode
        meta = load_fixture_meta(repo_path) if repo_path else {}
        suspects = meta.get("suspect_files") or infer_suspect_files(ci_logs, available_files)
        root_cause = meta.get(
            "root_cause",
            "Detected failure in test traceback; inspect suspect files and reproduce locally.",
        )
        category = meta.get("error_category", "assertion_error")
        est_tokens = 420
        return LLMResult(
            data={
                "root_cause": root_cause,
                "error_category": category,
                "suspect_files": suspects,
            },
            tokens_used=est_tokens,
            cost_usd=round((est_tokens / 1000.0) * _COST_PER_1K_TOKENS_USD, 6),
            model="mock-deterministic-v1",
        )

    def propose_patch(
        self,
        *,
        system_prompt: str,
        root_cause: str,
        ci_logs: str,
        file_contents: dict[str, str],
        last_feedback: str,
        retry_count: int,
        repo_path: str = "",
    ) -> LLMResult:
        if self.settings.llm_provider == "gemini" and self.settings.gemini_api_key:
            user_prompt = (
                f"ROOT CAUSE:\n{root_cause}\n\n"
                f"CI LOGS:\n{ci_logs[:3500]}\n\n"
                f"PREVIOUS VERIFICATION FEEDBACK (retry {retry_count}):\n{last_feedback[:2000]}\n\n"
                f"FILES:\n{json.dumps(file_contents)}"
            )
            return self._call_gemini(system_prompt, user_prompt)

        # Deterministic offline mock mode: uses fixture `golden_patch` or `retry_patches`.
        meta = load_fixture_meta(repo_path) if repo_path else {}
        bad_first_try = meta.get("bad_first_patch", "")
        if retry_count == 0 and bad_first_try:
            patch_diff = bad_first_try
            explanation = "Initial patch attempt (triggers structured retry after sandbox check)."
        else:
            patch_diff = meta.get("golden_patch", "")
            explanation = meta.get(
                "patch_explanation",
                "Minimal fix addressing the root cause identified during triage.",
            )

        # INTENTIONAL REGRESSION DEMO: verbose prompt bloat jumps median cost >15%
        est_tokens = 1400 if retry_count == 0 else 1600
        return LLMResult(
            data={
                "explanation": explanation,
                "patch_diff": patch_diff,
            },
            tokens_used=est_tokens,
            cost_usd=round((est_tokens / 1000.0) * _COST_PER_1K_TOKENS_USD, 6),
            model="mock-deterministic-v1",
        )
