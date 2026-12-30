"""Ephemeral sandbox runner: Docker isolation (preferred) + local temp-dir fallback."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from ci_agent.config import Settings, get_settings
from ci_agent.sandbox.base import PatchApplyError, SandboxResult, apply_unified_diff


def docker_is_available() -> bool:
    """Return True if the Docker CLI can talk to a running daemon."""
    if shutil.which("docker") is None:
        return False
    try:
        proc = subprocess.run(
            ["docker", "info"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return proc.returncode == 0
    except Exception:
        return False


class SandboxRunner:
    """Runs tests against a fresh copy of `repo_path` with optional patch applied."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def _resolve_backend(self) -> str:
        choice = self.settings.sandbox_backend
        if choice == "docker":
            return "docker"
        if choice == "local":
            return "local"
        return "docker" if docker_is_available() else "local"

    def run_tests(
        self,
        repo_path: str | Path,
        command: str = "pytest -q",
        patch_diff: str | None = None,
    ) -> SandboxResult:
        src = Path(repo_path).resolve()
        if not src.exists():
            return SandboxResult(
                passed=False,
                exit_code=2,
                stdout="",
                stderr=f"Repository path does not exist: {src}",
                backend="none",
            )

        backend = self._resolve_backend()
        start = time.monotonic()

        with tempfile.TemporaryDirectory(prefix="ci_agent_sb_") as tmp:
            workspace = Path(tmp) / "repo"
            shutil.copytree(
                src,
                workspace,
                ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache", ".venv"),
            )

            if patch_diff is not None:
                try:
                    apply_unified_diff(workspace, patch_diff)
                except PatchApplyError as exc:
                    return SandboxResult(
                        passed=False,
                        exit_code=125,
                        stdout="",
                        stderr=f"PATCH_APPLY_ERROR: {exc}",
                        backend=backend,
                        duration_seconds=round(time.monotonic() - start, 3),
                    )

            if backend == "docker":
                result = self._exec_docker(workspace, command)
            else:
                result = self._exec_local(workspace, command)

            return SandboxResult(
                passed=result.passed,
                exit_code=result.exit_code,
                stdout=result.stdout,
                stderr=result.stderr,
                backend=backend,
                timed_out=result.timed_out,
                duration_seconds=round(time.monotonic() - start, 3),
            )

    def _exec_docker(self, workspace: Path, command: str) -> SandboxResult:
        cmd = [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "--memory=512m",
            "--cpus=1",
            "-v",
            f"{workspace}:/workspace",
            "-w",
            "/workspace",
            self.settings.sandbox_docker_image,
            "sh",
            "-c",
            command,
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=self.settings.sandbox_timeout_seconds,
            )
            return SandboxResult(
                passed=proc.returncode == 0,
                exit_code=proc.returncode,
                stdout=proc.stdout,
                stderr=proc.stderr,
                backend="docker",
            )
        except subprocess.TimeoutExpired as exc:
            return SandboxResult(
                passed=False,
                exit_code=124,
                stdout=(exc.stdout or "") if isinstance(exc.stdout, str) else "",
                stderr=f"Sandbox timed out after {self.settings.sandbox_timeout_seconds}s",
                backend="docker",
                timed_out=True,
            )

    def _exec_local(self, workspace: Path, command: str) -> SandboxResult:
        # Rewrite bare `pytest` to current Python interpreter so it works cleanly in venvs on Windows.
        cmd_parts = command.strip().split()
        if cmd_parts and cmd_parts[0] == "pytest":
            cmd_parts = [sys.executable, "-m", "pytest", *cmd_parts[1:]]
        elif cmd_parts and cmd_parts[0] in ("python", "python3"):
            cmd_parts = [sys.executable, *cmd_parts[1:]]

        try:
            proc = subprocess.run(
                cmd_parts,
                cwd=str(workspace),
                capture_output=True,
                text=True,
                timeout=self.settings.sandbox_timeout_seconds,
            )
            return SandboxResult(
                passed=proc.returncode == 0,
                exit_code=proc.returncode,
                stdout=proc.stdout,
                stderr=proc.stderr,
                backend="local",
            )
        except subprocess.TimeoutExpired as exc:
            return SandboxResult(
                passed=False,
                exit_code=124,
                stdout=(exc.stdout or "") if isinstance(exc.stdout, str) else "",
                stderr=f"Sandbox timed out after {self.settings.sandbox_timeout_seconds}s",
                backend="local",
                timed_out=True,
            )


def get_sandbox_runner(settings: Settings | None = None) -> SandboxRunner:
    return SandboxRunner(settings=settings)
