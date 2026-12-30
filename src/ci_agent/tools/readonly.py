"""READ-ONLY tools used during context gathering, triage, and patch drafting.

These tools never mutate repositories, branches, or pull requests.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx

READONLY_TOOL_NAMES = frozenset(
    {
        "get_workflow_logs",
        "get_git_diff",
        "read_repo_file",
        "list_repo_files",
    }
)


def _safe_join(repo_path: str | Path, rel_path: str) -> Path:
    root = Path(repo_path).resolve()
    target = (root / rel_path).resolve()
    if root not in target.parents and target != root:
        raise ValueError(f"Refusing to read outside repo root: {rel_path}")
    return target


def list_repo_files(repo_path: str | Path) -> list[str]:
    """List source and test files inside a local repository/fixture directory."""
    root = Path(repo_path).resolve()
    if not root.exists():
        return []
    files: list[str] = []
    for path in sorted(root.rglob("*")):
        if any(part in {".git", "__pycache__", ".pytest_cache", ".venv"} for part in path.parts):
            continue
        if path.is_file():
            files.append(path.relative_to(root).as_posix())
    return files


def read_repo_file(repo_path: str | Path, rel_path: str) -> str:
    """Read a single UTF-8 file safely within `repo_path`."""
    target = _safe_join(repo_path, rel_path)
    if not target.exists():
        raise FileNotFoundError(f"File not found: {rel_path}")
    return target.read_text(encoding="utf-8")


def get_workflow_logs(
    repo: str,
    run_id: str,
    repo_path: str | Path | None = None,
    github_token: str = "",
) -> str:
    """Fetch CI failure logs from a local fixture or the GitHub Actions API."""
    if repo_path:
        fixture_log = Path(repo_path) / "ci_failure.log"
        if fixture_log.exists():
            return fixture_log.read_text(encoding="utf-8")

    if github_token:
        url = f"https://api.github.com/repos/{repo}/actions/runs/{run_id}/logs"
        headers = {
            "Authorization": f"Bearer {github_token}",
            "Accept": "application/vnd.github+json",
        }
        try:
            with httpx.Client(timeout=15.0, follow_redirects=True) as client:
                resp = client.get(url, headers=headers)
                if resp.status_code == 200:
                    return f"[Downloaded GitHub Actions log archive: {len(resp.content)} bytes]"
                return f"[GitHub API returned {resp.status_code} for run {run_id}]"
        except Exception as exc:
            return f"[Failed to fetch GitHub logs: {exc}]"

    return f"No CI log file found for {repo} run {run_id}."


def get_git_diff(repo_path: str | Path | None = None) -> str:
    """Read the diff associated with the failing CI run."""
    if repo_path:
        diff_file = Path(repo_path) / "failing.diff"
        if diff_file.exists():
            return diff_file.read_text(encoding="utf-8")
    return ""


def load_fixture_meta(repo_path: str | Path) -> dict[str, Any]:
    """Load optional `meta.json` describing a historical failure fixture."""
    meta_path = Path(repo_path) / "meta.json"
    if not meta_path.exists():
        return {}
    return json.loads(meta_path.read_text(encoding="utf-8"))


def infer_suspect_files(ci_logs: str, available_files: list[str]) -> list[str]:
    """Extract likely failing source/test files mentioned in pytest tracebacks."""
    found: list[str] = []
    # Match patterns like `src/calc.py:12` or `test_calc.py:8`
    for match in re.findall(r"([A-Za-z0-9_./\\-]+\.py)(?::\d+)?", ci_logs):
        normalized = match.replace("\\", "/").lstrip("./")
        for f in available_files:
            if f == normalized or f.endswith("/" + normalized) or Path(f).name == Path(normalized).name:
                if f not in found:
                    found.append(f)
    # Prioritize non-test source files first while keeping test files for context
    src_first = [f for f in found if not Path(f).name.startswith("test_")]
    tests = [f for f in found if Path(f).name.startswith("test_")]
    ordered = src_first + tests
    if not ordered:
        return [f for f in available_files if f.endswith(".py")][:5]
    return ordered[:6]
