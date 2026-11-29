"""Evaluator-owned acceptance cases and the promotion gate for generated skills.

Why this module exists
----------------------

A proposal written by the generator also carries the generator's own examples.
Verifying the proposal against its own ``tests/`` only shows that the model can
make a script and examples agree with each other; it says nothing about
generalisation, and it lets the generator choose its own grade.

This module separates *authority over cases* from *authorship of the skill*:

* :class:`IndependentCaseBank` stores acceptance cases outside the skill tree
  (``<skills root>/evaluator/<name>/``), with provenance in ``manifest.json``.
  The self-generation loop never writes here; a bank whose ``origin`` says it
  was produced by the generator is refused.
* :class:`SkillEvaluator` runs that bank in order, and refuses to promote when
  the bank is missing, too small, shares inputs with the model's own examples,
  contains dangerous content, or **regresses a case that the currently pinned
  version already passed**.
* Reports are plain dataclasses so the loop, the registry and the CLI all see
  the same evidence.

Guarantees are bounded and explicit: passing a sealed bank of N human-authored
cases is evidence, not proof, of generalisation. The point is that the *skill
author no longer controls the exam*.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .proposal import (
    ENTRYPOINT,
    CaseResult,
    CaseSpec,
    Proposal,
    verify_cases,
)
from .skill_audit import AuditReport, audit_skill, skill_digest

# A bank smaller than this cannot distinguish a skill from a lookup table.
MIN_INDEPENDENT_CASES = 5
BANK_CASES_FILE = "cases.jsonl"
BANK_MANIFEST_FILE = "manifest.json"
GENERATOR_ORIGINS = {"generator", "model", "self"}
INDEPENDENT_ORIGINS = {"human", "ci", "reviewed", "fixture"}


class CaseBankError(ValueError):
    """The evaluator-owned case bank is missing or not independent."""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def case_digest(case: CaseSpec) -> str:
    """Stable digest of one (input, expected) pair."""
    payload = json.dumps([case.input, case.expected], ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def input_key(text: str) -> str:
    """Normalise an input for independence checks (whitespace-insensitive)."""
    return " ".join(str(text).split())


@dataclass(frozen=True)
class BankedCases:
    """A loaded case bank plus its provenance."""

    name: str
    cases: Tuple[CaseSpec, ...]
    manifest: Dict[str, Any]
    path: Path

    @property
    def origin(self) -> str:
        return str(self.manifest.get("origin", "")).strip().lower()

    @property
    def author(self) -> str:
        return str(self.manifest.get("author", "")).strip()


class IndependentCaseBank:
    """Evaluator-owned acceptance cases, stored apart from the skill tree.

    Layout::

        <skills root>/evaluator/<name>/
        ├── manifest.json    # origin / author / created_at / cases digest
        └── cases.jsonl      # one {"input": ..., "expected": ...} per line

    The directory is outside the workspace and is not a model-readable root, so
    a skill cannot rewrite its own exam.
    """

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def directory(self, name: str) -> Path:
        return self.root / name

    def exists(self, name: str) -> bool:
        return (self.directory(name) / BANK_CASES_FILE).is_file()

    # ------------------------------------------------------------------ #
    # Write (evaluator / human surface)
    # ------------------------------------------------------------------ #

    def save(
        self,
        name: str,
        cases: Sequence[CaseSpec],
        *,
        author: str,
        origin: str = "human",
        notes: str = "",
    ) -> Path:
        """Persist a bank. ``author`` and ``origin`` are required provenance."""
        origin = (origin or "").strip().lower()
        author = (author or "").strip()
        if not author:
            raise CaseBankError("case bank requires a non-empty author")
        if origin in GENERATOR_ORIGINS:
            raise CaseBankError(
                f"a bank with origin={origin!r} is not independent; "
                "cases must be authored by a human or a CI evaluator"
            )
        if origin not in INDEPENDENT_ORIGINS:
            raise CaseBankError(
                f"unsupported case bank origin {origin!r}; "
                f"use one of {sorted(INDEPENDENT_ORIGINS)}"
            )
        if not cases:
            raise CaseBankError("case bank must contain at least one case")

        directory = self.directory(name)
        directory.mkdir(parents=True, exist_ok=True)
        lines = [
            json.dumps({"input": case.input, "expected": case.expected}, ensure_ascii=False)
            for case in cases
        ]
        cases_path = directory / BANK_CASES_FILE
        _atomic_write(cases_path, "\n".join(lines) + "\n")
        manifest = {
            "name": name,
            "origin": origin,
            "author": author,
            "created_at": now_iso(),
            "notes": notes,
            "cases": len(cases),
            "cases_digest": hashlib.sha256(
                cases_path.read_bytes()
            ).hexdigest(),
        }
        _atomic_write(
            directory / BANK_MANIFEST_FILE,
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        )
        return cases_path

    # ------------------------------------------------------------------ #
    # Read
    # ------------------------------------------------------------------ #

    def load(self, name: str) -> BankedCases:
        directory = self.directory(name)
        cases_path = directory / BANK_CASES_FILE
        manifest_path = directory / BANK_MANIFEST_FILE
        if not cases_path.is_file():
            raise CaseBankError(
                f"no evaluator-owned case bank for {name!r}; add independent "
                f"acceptance cases with `pirl cases add {name} --from <file> --author <you>`"
            )
        if not manifest_path.is_file():
            raise CaseBankError(
                f"case bank for {name!r} has no manifest; provenance is required"
            )
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise CaseBankError(f"unreadable case bank manifest for {name!r}: {error}")
        if not isinstance(manifest, dict):
            raise CaseBankError(f"case bank manifest for {name!r} must be a JSON object")

        origin = str(manifest.get("origin", "")).strip().lower()
        if origin in GENERATOR_ORIGINS:
            raise CaseBankError(
                f"case bank for {name!r} was written by the generator "
                f"(origin={origin!r}); it cannot verify its own proposal"
            )
        if origin not in INDEPENDENT_ORIGINS:
            raise CaseBankError(
                f"case bank for {name!r} has unknown origin {origin!r}"
            )
        if not str(manifest.get("author", "")).strip():
            raise CaseBankError(
                f"case bank for {name!r} has no author; provenance is required"
            )

        cases: List[CaseSpec] = []
        try:
            raw_lines = cases_path.read_text(encoding="utf-8").splitlines()
        except OSError as error:
            raise CaseBankError(f"unreadable case bank for {name!r}: {error}")
        for line_number, line in enumerate(raw_lines, 1):
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError as error:
                raise CaseBankError(
                    f"case bank for {name!r} line {line_number} is not JSON: {error}"
                )
            if not isinstance(payload, dict):
                raise CaseBankError(
                    f"case bank for {name!r} line {line_number} must be an object"
                )
            cases.append(
                CaseSpec(
                    input=str(payload.get("input", "")),
                    expected=str(payload.get("expected", "")),
                )
            )
        if not cases:
            raise CaseBankError(f"case bank for {name!r} is empty")
        return BankedCases(name=name, cases=tuple(cases), manifest=manifest, path=directory)


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    os.replace(temporary, path)


# --------------------------------------------------------------------------- #
# Loading evaluator cases from a human-authored source (CLI helper)
# --------------------------------------------------------------------------- #


def load_cases_from_path(path: str | Path) -> List[CaseSpec]:
    """Read cases from ``*.jsonl`` or from a directory of ``case_N.{in,out}``."""
    path = Path(path)
    if path.is_dir():
        cases: List[CaseSpec] = []
        for in_path in sorted(path.glob("*.in")):
            out_path = in_path.with_suffix(".out")
            if not out_path.is_file():
                raise CaseBankError(f"missing expected output for {in_path.name}")
            cases.append(
                CaseSpec(
                    input=in_path.read_text(encoding="utf-8"),
                    expected=out_path.read_text(encoding="utf-8"),
                )
            )
        if not cases:
            raise CaseBankError(f"no *.in/*.out case pairs in {path}")
        return cases

    if not path.is_file():
        raise CaseBankError(f"case source not found: {path}")
    cases = []
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        payload = json.loads(text)
        rows = payload.get("cases") if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            raise CaseBankError("JSON case source must be a list or {'cases': [...]}")
        for row in rows:
            if not isinstance(row, dict):
                raise CaseBankError("each JSON case must be an object")
            cases.append(CaseSpec(str(row.get("input", "")), str(row.get("expected", ""))))
        return cases

    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as error:
            raise CaseBankError(f"line {line_number} is not JSON: {error}")
        if not isinstance(row, dict):
            raise CaseBankError(f"line {line_number} must be an object")
        cases.append(CaseSpec(str(row.get("input", "")), str(row.get("expected", ""))))
    if not cases:
        raise CaseBankError(f"no cases found in {path}")
    return cases


# --------------------------------------------------------------------------- #
# Evaluation
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class EvaluationReport:
    """Everything the gate learned about one candidate."""

    passed: bool
    reason: str = ""
    digest: str = ""
    audit: Optional[AuditReport] = None
    cases: Tuple[CaseResult, ...] = ()
    regressions: Tuple[CaseResult, ...] = ()
    bank_cases: Tuple[CaseSpec, ...] = ()
    bank_size: int = 0
    independent_cases: int = 0
    shared_inputs: int = 0
    min_cases: int = MIN_INDEPENDENT_CASES
    baseline_version: int = 0
    baseline_cases: int = 0

    def audit_findings(self) -> List[str]:
        return self.audit.summary() if self.audit is not None else []

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "reason": self.reason,
            "digest": self.digest,
            "bank_size": self.bank_size,
            "independent_cases": self.independent_cases,
            "shared_inputs": self.shared_inputs,
            "min_cases": self.min_cases,
            "baseline_version": self.baseline_version,
            "baseline_cases": self.baseline_cases,
            "audit": self.audit.summary() if self.audit is not None else [],
            "cases": [
                {"case": r.case_index, "passed": r.passed, "error": r.error}
                for r in self.cases
            ],
            "regressions": [
                {"case": r.case_index, "passed": r.passed, "error": r.error}
                for r in self.regressions
            ],
        }


class SkillEvaluator:
    """Promotion gate: audit + independent bank + regression against the pin."""

    def __init__(
        self,
        store: Any,
        bank: Optional[IndependentCaseBank] = None,
        *,
        min_cases: Optional[int] = None,
    ) -> None:
        self.store = store
        root = getattr(store, "evaluator_dir", None)
        self.bank = bank if bank is not None else IndependentCaseBank(root)
        self.min_cases = (
            min_cases
            if min_cases is not None
            else int(os.environ.get("PIRL_SKILL_MIN_CASES", str(MIN_INDEPENDENT_CASES)))
        )

    # ------------------------------------------------------------------ #
    # Individual checks
    # ------------------------------------------------------------------ #

    def _audit(self, directory: Path) -> AuditReport:
        return audit_skill(directory)

    # ------------------------------------------------------------------ #
    # Gate
    # ------------------------------------------------------------------ #

    def evaluate(
        self, proposal: Proposal, directory: str | Path
    ) -> EvaluationReport:
        """Run every gate in order of blast radius (audit before execution)."""
        directory = Path(directory)

        # 1. Static audit: never execute a skill that contains dangerous text.
        audit = self._audit(directory)
        digest = audit.digest or skill_digest(directory)
        if not audit.passed:
            return EvaluationReport(
                False, audit.reason(), digest=digest, audit=audit,
                min_cases=self.min_cases,
            )

        # 2. The exam must be owned by someone other than the skill author.
        try:
            banked = self.bank.load(proposal.name)
        except CaseBankError as error:
            return EvaluationReport(
                False, str(error), digest=digest, audit=audit,
                min_cases=self.min_cases,
            )

        # A case the generator also wrote cannot count as independent evidence
        # (otherwise 5 copies of its own examples would look like a bank).
        # Coincidental shared inputs are excluded; what matters is that enough
        # *independent* cases remain.
        generated_inputs = {input_key(case.input) for case in proposal.tests}
        independent_cases = tuple(
            case for case in banked.cases if input_key(case.input) not in generated_inputs
        )
        shared = len(banked.cases) - len(independent_cases)

        # 3. A handful of examples is not generalisation: demand a real bank.
        if len(independent_cases) < self.min_cases:
            if shared:
                reason = (
                    f"case bank shares {shared} input(s) with the proposal's own "
                    f"examples; only {len(independent_cases)} independent case(s) "
                    f"remain, at least {self.min_cases} required"
                )
            else:
                reason = (
                    f"case bank has {len(banked.cases)} case(s); at least "
                    f"{self.min_cases} independent cases are required"
                )
            return EvaluationReport(
                False, reason, digest=digest, audit=audit,
                bank_size=len(banked.cases), independent_cases=len(independent_cases),
                shared_inputs=shared, min_cases=self.min_cases,
            )

        entry = directory / ENTRYPOINT
        if not entry.is_file():
            return EvaluationReport(
                False, f"no runnable entrypoint at {ENTRYPOINT}", digest=digest,
                audit=audit, bank_size=len(banked.cases), min_cases=self.min_cases,
            )

        # 4. Independent cases.
        independent = verify_cases(proposal, independent_cases, work_dir=directory)
        if not independent.passed:
            failures = sum(1 for r in independent.results if not r.passed)
            return EvaluationReport(
                False,
                f"independent tests failed ({failures}/{len(independent.results)})",
                digest=digest, audit=audit, cases=tuple(independent.results),
                bank_size=len(banked.cases), min_cases=self.min_cases,
            )

        # 5. Regression against the currently pinned version's recorded cases.
        baseline_version, baseline_cases = self.store.baseline_cases(proposal.name)
        regressions: Tuple[CaseResult, ...] = ()
        if baseline_version and baseline_cases:
            baseline = verify_cases(proposal, baseline_cases, work_dir=directory)
            if not baseline.passed:
                regressions = tuple(baseline.results)
                failed = sum(1 for r in regressions if not r.passed)
                return EvaluationReport(
                    False,
                    f"regression against v{baseline_version}: "
                    f"{failed}/{len(regressions)} previously passing case(s) now fail",
                    digest=digest, audit=audit, cases=tuple(independent.results),
                    regressions=regressions, bank_size=len(banked.cases),
                    min_cases=self.min_cases, baseline_version=baseline_version,
                    baseline_cases=len(baseline_cases),
                )

        return EvaluationReport(
            True,
            "",
            digest=digest,
            audit=audit,
            cases=tuple(independent.results),
            regressions=regressions,
            bank_cases=independent_cases,
            bank_size=len(banked.cases),
            independent_cases=len(independent_cases),
            shared_inputs=shared,
            min_cases=self.min_cases,
            baseline_version=baseline_version,
            baseline_cases=len(baseline_cases),
        )


__all__ = [
    "BANK_CASES_FILE",
    "BANK_MANIFEST_FILE",
    "BankedCases",
    "CaseBankError",
    "EvaluationReport",
    "IndependentCaseBank",
    "MIN_INDEPENDENT_CASES",
    "SkillEvaluator",
    "case_digest",
    "input_key",
    "load_cases_from_path",
]
