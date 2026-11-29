"""Persistent, verifier-backed failure-pattern learning plugin."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable, Sequence

from ..proposal import Proposal, repeated_operation_pattern

EXCLUDED = {
    "infra": ("connection", "network", "provider returned http", "cannot reach provider", "service unavailable"),
    "auth": ("unauthorized", "forbidden", "authentication", "invalid api key", "401", "403"),
    "timeout": ("timeout", "timed out"),
    "cancel": ("cancelled", "canceled"),
}


def classify_failure(message: str) -> str:
    text = message.lower()
    for category, markers in EXCLUDED.items():
        if any(marker in text for marker in markers):
            return category
    return "task"


# The deterministic loop guards all mean the same thing: the run made no
# progress and was stopped. They differ only in which guard won the race, so
# they must share one failure class -- otherwise "stuck" arrives as three
# near-miss signatures and the threshold is never reached.
STUCK_MESSAGES = frozenset(
    {
        "no new evidence",
        "no file or test progress",
        "repeated tool call detected",
        "max steps exceeded",
    }
)


def failure_class(message: str) -> str:
    """Normalized identity of one failure, independent of the trace.

    The trace deliberately plays no part. Empirically the tail of a stuck run is
    not stable (``bash,bash`` / ``write_file,bash,read_file`` / ``bash,bash,bash``
    for the same task), so hashing any part of it turns one recurring failure
    into several near-misses and the threshold is never reached. The ledger is
    workspace-scoped, which is what keeps unrelated projects apart.
    """
    normalized = re.sub(r"\b\d+\b", "#", message.lower()).strip()[:1000]
    if normalized in STUCK_MESSAGES:
        return "stuck"
    # ``finish(success=false)`` closes with no message; it is the model giving
    # up, not a stuck guard, but it is still a real task failure.
    return normalized or "gave-up"


def failure_signature(message: str, trace: Sequence[Any]) -> str:
    """Stable cross-run identity for one failure pattern.

    The pattern is the failure class alone; ``trace`` is accepted for call-site
    compatibility and intentionally not hashed (see :func:`failure_class`).
    """
    payload = json.dumps({"message": failure_class(message)}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


class FailureCandidateStore:
    """Atomic JSON ledger of repeated signatures, scoped to a workspace."""
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def _read(self) -> dict:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def record(self, signature: str, message: str, run_id: str = "") -> int:
        data = self._read()
        row = data.setdefault(signature, {"count": 0, "message": message[:1000], "runs": []})
        if run_id and run_id in row["runs"]:
            return int(row["count"])
        row["count"] += 1
        if run_id:
            row["runs"].append(run_id)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(self.path.suffix + ".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temp.replace(self.path)
        return int(row["count"])


class SkillLearningPlugin:
    """Accumulate verifier-backed task failures; generate only at threshold."""
    def __init__(self, candidates: FailureCandidateStore,
                 generator: Callable[[Sequence, str], Proposal], *, threshold: int = 3,
                 proposal_handler: Callable[[Proposal], Any] | None = None):
        self.candidates = candidates
        self.generator = generator
        self.threshold = max(2, threshold)
        self.proposal_handler = proposal_handler
        self.result: Any = None

    def on_run_end(self, *, trace: Sequence, outcome: str, message: str = "",
                   verification_failed: bool = False, run_id: str = "",
                   applied: set[str] | None = None) -> None:
        self.result = None
        if outcome != "failure" or not verification_failed or classify_failure(message) != "task":
            return
        # A run that gets stuck repeating the exact same non-read operation is
        # a local learning signal; it should not require three whole failed
        # tasks before producing a candidate. Cross-run failure accumulation
        # remains the higher-confidence fallback below.
        repeated_operation = repeated_operation_pattern(trace, n=3)
        signature = failure_signature(message, trace)
        failure_count = self.candidates.record(signature, message, run_id)
        if not repeated_operation and failure_count < self.threshold:
            return
        try:
            proposal = self.generator(trace, message)
            self.result = self.proposal_handler(proposal) if self.proposal_handler else proposal
        except Exception as exc:
            self.result = exc
