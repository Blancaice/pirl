"""Small, deterministic policies used by the Agent turn loop.

Keeping these decisions outside ``agent.py`` makes the orchestration loop
about state transitions rather than parsing, budgeting, and shell heuristics.
The functions are deliberately side-effect free so they can be tested with a
fake model without constructing a full Agent.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Mapping

from .tools import ToolResult, _bash_looks_read_only

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_MUTATION_TOOLS = frozenset({"write_file", "apply_patch", "edit_file"})


def parse_tool_args(raw: str) -> dict[str, Any] | str:
    """Parse model arguments and return a user-facing error instead of raising."""
    if not raw.strip():
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as error:
        return f"invalid tool arguments: {error}"
    return value if isinstance(value, dict) else "tool arguments must be a JSON object"


def may_mutate(tool_call: Any, args: Any) -> bool:
    """Conservatively classify a tool call for scheduling/progress checks."""
    if tool_call.name in _MUTATION_TOOLS:
        return True
    if tool_call.name == "bash":
        command = str(args.get("command", "")) if isinstance(args, Mapping) else ""
        return not _bash_looks_read_only(command)
    return False


def evidence_preview(result: ToolResult, limit: int = 400) -> str:
    """Head of a tool result, for the trace the skill generator reads.

    ``result_preview`` deliberately shows one line (progress display). A skill
    generator needs the opposite: the *content* the repository answered with --
    the source it read, the assertion that failed -- otherwise it can only see
    what the agent tried and has to guess the convention.
    """
    text = _ANSI_RE.sub("", (result.error or result.content or "")).strip()
    if not text:
        return ""
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text[:limit]


def result_preview(result: ToolResult, limit: int = 160) -> str:
    text = _ANSI_RE.sub("", (result.error or result.content or "")).strip()
    if not text:
        return ""
    lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith(("[exit ", "[stderr]"))
    ]
    if not lines:
        return ""
    return (lines[0] if result.error else lines[-1])[:limit]


def steering_message(reason: str) -> str:
    hint = {
        "repeated tool call detected": "You have repeated the same tool call. Repeating it cannot change the result.",
        "no file or test progress": "Your last attempts left the workspace unchanged.",
        "no new evidence": "Your last turns only re-observed state you had already seen; more turns like these will not produce new information.",
    }.get(reason, reason)
    return (
        f'{hint} Stop investigating. Call finish with what you already know '
        '(including "no error found" when that is the honest answer), or '
        "state exactly which missing check would change your conclusion."
    )


def budget_failure(
    *, started: float, tool_calls: int, usage: Any, max_runtime_seconds: float | None,
    max_total_tokens: int | None, max_tool_calls: int | None, max_cost_usd: float | None,
    input_cost_per_1k: float | None, output_cost_per_1k: float | None,
) -> str | None:
    if max_runtime_seconds is not None and time.monotonic() - started >= max_runtime_seconds:
        return f"max runtime exceeded ({max_runtime_seconds:g}s)"
    if max_total_tokens is not None and usage.total_tokens >= max_total_tokens:
        return f"max total tokens exceeded ({max_total_tokens})"
    if max_tool_calls is not None and tool_calls >= max_tool_calls:
        return f"max tool calls exceeded ({max_tool_calls})"
    if max_cost_usd is not None and input_cost_per_1k is not None and output_cost_per_1k is not None:
        cost = usage.prompt_tokens / 1000 * input_cost_per_1k + usage.completion_tokens / 1000 * output_cost_per_1k
        if cost >= max_cost_usd:
            return f"max cost exceeded (${max_cost_usd:.4f})"
    return None
