"""Deterministic completion verification, independent from AgentRunner."""
from __future__ import annotations
import subprocess
import shlex
from pathlib import Path
from typing import Any

from .execution import ExecRequest

class CommandVerifier:
    def __init__(self, command: str, workspace: str | Path = ".", timeout: int = 120):
        self.command, self.workspace, self.timeout = command, Path(workspace), timeout
    def __call__(self, _command: str | None = None) -> tuple[bool, str]:
        try:
            proc = subprocess.run(self.command, shell=True, cwd=self.workspace, capture_output=True, text=True, timeout=self.timeout)
        except subprocess.TimeoutExpired:
            return False, f"timed out after {self.timeout}s"
        except OSError as exc:
            return False, str(exc)
        if proc.returncode == 0:
            return True, ""
        output = proc.stdout + (("\n" if proc.stdout else "") + proc.stderr if proc.stderr else "")
        return False, output[:2000] or f"exit {proc.returncode}"


def run_verification(
    command: str,
    *,
    workspace: str | Path,
    executor: Any = None,
    verifier: Any = None,
) -> tuple[bool, str]:
    """Run the completion check through the same boundary as the agent.

    This is intentionally outside ``Agent``: verification is an execution
    policy, not a state-machine concern. A supplied verifier remains the
    extension point for tests and external evaluators.
    """
    if verifier is not None:
        return verifier(command)
    if executor is not None:
        if getattr(getattr(executor, "info", None), "name", "") == "none":
            return False, "process execution disabled; verification cannot run"
        if any(token in command for token in (";", "&&", "||", "|", ">", "<", "`", "$(")):
            return False, "verification command contains shell syntax; use argv-compatible command"
        try:
            result = executor.execute(
                ExecRequest(
                    tuple(shlex.split(command)), Path(workspace),
                    "deterministic finish verification", 120,
                    approved_by_host=True,
                )
            )
        except Exception as exc:  # pragma: no cover - defensive plugin boundary
            return False, f"executor failed: {exc}"
        if result.ok:
            return True, ""
        return False, str(result.stderr or result.stdout or result.error or f"exit {result.exit_code}")[:2000]
    try:
        proc = subprocess.run(command, shell=True, cwd=workspace, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return False, "timed out after 120s"
    except OSError as exc:
        return False, str(exc)
    if proc.returncode == 0:
        return True, ""
    output = proc.stdout + (("\n" if proc.stdout else "") + proc.stderr if proc.stderr else "")
    return False, output[:2000] or f"exit {proc.returncode}"
