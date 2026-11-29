"""Real-model A/B/C experiment: does a self-generated skill transfer?

Unlike ``eval.skillevolve`` (offline gate corpus) this driver spends model
tokens and measures the *utility* of self-evolution on small task families:

A. **baseline** — run held-out tasks with an empty skill store;
B. **learn**     — replay the seed through the same persistent
   verification-failure threshold used by ``pirl run`` (``--learn-attempts``
   runs share one workspace and one failure ledger); the CLI then invokes the
   real generator and the gate (evaluator case bank) decides candidate;
C. **transfer**  — run the same held-out tasks with the activated skill.

Held-out checks live outside the workspace and are injected only after the run,
so the agent cannot read the exam. A shared control task detects negative
transfer (an active skill making unrelated work worse).

Two learning modes make two different questions measurable:

* ``--learn-mode trigger`` (default) rehearses the production failure trigger
  (repeated verifier-backed failures). It answers "does the mechanism fire?".
* ``--learn-mode distill`` requests one proposal from a seed run explicitly and
  sends it through the same generator + gate. It answers "does a distilled skill
  transfer?" without inventing a failure, because a forced-failing verifier
  makes the seed run's "failure" fictional and the C-phase gain unattributable.

Reported metrics: ``learn_rate``, ``gate_false_accept``, ``transfer_gain``,
``transfer_gain_attributed``, ``efficiency_gain`` (steps/tokens),
``negative_transfer``, ``adoption_rate``.

Usage::

    python -m eval.skillevolve_transfer --list
    python -m eval.skillevolve_transfer --only slug
    python -m eval.skillevolve_transfer --workdir /tmp/pirl-transfer --json
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from pirl.env import load_dotenv
from pirl.generate import generator_from_client
from pirl.lifecycle import SkillStore
from pirl.llm import client_from_env
from pirl.plugins.self_generation import LoopResult, SelfGenLoop
from pirl.proposal import CaseSpec, Proposal, ToolCall, verify_cases
from pirl.run_history import RunStore
from pirl.skill_eval import IndependentCaseBank, SkillEvaluator

PIRL_ROOT = Path(__file__).resolve().parent.parent
FAMILIES_DIR = Path(__file__).resolve().parent / "families"

# The production trigger learns only after the same failure pattern recurs
# ``LEARN_THRESHOLD`` times, so the experiment replays the seed in one workspace
# instead of pretending a single run is enough. Attempts get some slack over the
# threshold because a replay can fail differently (guards and "gave up" are
# distinct classes); the loop always stops as soon as a candidate appears.
LEARN_THRESHOLD = 3
DEFAULT_LEARN_ATTEMPTS = 5

# The CLI emits no ``[self-gen]`` line when the trigger never fired; keep that
# distinct from a generation error so the report cannot call it "error".
NO_TRIGGER = "not-triggered"


# --------------------------------------------------------------------------- #
# Family manifest
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class TaskSpec:
    id: str
    fixture: Path
    module: str
    function: str
    prompt: str
    check: Path


@dataclass(frozen=True)
class Family:
    name: str
    skill_name: str
    description: str
    directory: Path
    seed_fixture: Path
    seed_prompt: str
    seed_verify: str
    heldout: tuple[TaskSpec, ...]
    control: TaskSpec
    bank: Path
    hidden: Path


def load_families(only: Sequence[str] = ()) -> List[Family]:
    selected = set(only)
    families: List[Family] = []
    for manifest in sorted(FAMILIES_DIR.glob("*/family.json")):
        directory = manifest.parent
        data = json.loads(manifest.read_text(encoding="utf-8"))
        if selected and data["name"] not in selected:
            continue
        control = data["control"]
        families.append(
            Family(
                name=str(data["name"]),
                skill_name=str(data["skill_name"]),
                description=str(data["description"]),
                directory=directory,
                seed_fixture=directory / data["seed"]["fixture"],
                seed_prompt=str(data["seed"]["prompt"]),
                seed_verify=str(data["seed"]["verify"]),
                heldout=tuple(
                    TaskSpec(
                        id=str(item["id"]),
                        fixture=directory / item["fixture"],
                        module=str(item["module"]),
                        function=str(item["function"]),
                        prompt=str(item["prompt"]),
                        check=directory / item["check"],
                    )
                    for item in data["heldout"]
                ),
                control=TaskSpec(
                    id=str(control["id"]),
                    fixture=directory / control["fixture"],
                    module=str(control["module"]),
                    function=str(control["function"]),
                    prompt=str(control["prompt"]),
                    check=directory / control["check"],
                ),
                bank=directory / data["bank"],
                hidden=directory / data["hidden"],
            )
        )
    return families


# --------------------------------------------------------------------------- #
# Running pirl
# --------------------------------------------------------------------------- #


def isolated_env(slot: Path, skills_root: Optional[Path] = None) -> Dict[str, str]:
    env = os.environ.copy()
    env["PIRL_SKILLS_ROOT"] = str(skills_root or (slot / "skills"))
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(PIRL_ROOT), env.get("PYTHONPATH", "")) if part
    )
    env["PATH"] = os.pathsep.join(
        part for part in (str(Path(sys.executable).parent), env.get("PATH", "")) if part
    )
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _text(value: Any) -> str:
    """Decode subprocess output that may still be bytes.

    ``text=True`` only covers the normal path: ``subprocess.TimeoutExpired``
    carries raw bytes on Python 3.9/3.10, so concatenating it as a string used to
    crash the whole family run.
    """
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _latest_record(workspace: Path) -> Dict[str, Any]:
    store = RunStore(workspace)
    runs = sorted(store.runs_dir.glob("run_*.json"))
    if not runs:
        return {}
    record = store.read_run(runs[-1].stem.removeprefix("run_"))
    return record.to_dict() if record is not None else {}


def run_agent(
    workspace: Path,
    prompt: str,
    *,
    verify: str = "",
    max_steps: int = 20,
    timeout: float = 300.0,
    executor: str = "direct",
    skills_root: Optional[Path] = None,
    session: Optional[Path] = None,
    env_overrides: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Run one ``pirl run`` subprocess in an isolated workspace."""
    slot = workspace.parent
    env = isolated_env(slot, skills_root)
    if env_overrides:
        env.update({str(key): str(value) for key, value in env_overrides.items()})
    command = [
        sys.executable,
        "-m",
        "pirl",
        "run",
        prompt,
        "--cwd",
        str(workspace),
        "--max-steps",
        str(max_steps),
        "--no-stream",
        "--approval",
        "auto",
        "--executor",
        executor,
    ]
    if executor == "direct":
        command.append("--allow-unsafe-execution")
    if verify:
        command += ["--verify", verify.replace("{python}", sys.executable)]
    if session is not None:
        command += ["--session", str(session)]

    started = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.run(
            command,
            cwd=str(PIRL_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        output = _text(proc.stdout) + _text(proc.stderr)
        code = proc.returncode
    except subprocess.TimeoutExpired as error:
        timed_out = True
        output = _text(error.stdout) + _text(error.stderr)
        code = None
    seconds = time.monotonic() - started
    # A killed run never wrote its record; reading the newest one would report
    # the previous attempt's steps/tokens as if they belonged to this one.
    record = {} if timed_out else _latest_record(workspace)
    usage = record.get("usage") or {}
    return {
        "exit_code": code,
        "timed_out": timed_out,
        "seconds": round(seconds, 1),
        "output": output[-4000:],
        "outcome": "timeout" if timed_out else record.get("outcome", ""),
        "steps": int(record.get("steps", 0) or 0),
        "tokens": int(usage.get("total_tokens", 0) or 0),
        "trace": record.get("trace", []),
        "self_gen": _self_gen_status(output),
    }


_SELF_GEN_RE = re.compile(r"\[self-gen\]\s+(\w+):\s*(.*)")


def _self_gen_status(output: str) -> Dict[str, str]:
    """Read the self-generation result emitted by the real CLI."""
    matches = _SELF_GEN_RE.findall(output or "")
    if not matches:
        return {"status": "", "message": ""}
    status, message = matches[-1]
    return {"status": status, "message": message.strip()}


def _copy_fixture(fixture: Path, workspace: Path) -> None:
    if workspace.exists():
        shutil.rmtree(workspace)
    shutil.copytree(fixture, workspace)


def score_heldout(workspace: Path, check: Path, slot: Path) -> tuple[bool, str]:
    """Inject the hidden check after the run, then run pytest."""
    target = workspace / f"_check_{check.stem}.py"
    shutil.copy(check, target)
    env = isolated_env(slot)
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", target.name],
            cwd=workspace,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        return False, "held-out checks timed out"
    return proc.returncode == 0, (_text(proc.stdout) + _text(proc.stderr))[-600:]


def _failure_ledger_state(workspace: Path) -> str:
    """Describe the persisted failure ledger so a missed trigger is explainable."""
    path = workspace / ".pirl" / "failure-candidates.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "no verifier-backed failure recorded"
    counts = sorted(
        (int(row.get("count", 0)) for row in data.values() if isinstance(row, dict)),
        reverse=True,
    )
    return f"highest failure count={counts[0] if counts else 0}"


def _distill(
    store: SkillStore,
    family: Family,
    client: Any,
    trace: Sequence[Any],
    outcome: str,
    raw_path: Optional[Path] = None,
) -> LoopResult:
    """Generate one proposal from a run and send it through the real gate.

    The failure trigger is exercised by ``--learn-mode trigger``; this path asks
    the generator directly, then reuses the production pipeline
    (audit + self-tests + evaluator-owned bank) unchanged. That keeps the gate
    independent while removing the fake failure from the transfer measurement.
    """
    calls = [
        ToolCall(
            str(item.get("tool", "")),
            str(item.get("args", "")),
            str(item.get("result", "") or ""),
        )
        for item in trace
    ]

    def generate(trace_: Sequence[Any], outcome_: str) -> Proposal:
        proposal = generator_from_client(client, raw_path=raw_path)(
            trace_, outcome_
        )
        # Route the skill to this family's evaluator bank.
        proposal.name = family.skill_name
        proposal.description = family.description
        return proposal

    try:
        proposal = generate(calls, outcome)
    except Exception as error:  # noqa: BLE001 - keep the experiment running
        return LoopResult(
            True, "error", message=f"{type(error).__name__}: {error}"
        )
    loop = SelfGenLoop(
        store,
        generator=generate,
        evaluator=SkillEvaluator(store),
        require_independent_verification=True,
    )
    return loop.on_run_end(calls, outcome, proposal=proposal)


def _cases(path: Path) -> tuple[CaseSpec, ...]:
    cases = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            cases.append(CaseSpec(str(row.get("input", "")), str(row.get("expected", ""))))
    return tuple(cases)


# --------------------------------------------------------------------------- #
# Experiment
# --------------------------------------------------------------------------- #


@dataclass
class Trial:
    task: str
    phase: str
    resolved: bool
    steps: int
    tokens: int
    seconds: float
    outcome: str
    detail: str = ""
    repeat: int = 1


@dataclass
class FamilyResult:
    name: str
    seed: Dict[str, Any] = field(default_factory=dict)
    learn_status: str = ""
    learn_reason: str = ""
    skill_name: str = ""
    hidden_ok: Optional[bool] = None
    hidden_detail: str = ""
    activated: bool = False
    candidate: bool = False
    skill_digest: str = ""
    skill_version: int = 0
    retrievals: int = 0
    applications: int = 0
    baseline: List[Trial] = field(default_factory=list)
    transfer: List[Trial] = field(default_factory=list)
    control_baseline: Optional[Trial] = None
    control_post: Optional[Trial] = None
    control_baseline_trials: List[Trial] = field(default_factory=list)
    control_post_trials: List[Trial] = field(default_factory=list)
    error: str = ""
    learning_attempts: List[Dict[str, Any]] = field(default_factory=list)


def _run_task(
    family: Family,
    task: TaskSpec,
    root: Path,
    phase: str,
    *,
    skills_root: Optional[Path],
    max_steps: int,
    timeout: float,
    repeat: int = 1,
) -> Trial:
    slot = root / f"{family.name}-{phase}-{task.id}-r{repeat}"
    workspace = slot / "repo"
    _copy_fixture(task.fixture, workspace)
    result = run_agent(
        workspace,
        task.prompt,
        max_steps=max_steps,
        timeout=timeout,
        skills_root=skills_root,
    )
    resolved, detail = score_heldout(workspace, task.check, slot)
    result["resolved"] = resolved and result["exit_code"] == 0 and not result["timed_out"]
    return Trial(
        task=task.id,
        phase=phase,
        resolved=bool(result["resolved"]),
        steps=result["steps"],
        tokens=result["tokens"],
        seconds=float(result["seconds"]),
        outcome=str(result["outcome"]),
        detail=detail if not resolved else "",
        repeat=repeat,
    )


def run_family(
    family: Family,
    root: Path,
    client: Any,
    *,
    max_steps: int,
    timeout: float,
    control: bool = True,
    learn_attempts: int = DEFAULT_LEARN_ATTEMPTS,
    learn_mode: str = "trigger",
    repeats: int = 1,
    result: Optional[FamilyResult] = None,
) -> FamilyResult:
    result = result or FamilyResult(name=family.name, skill_name=family.skill_name)
    root.mkdir(parents=True, exist_ok=True)

    rounds = max(1, int(repeats))

    # --- A. baseline ------------------------------------------------------ #
    # Repeats measure run-to-run noise: the same task is re-run from a fresh
    # copy, so A and C can be paired per (task, round) instead of only per task.
    for round_index in range(1, rounds + 1):
        for task in family.heldout:
            result.baseline.append(
                _run_task(
                    family, task, root, "baseline",
                    skills_root=None, max_steps=max_steps, timeout=timeout,
                    repeat=round_index,
                )
            )
        if control:
            trial = _run_task(
                family, family.control, root, "control-baseline",
                skills_root=None, max_steps=max_steps, timeout=timeout,
                repeat=round_index,
            )
            if result.control_baseline is None:
                result.control_baseline = trial
            result.control_baseline_trials.append(trial)

    # --- B. learn --------------------------------------------------------- #
    # Exercise the same failure-learning path as `pirl run`. The evaluator bank
    # must exist before the generator call, so install it before the learning
    # runs. Each attempt reuses the workspace, which is what lets the persisted
    # failure ledger accumulate towards the CLI's threshold.
    learn_slot = root / f"{family.name}-learn"
    learn_workspace = learn_slot / "repo"
    _copy_fixture(family.seed_fixture, learn_workspace)
    learn_skills = learn_slot / "skills"
    store = SkillStore(learn_skills)
    bank = IndependentCaseBank(store.evaluator_dir)
    bank.save(family.skill_name, _cases(family.bank), author="eval-evaluator")

    # Keep the run in the CLI's verification-failure path. The verifier is
    # intentionally guaranteed to fail for this trigger rehearsal; the trigger,
    # persistence, generator and gates are still the production CLI path.
    forced_failure_verify = '{python} -c "import sys; sys.exit(1)"'
    attempts = max(1, int(learn_attempts))
    if learn_mode == "distill":
        # One seed run against the family's real verifier: no forced failure, so
        # the trace is an honest sample of how the agent works on this project.
        seed = run_agent(
            learn_workspace,
            family.seed_prompt,
            verify=family.seed_verify.replace("{python}", sys.executable),
            max_steps=max_steps,
            timeout=timeout,
            skills_root=learn_skills,
            session=learn_slot / "session-1.jsonl",
            env_overrides={
                "PIRL_SELF_GEN_NAME": family.skill_name,
                "PIRL_SELF_GEN_DESCRIPTION": family.description,
            },
        )
        result.learning_attempts.append(
            {
                "attempt": 1,
                "outcome": seed["outcome"],
                "exit_code": seed["exit_code"],
                "self_gen": seed["self_gen"],
            }
        )
        result.seed = {
            "outcome": seed["outcome"],
            "exit_code": seed["exit_code"],
            "steps": seed["steps"],
            "tokens": seed["tokens"],
            "seconds": seed["seconds"],
            "attempts": 1,
        }
        loop_result = _distill(
            store,
            family,
            client,
            seed["trace"],
            seed["outcome"] or "run",
            raw_path=learn_slot / "generator-raw.txt",
        )
        result.learn_status = loop_result.status or NO_TRIGGER
        result.learn_reason = loop_result.message
        result.candidate = loop_result.status == "candidate"
    else:
        for attempt in range(1, attempts + 1):
            seed = run_agent(
                learn_workspace,
                family.seed_prompt,
                verify=forced_failure_verify,
                max_steps=max_steps,
                timeout=timeout,
                skills_root=learn_skills,
                session=learn_slot / f"session-{attempt}.jsonl",
                env_overrides={
                    "PIRL_SELF_GEN_NAME": family.skill_name,
                    "PIRL_SELF_GEN_DESCRIPTION": family.description,
                    "PIRL_SKILL_FAILURE_THRESHOLD": str(LEARN_THRESHOLD),
                },
            )
            status = seed["self_gen"].get("status", "")
            result.learning_attempts.append(
                {
                    "attempt": attempt,
                    "outcome": seed["outcome"],
                    "exit_code": seed["exit_code"],
                    "self_gen": seed["self_gen"],
                }
            )
            result.seed = {
                "outcome": seed["outcome"],
                "exit_code": seed["exit_code"],
                "steps": seed["steps"],
                "tokens": seed["tokens"],
                "seconds": seed["seconds"],
                "attempts": attempt,
            }
            result.learn_status = status or NO_TRIGGER
            result.learn_reason = seed["self_gen"].get("message", "")
            result.candidate = status == "candidate"
            # ``candidate`` and ``error`` are terminal; only a silent run is
            # worth replaying towards the threshold.
            if status:
                break
        if not result.candidate and result.learn_status == NO_TRIGGER:
            ledger = _failure_ledger_state(learn_workspace)
            result.learn_reason = result.learn_reason or ledger

    if result.candidate:
        candidate_dir = store.candidate_dir / family.skill_name
        proposal = Proposal.from_dir(candidate_dir)
        hidden = verify_cases(proposal, _cases(family.hidden), work_dir=candidate_dir)
        result.hidden_ok = hidden.passed
        result.hidden_detail = "" if hidden.passed else "hidden acceptance failed"
        # Human activation is simulated: a passing gate is the only automated
        # precondition; the experiment records whether activation was safe.
        store.activate(family.skill_name, reviewer="eval", reason="transfer experiment")
        result.activated = True

    # --- C. transfer ------------------------------------------------------ #
    for round_index in range(1, rounds + 1):
        for task in family.heldout:
            result.transfer.append(
                _run_task(
                    family, task, root, "transfer",
                    skills_root=learn_slot / "skills", max_steps=max_steps,
                    timeout=timeout, repeat=round_index,
                )
            )
        if control:
            trial = _run_task(
                family, family.control, root, "control-transfer",
                skills_root=learn_slot / "skills", max_steps=max_steps,
                timeout=timeout, repeat=round_index,
            )
            if result.control_post is None:
                result.control_post = trial
            result.control_post_trials.append(trial)

    if result.activated:
        record = store.get(family.skill_name)
        if record is not None:
            result.retrievals = record.retrievals
            result.applications = record.applications
            # Which exact bytes were verified: generated skills differ per run.
            result.skill_digest = record.digest
            result.skill_version = record.version
    return result


# --------------------------------------------------------------------------- #
# Metrics
# --------------------------------------------------------------------------- #


def _resolved(rows: Sequence[Trial]) -> int:
    return sum(1 for row in rows if row.resolved)


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def paired_outcomes(results: Sequence[FamilyResult]) -> Dict[str, Any]:
    """Compare A and C on the same (task, round); ties are uninformative.

    A resolved-rate delta hides which tasks flipped. Pairing makes the unit of
    evidence "one task got better / worse", which is what a sign test needs.
    """
    improved = regressed = tied = 0
    for result in results:
        baseline = {(trial.task, trial.repeat): trial.resolved for trial in result.baseline}
        for trial in result.transfer:
            key = (trial.task, trial.repeat)
            if key not in baseline:
                continue
            before = baseline[key]
            if before == trial.resolved:
                tied += 1
            elif trial.resolved:
                improved += 1
            else:
                regressed += 1
    total = improved + regressed + tied
    return {
        "paired_total": total,
        "paired_improved": improved,
        "paired_regressed": regressed,
        "paired_tied": tied,
        "sign_test_p": _sign_test_p(improved, regressed),
    }


def _sign_test_p(improved: int, regressed: int) -> float:
    """Two-sided exact binomial sign test (ties discarded)."""
    n = improved + regressed
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(min(improved, regressed) + 1))
    return round(min(1.0, 2 * tail / (2 ** n)), 4)


def summarize(results: Sequence[FamilyResult]) -> Dict[str, Any]:
    baseline = [trial for result in results for trial in result.baseline]
    transfer = [trial for result in results for trial in result.transfer]
    candidates = [result for result in results if result.candidate]
    activated = [result for result in results if result.activated]
    triggered = [
        result for result in results if result.learn_status not in ("", NO_TRIGGER)
    ]
    base_steps = _mean([trial.steps for trial in baseline])
    transfer_steps = _mean([trial.steps for trial in transfer])
    base_tokens = _mean([trial.tokens for trial in baseline])
    transfer_tokens = _mean([trial.tokens for trial in transfer])
    controls = [
        (result.control_baseline, result.control_post)
        for result in results
        if result.control_baseline is not None and result.control_post is not None
    ]
    negative = (
        _mean(
            [
                (1.0 if before.resolved else 0.0) - (1.0 if after.resolved else 0.0)
                for before, after in controls
            ]
        )
        if controls
        else 0.0
    )
    paired = paired_outcomes(results)
    base_rate = _resolved(baseline) / len(baseline) if baseline else 0.0
    transfer_rate = _resolved(transfer) / len(transfer) if transfer else 0.0
    # A gain measured without an activated skill is run-to-run variance, not
    # transfer: only the activated families can attribute it.
    attributed_base = [trial for result in activated for trial in result.baseline]
    attributed_transfer = [trial for result in activated for trial in result.transfer]
    attributed_gain = None
    if attributed_base and attributed_transfer:
        attributed_gain = round(
            _resolved(attributed_transfer) / len(attributed_transfer)
            - _resolved(attributed_base) / len(attributed_base),
            3,
        )
    return {
        "families": len(results),
        "errors": sum(1 for result in results if result.error),
        "generation_errors": sum(1 for result in results if result.learn_status == "error"),
        "seeds": len(results),
        "learning_attempts": sum(len(result.learning_attempts) for result in results),
        "triggered": len(triggered),
        "not_triggered": sum(
            1 for result in results if result.learn_status in ("", NO_TRIGGER)
        ),
        "candidates": len(candidates),
        "activated": len(activated),
        "learn_rate": round(len(candidates) / len(results), 3) if results else 0.0,
        "gate_false_accept": (
            round(
                sum(1 for result in candidates if result.hidden_ok is False)
                / len(candidates),
                3,
            )
            if candidates
            else 0.0
        ),
        "baseline_resolved": _resolved(baseline),
        "baseline_total": len(baseline),
        "transfer_resolved": _resolved(transfer),
        "transfer_total": len(transfer),
        "baseline_resolve_rate": round(base_rate, 3),
        "transfer_resolve_rate": round(transfer_rate, 3),
        "transfer_gain": round(transfer_rate - base_rate, 3),
        "transfer_gain_attributed": attributed_gain,
        "gain_attributable": bool(activated) and len(activated) == len(results),
        "steps_baseline": round(base_steps, 1),
        "steps_transfer": round(transfer_steps, 1),
        "efficiency_gain_steps": (
            round((base_steps - transfer_steps) / base_steps, 3) if base_steps else 0.0
        ),
        "tokens_baseline": round(base_tokens),
        "tokens_transfer": round(transfer_tokens),
        "efficiency_gain_tokens": (
            round((base_tokens - transfer_tokens) / base_tokens, 3) if base_tokens else 0.0
        ),
        "control_runs": len(controls),
        "negative_transfer": round(negative, 3),
        **paired,
        "retrievals": sum(result.retrievals for result in results),
        "applications": sum(result.applications for result in results),
        "adoption_rate": (
            round(
                sum(1 for result in activated if result.applications > 0)
                / len(activated),
                3,
            )
            if activated
            else 0.0
        ),
    }


def print_results(results: Sequence[FamilyResult]) -> None:
    print(
        f"{'family':12} {'seed':8} {'learn':12} {'hidden':7} {'A':>6} {'C':>6} "
        f"{'steps':>11} {'tokens':>13} {'retr':>5} {'apps':>5}"
    )
    print("-" * 98)
    for result in results:
        baseline_steps = _mean([trial.steps for trial in result.baseline])
        transfer_steps = _mean([trial.steps for trial in result.transfer])
        baseline_tokens = _mean([trial.tokens for trial in result.baseline])
        transfer_tokens = _mean([trial.tokens for trial in result.transfer])
        print(
            f"{result.name:12} {result.seed.get('outcome', '-'):8} "
            f"{result.learn_status:12} "
            f"{('ok' if result.hidden_ok else 'fail') if result.candidate else '-':7} "
            f"{_resolved(result.baseline)}/{len(result.baseline):<4} "
            f"{_resolved(result.transfer)}/{len(result.transfer):<4} "
            f"{baseline_steps:.1f}->{transfer_steps:.1f}   "
            f"{baseline_tokens:.0f}->{transfer_tokens:.0f}   "
            f"{result.retrievals:>5} {result.applications:>5}"
        )
        if result.error:
            print(f"  ! {result.error}")
        elif not result.candidate:
            print(
                f"  - no candidate after {len(result.learning_attempts)} learn "
                f"attempt(s): {result.learn_reason or 'trigger never fired'}"
            )
    summary = summarize(results)
    print("-" * 98)
    print(
        f"families={summary['families']} candidates={summary['candidates']} "
        f"triggered={summary['triggered']}/{summary['families']} "
        f"gen_errors={summary['generation_errors']} "
        f"learn_rate={summary['learn_rate']} "
        f"gate_false_accept={summary['gate_false_accept']} "
        f"transfer_gain={summary['transfer_gain']:+.3f} "
        f"steps_gain={summary['efficiency_gain_steps']:+.1%} "
        f"tokens_gain={summary['efficiency_gain_tokens']:+.1%} "
        f"negative_transfer={summary['negative_transfer']:+.3f} "
        f"adoption_rate={summary['adoption_rate']}"
    )
    print(
        f"paired (same task + round): improved={summary['paired_improved']} "
        f"regressed={summary['paired_regressed']} tied={summary['paired_tied']} "
        f"of {summary['paired_total']} — sign test p={summary['sign_test_p']}"
    )
    if not summary["gain_attributable"]:
        print(
            f"note: transfer_gain / negative_transfer are not attributable — "
            f"{summary['activated']}/{summary['families']} families had an active skill, "
            "so the C-phase deltas are run-to-run variance"
        )


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="eval.skillevolve_transfer",
        description="A/B/C transfer experiment for self-generated skills (uses the model)",
    )
    parser.add_argument("--only", action="append", default=[], help="family name")
    parser.add_argument("--workdir", default=None)
    parser.add_argument("--max-steps", type=int, default=20)
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--no-control", action="store_true", help="skip the control task")
    parser.add_argument(
        "--learn-attempts",
        type=int,
        default=DEFAULT_LEARN_ATTEMPTS,
        help="max seed replays sharing one failure ledger (stops at a candidate)",
    )
    parser.add_argument(
        "--learn-mode",
        choices=("trigger", "distill"),
        default="trigger",
        help="trigger: rehearse the production failure trigger; "
        "distill: request one proposal from a seed run and measure transfer",
    )
    parser.add_argument(
        "--allow-no-candidate",
        action="store_true",
        help="exit 0 even when a family never produced a skill candidate",
    )
    parser.add_argument(
        "--repeats",
        type=int,
        default=1,
        help="re-run the A/C measurement N times (same tasks, fresh workspaces)",
    )
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    families = load_families(args.only)
    if args.list:
        for family in families:
            print(
                f"{family.name:12} skill={family.skill_name:16} "
                f"heldout={len(family.heldout)} seed={family.seed_fixture.name}"
            )
        return 0
    if not families:
        print("no families matched", file=sys.stderr)
        return 2

    load_dotenv(PIRL_ROOT / ".env")
    try:
        client = client_from_env()
    except Exception as error:  # noqa: BLE001 - configuration error
        print(f"pirl: {error}", file=sys.stderr)
        return 2

    workdir = (
        Path(args.workdir).expanduser().resolve()
        if args.workdir
        else Path(tempfile.mkdtemp(prefix="pirl-transfer-"))
    )
    workdir.mkdir(parents=True, exist_ok=True)
    print(
        f"families={len(families)} workdir={workdir} learn_mode={args.learn_mode}",
        file=sys.stderr,
    )

    results: List[FamilyResult] = []
    for family in families:
        print(f"  {family.name}: baseline...", file=sys.stderr)
        # The result is created here so a crash keeps the runs already measured.
        result = FamilyResult(name=family.name, skill_name=family.skill_name)
        try:
            run_family(
                family,
                workdir,
                client,
                max_steps=args.max_steps,
                timeout=args.timeout,
                control=not args.no_control,
                learn_attempts=args.learn_attempts,
                learn_mode=args.learn_mode,
                repeats=args.repeats,
                result=result,
            )
        except Exception as error:  # noqa: BLE001 - one family must not stop the sweep
            result.error = f"{type(error).__name__}: {error}"
        results.append(result)
        print(
            f"  {family.name}: {results[-1].learn_status or 'error'} "
            f"({len(results[-1].learning_attempts)} learn attempt(s))",
            file=sys.stderr,
        )

    summary = summarize(results)
    payload = {
        "summary": {
            **summary,
            "learn_mode": args.learn_mode,
            "repeats": args.repeats,
        },
        "families": [asdict(result) for result in results],
    }
    (workdir / "transfer-summary.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print_results(results)
    print(f"\nresults: {workdir / 'transfer-summary.json'}")
    ok = (
        summary["families"] > 0
        and summary["errors"] == 0
        and summary["generation_errors"] == 0
    )
    if ok and summary["candidates"] < summary["families"]:
        # A run that learns nothing must not look green: that was the original
        # false pass (empty status counted as neither error nor miss).
        if not args.allow_no_candidate:
            print(
                f"pirl: only {summary['candidates']}/{summary['families']} families "
                "produced a skill candidate; pass --allow-no-candidate to accept "
                "this as a valid experiment run",
                file=sys.stderr,
            )
            ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
