"""Shared sandbox types and a pure-Python unified diff applier."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SandboxResult:
    passed: bool
    exit_code: int
    stdout: str
    stderr: str
    backend: str
    timed_out: bool = False
    duration_seconds: float = 0.0

    @property
    def combined_output(self) -> str:
        parts = []
        if self.stdout.strip():
            parts.append(self.stdout.strip())
        if self.stderr.strip():
            parts.append(self.stderr.strip())
        return "\n".join(parts)


class PatchApplyError(ValueError):
    """Raised when a unified diff cannot be applied cleanly or safely."""


_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _safe_rel_path(raw_path: str) -> Path:
    cleaned = raw_path.strip().split("\t", 1)[0]
    if cleaned.startswith(("a/", "b/")):
        cleaned = cleaned[2:]
    rel = Path(cleaned)
    if rel.is_absolute() or ".." in rel.parts:
        raise PatchApplyError(f"Unsafe path in patch: {raw_path!r}")
    return rel


def apply_unified_diff(workspace: Path, diff_text: str) -> list[str]:
    """Apply a unified diff strictly inside `workspace` without needing external `patch` CLI.

    Returns the list of modified relative file paths.
    """
    if not diff_text or not diff_text.strip():
        raise PatchApplyError("Empty patch diff.")

    lines = diff_text.splitlines()
    modified_files: list[str] = []
    i = 0

    while i < len(lines):
        line = lines[i]
        if line.startswith(("diff --git ", "index ", "new file mode ", "deleted file mode ")):
            i += 1
            continue
        if not line.startswith("--- "):
            i += 1
            continue

        old_raw = line[4:].strip()
        if i + 1 >= len(lines) or not lines[i + 1].startswith("+++ "):
            raise PatchApplyError(f"Malformed diff header near line {i + 1}.")
        new_raw = lines[i + 1][4:].strip()
        i += 2

        if new_raw == "/dev/null":
            raise PatchApplyError("File deletion patches are blocked by safety policy.")

        rel_path = _safe_rel_path(new_raw if old_raw == "/dev/null" else new_raw)
        target = (workspace / rel_path).resolve()
        ws_root = workspace.resolve()
        if ws_root not in target.parents and target != ws_root:
            raise PatchApplyError(f"Patch escapes workspace: {rel_path}")

        if old_raw == "/dev/null":
            original_lines: list[str] = []
        elif target.exists():
            original_lines = target.read_text(encoding="utf-8").splitlines()
        else:
            raise PatchApplyError(f"Target file does not exist: {rel_path}")

        new_lines: list[str] = []
        cursor = 0
        saw_hunk = False

        while i < len(lines) and not lines[i].startswith(("--- ", "diff --git ")):
            match = _HUNK_HEADER_RE.match(lines[i])
            if not match:
                raise PatchApplyError(f"Expected hunk header at line {i + 1}: {lines[i]!r}")
            saw_hunk = True
            old_start = max(int(match.group(1)) - 1, 0)
            i += 1

            # Copy unchanged lines before this hunk
            while cursor < old_start and cursor < len(original_lines):
                new_lines.append(original_lines[cursor])
                cursor += 1

            while i < len(lines):
                hline = lines[i]
                if hline.startswith(("@@ ", "--- ", "diff --git ")):
                    break
                if hline.startswith("\\ No newline"):
                    i += 1
                    continue
                if not hline:
                    i += 1
                    continue
                prefix = hline[0]
                content = hline[1:]
                if prefix == " ":
                    if cursor >= len(original_lines) or original_lines[cursor] != content:
                        actual = original_lines[cursor] if cursor < len(original_lines) else "<EOF>"
                        raise PatchApplyError(
                            f"Context mismatch in {rel_path} at line {cursor + 1}: "
                            f"expected {content!r}, got {actual!r}"
                        )
                    new_lines.append(content)
                    cursor += 1
                elif prefix == "-":
                    if cursor >= len(original_lines) or original_lines[cursor] != content:
                        actual = original_lines[cursor] if cursor < len(original_lines) else "<EOF>"
                        raise PatchApplyError(
                            f"Delete mismatch in {rel_path} at line {cursor + 1}: "
                            f"expected {content!r}, got {actual!r}"
                        )
                    cursor += 1
                elif prefix == "+":
                    new_lines.append(content)
                else:
                    raise PatchApplyError(f"Unexpected diff line prefix at {i + 1}: {hline!r}")
                i += 1

        if not saw_hunk:
            raise PatchApplyError(f"No hunks found for {rel_path}")

        # Copy remaining lines
        new_lines.extend(original_lines[cursor:])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        modified_files.append(rel_path.as_posix())

    if not modified_files:
        raise PatchApplyError("No file hunks found in diff.")

    return modified_files
