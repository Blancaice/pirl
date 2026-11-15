"""Credential-shaped redaction for durable artifacts (journals, run records)."""

from __future__ import annotations

import re
from typing import Any, Mapping

REDACTED = "[REDACTED]"

_SECRET_RE = re.compile(
    r"(?i)(\b(?:api[_-]?key|access[_-]?token|auth[_-]?token|password|secret)\b\s*[:=]\s*)([^\s,;&]+)"
)
_BEARER_RE = re.compile(r"(?i)(\bbearer\s+)([^\s]+)")


def redact_text(text: str) -> str:
    """Replace credential-shaped substrings; non-strings pass through."""
    if not isinstance(text, str):
        return text
    text = _SECRET_RE.sub(r"\1" + REDACTED, text)
    return _BEARER_RE.sub(r"\1" + REDACTED, text)


def _redact_call(call: Any) -> Any:
    if not isinstance(call, dict):
        return call
    function = call.get("function")
    if not isinstance(function, dict) or not isinstance(function.get("arguments"), str):
        return call
    return {**call, "function": {**function, "arguments": redact_text(function["arguments"])}}


def redact_message(message: Mapping[str, Any]) -> dict:
    """Redact the model-visible fields of one journal message."""
    out = dict(message)
    if isinstance(out.get("content"), str):
        out["content"] = redact_text(out["content"])
    calls = out.get("tool_calls")
    if isinstance(calls, list):
        out["tool_calls"] = [_redact_call(call) for call in calls]
    return out


def redact(value: Any) -> Any:
    """Recursively redact strings inside dicts/lists (run records)."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, dict):
        return {key: redact(item) for key, item in value.items()}
    return value
