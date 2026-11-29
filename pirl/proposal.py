"""Trigger sources, proposal structure, and the verification gate (B3/B4/B5).

B3 — trigger selection is owned by ``SkillLearningPlugin``. This module only
defines the operation signature used by that trigger and the proposal/gate
data model.

B4 — a proposal is a skill *directory* that must carry tests:

    candidate/<name>/
    ├── SKILL.md          # description = routing words, body = instructions
    ├── scripts/          # optional runnable scripts (``scripts/run`` is the entrypoint)
    └── tests/            # 3~5 held-out (input, expected) examples
        └── case_1.{in,out}

B5 — the verification gate runs the *held-out* examples, never the successful
trace, so a skill cannot "prove itself" by replaying what just worked.

That is only the *first* gate. The examples here are still the generator's own,
so promotion additionally requires evaluator-owned cases and a regression check
(``pirl.skill_eval``), and every proposal is statically audited for dangerous
content before any of its scripts run (``pirl.skill_audit``).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Sequence

from .plugins.skills import validate_name, MAX_DESCRIPTION_LENGTH
from .skill_audit import audit_skill

# --------------------------------------------------------------------------- #
# B3 — trigger sources
# --------------------------------------------------------------------------- #

OUTCOME_SUCCESS = "success"
OUTCOME_FAILURE = "failure"

# Canonical runnable entrypoint that verification exercises.
ENTRYPOINT = "scripts/run"

# Variable-name markers stripped from the environment before generated code runs.
_SENSITIVE_ENV_MARKERS = (
    "API_KEY",
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "CREDENTIAL",
    "PIRL_",
    "AWS_",
    "SSH_",
)


@dataclass(frozen=True)
class ToolCall:
    """A single tool invocation in a run trace.

    ``result`` is a truncated, redacted preview of what the tool answered. Names
    and arguments alone only show what the agent tried; the answer is where the
    repository's conventions and the failing assertion actually live, so the
    generator cannot distil a usable skill without it.
    """

    name: str
    args: str = ""
    result: str = ""


def _tool_name(tool) -> str:
    return tool.name if isinstance(tool, ToolCall) else str(tool)


def repeated_operation_pattern(trace: Sequence, n: int = 3) -> bool:
    """True when one non-read operation repeats with identical arguments.

    Tool names alone are too broad: three ``read_file`` calls are normal, but
    three identical writes or test commands with no progress are useful stuck
    signals. Arguments are normalized as JSON when possible so key ordering
    and whitespace do not hide an identical operation.
    """
    import json

    ignored = {"read_file", "list_files", "search"}
    signatures = []
    for item in trace:
        name = _tool_name(item)
        if name in ignored:
            signatures.append(None)
            continue
        args = getattr(item, "args", "") if hasattr(item, "args") else ""
        try:
            normalized = json.dumps(json.loads(str(args)), sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError, json.JSONDecodeError):
            normalized = " ".join(str(args).split())
        signatures.append((name, normalized))

    for index in range(len(signatures) - n + 1):
        block = signatures[index : index + n]
        if block[0] is not None and len(set(block)) == 1:
            return True
    return False


# --------------------------------------------------------------------------- #
# B4 — proposal structure
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class CaseSpec:
    """One held-out (input, expected) example."""

    input: str = ""
    expected: str = ""


@dataclass
class Proposal:
    """A candidate skill generated from a run trace.

    ``scripts`` maps relative file names (under ``scripts/``) to their content.
    ``tests`` are the held-out examples written as ``tests/case_N.in`` /
    ``tests/case_N.out``.
    """

    name: str
    description: str
    body: str
    tests: List[CaseSpec] = field(default_factory=list)
    scripts: Dict[str, str] = field(default_factory=dict)
    disable_model_invocation: bool = False

    def validate(self, *, strict: bool = False) -> List[str]:
        """Validate untrusted model output before it reaches the store."""
        errors = validate_name(self.name)
        if not isinstance(self.description, str) or not self.description.strip():
            errors.append("description is required")
        elif len(self.description) > MAX_DESCRIPTION_LENGTH:
            errors.append("description is too long")
        if not isinstance(self.body, str) or not self.body.strip():
            errors.append("body is required")
        if strict and len(self.tests) < 3:
            errors.append("strict verification requires at least 3 generated cases")
        for filename in self.scripts:
            path = Path(filename)
            if path.is_absolute() or ".." in path.parts or not filename.strip():
                errors.append(f"script path escapes scripts/: {filename!r}")
        for index, case in enumerate(self.tests, 1):
            if not isinstance(case.input, str) or not isinstance(case.expected, str):
                errors.append(f"case {index} must contain string input and expected output")
        return errors

    def render_skill_md(self) -> str:
        """Render the full ``SKILL.md`` (frontmatter + body)."""
        fm = f"name: {self.name}\ndescription: {self.description}"
        if self.disable_model_invocation:
            fm += "\ndisable-model-invocation: true"
        return f"---\n{fm}\n---\n{self.body}\n"

    def materialize(self, target: str | Path) -> Path:
        """Write this proposal to disk as a skill directory and return it."""
        target = Path(target)
        target.mkdir(parents=True, exist_ok=True)
        (target / "SKILL.md").write_text(self.render_skill_md(), encoding="utf-8")

        if self.scripts:
            scripts_dir = target / "scripts"
            scripts_dir.mkdir(exist_ok=True)
            for filename, content in self.scripts.items():
                path = scripts_dir / filename
                path.parent.resolve().relative_to(scripts_dir.resolve())
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
                path.chmod(0o755)

        if self.tests:
            tests_dir = target / "tests"
            tests_dir.mkdir(exist_ok=True)
            for index, case in enumerate(self.tests, start=1):
                (tests_dir / f"case_{index}.in").write_text(case.input, encoding="utf-8")
                (tests_dir / f"case_{index}.out").write_text(case.expected, encoding="utf-8")

        return target

    @classmethod
    def from_dir(cls, directory: str | Path) -> "Proposal":
        """Load a proposal from an existing skill directory (for re-verification)."""
        from .frontmatter import parse_frontmatter

        directory = Path(directory)
        skill_md = directory / "SKILL.md"
        if not skill_md.is_file():
            raise FileNotFoundError(f"SKILL.md not found in {directory}")

        parsed = parse_frontmatter(skill_md.read_text(encoding="utf-8"))
        frontmatter = parsed["frontmatter"]
        name = frontmatter.get("name") or directory.name
        description = frontmatter.get("description") or ""
        body = parsed["body"]

        scripts: Dict[str, str] = {}
        scripts_dir = directory / "scripts"
        if scripts_dir.is_dir():
            for path in sorted(scripts_dir.rglob("*")):
                if path.is_file():
                    scripts[str(path.relative_to(scripts_dir))] = path.read_text(
                        encoding="utf-8"
                    )

        tests: List[CaseSpec] = []
        tests_dir = directory / "tests"
        if tests_dir.is_dir():
            for in_path in sorted(tests_dir.glob("*.in")):
                out_path = in_path.with_suffix(".out")
                tests.append(
                    CaseSpec(
                        input=in_path.read_text(encoding="utf-8"),
                        expected=(
                            out_path.read_text(encoding="utf-8")
                            if out_path.is_file()
                            else ""
                        ),
                    )
                )

        return cls(
            name=name,
            description=description,
            body=body,
            tests=tests,
            scripts=scripts,
            disable_model_invocation=frontmatter.get("disable-model-invocation") is True,
        )


# --------------------------------------------------------------------------- #
# B5 — verification gate
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class CaseResult:
    """Outcome of running one held-out test case."""

    case_index: int
    passed: bool
    expected: str
    actual: str
    error: str = ""


@dataclass(frozen=True)
class VerificationResult:
    """Result of the verification gate."""

    passed: bool
    results: List[CaseResult]
    reason: str = ""


def _case_environment() -> Dict[str, str]:
    """A copy of the environment with credentials and harness knobs removed.

    Generated code is untrusted: it should not be able to read the API keys that
    are about to be used to ask the model for the *next* proposal.
    """
    return {
        key: value
        for key, value in os.environ.items()
        if not any(marker in key.upper() for marker in _SENSITIVE_ENV_MARKERS)
    }


def run_case(entrypoint: Path, case: CaseSpec, *, timeout: int = 10) -> tuple[str, str]:
    """Run the entrypoint script with ``case.input`` on stdin; return (stdout, error)."""
    directory = entrypoint.parent
    cwd = directory.parent if directory.name == "scripts" else directory
    env = _case_environment()
    # ``~`` and temp files must resolve inside the skill while its code runs.
    env["HOME"] = str(cwd)
    env["TMPDIR"] = str(cwd)
    try:
        proc = subprocess.run(
            [str(entrypoint)],
            input=case.input,
            text=True,
            capture_output=True,
            timeout=timeout,
            cwd=str(cwd),
            env=env,
        )
    except FileNotFoundError:
        return "", f"entrypoint not executable: {entrypoint}"
    except subprocess.TimeoutExpired:
        return "", f"timed out after {timeout}s"
    except OSError as exc:
        return "", str(exc)

    if proc.returncode != 0:
        return proc.stdout, proc.stderr.strip() or f"exit code {proc.returncode}"
    return proc.stdout, ""


def verify_cases(
    proposal: Proposal,
    cases: Sequence[CaseSpec],
    *,
    work_dir: str | Path,
    entrypoint: str = ENTRYPOINT,
    timeout: int = 10,
) -> VerificationResult:
    """Run evaluator-owned cases against an already materialized proposal.

    These cases must come from outside the model-generated Proposal. Keeping
    this as a separate API makes it impossible for callers to accidentally
    claim that generated examples are hidden examples.
    """
    entry = Path(work_dir) / entrypoint
    if not cases:
        return VerificationResult(False, [], "no independent cases supplied")
    results: List[CaseResult] = []
    for index, case in enumerate(cases, start=1):
        actual, error = run_case(entry, case, timeout=timeout)
        results.append(CaseResult(index, error == "" and actual.strip() == case.expected.strip(), case.expected, actual, error))
    return VerificationResult(
        all(result.passed for result in results), results,
        "" if all(result.passed for result in results) else "independent tests failed",
    )


def verify(
    proposal: Proposal,
    *,
    work_dir: str | Path | None = None,
    entrypoint: str = ENTRYPOINT,
    timeout: int = 10,
    strict: bool = False,
) -> VerificationResult:
    """Run the proposal's held-out examples independently.

    The proposal is materialized into ``work_dir`` (a temp dir when omitted) and
    every ``tests/case_N.in`` is fed to ``scripts/run``; its stdout must match
    ``tests/case_N.out``. Never replays the originating trace. A static safety
    audit runs *before* any generated code executes.
    """
    validation = proposal.validate(strict=strict)
    if validation:
        return VerificationResult(False, [], "; ".join(validation))
    if not proposal.tests:
        return VerificationResult(False, [], "proposal carries no tests")

    owns_dir = work_dir is None
    work_dir = Path(work_dir) if work_dir is not None else Path(
        tempfile.mkdtemp(prefix="pirl-verify-")
    )

    try:
        proposal.materialize(work_dir)

        audit = audit_skill(work_dir)
        if not audit.passed:
            return VerificationResult(False, [], audit.reason())

        entry = work_dir / entrypoint
        if not entry.is_file():
            return VerificationResult(
                False, [], f"no runnable entrypoint at {entrypoint}"
            )

        results: List[CaseResult] = []
        for index, case in enumerate(proposal.tests, start=1):
            actual, error = run_case(entry, case, timeout=timeout)
            passed = error == "" and actual.strip() == case.expected.strip()
            results.append(
                CaseResult(
                    case_index=index,
                    passed=passed,
                    expected=case.expected,
                    actual=actual,
                    error=error,
                )
            )

        all_passed = all(r.passed for r in results)
        reason = "" if all_passed else "held-out tests failed"
        return VerificationResult(all_passed, results, reason)
    finally:
        if owns_dir:
            shutil.rmtree(work_dir, ignore_errors=True)
