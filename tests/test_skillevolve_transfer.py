"""Unit tests for the transfer experiment driver (no model, no subprocess agent)."""

import json
import subprocess

import pytest

from eval import skillevolve_transfer as transfer
from pirl.llm import Completion

SLUG_SCRIPT = (
    "#!/usr/bin/env python3\n"
    "import re, sys\n"
    'print(re.sub(r"[^a-z0-9]+", "-", sys.stdin.read().strip().lower()).strip("-"), end="")\n'
)
SLUG_PROPOSAL = {
    "name": "whatever",
    "description": "generated",
    "body": "# slug",
    "scripts": {"run": SLUG_SCRIPT},
    "tests": [
        {"input": "Web Header", "expected": "web-header"},
        {"input": "Q_Q", "expected": "q-q"},
        {"input": "  Pad  ", "expected": "pad"},
    ],
}


class StubClient:
    def complete(self, messages):
        return Completion(json.dumps(SLUG_PROPOSAL))


class FlakyClient(StubClient):
    """Fails the first generation, succeeds on the retry."""

    def __init__(self):
        self.calls = 0

    def complete(self, messages):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("truncated JSON")
        return super().complete(messages)


def test_load_families_reads_manifest_and_paths():
    families = {family.name: family for family in transfer.load_families()}
    assert set(families) == {"slug", "duration", "money"}
    slug = families["slug"]
    assert slug.skill_name == "slugify-text"
    assert len(slug.heldout) == 5, "each family needs headroom, not 2 tasks"
    assert all(item.fixture.is_dir() and item.check.is_file() for item in slug.heldout)
    assert slug.seed_fixture.is_dir()
    assert slug.bank.is_file() and slug.hidden.is_file()
    assert slug.control.check.is_file()
    assert transfer.load_families(["money"])[0].name == "money"


def test_score_heldout_passes_after_reference_fix(tmp_path):
    fx = tmp_path / "workspace"
    import shutil

    shutil.copytree(transfer.FAMILIES_DIR / "money" / "heldout" / "refund", fx)
    check = transfer.FAMILIES_DIR / "money" / "checks" / "refund_test.py"
    slot = tmp_path / "slot"
    slot.mkdir()
    passed, _ = transfer.score_heldout(fx, check, slot)
    assert passed is False
    (fx / "refund.py").write_text(
        "from decimal import Decimal, ROUND_HALF_UP\n"
        "def refund_cents(amount):\n"
        '    return int((Decimal(str(amount)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))\n',
        encoding="utf-8",
    )
    passed, _ = transfer.score_heldout(fx, check, slot)
    assert passed is True


def _trial(task, resolved, steps=5, tokens=1000, repeat=1):
    return transfer.Trial(
        task=task, phase="x", resolved=resolved, steps=steps,
        tokens=tokens, seconds=1.0, outcome="success", repeat=repeat,
    )


def test_summarize_transfer_metrics():
    family = transfer.FamilyResult(
        name="slug",
        candidate=True,
        activated=True,
        hidden_ok=True,
        applications=1,
        retrievals=2,
        baseline=[_trial("a", True), _trial("b", False)],
        transfer=[_trial("a", True, 4, 800), _trial("b", True, 4, 800)],
        control_baseline=_trial("c", True),
        control_post=_trial("c", False),
    )
    summary = transfer.summarize([family])
    assert summary["candidates"] == 1
    assert summary["learn_rate"] == 1.0
    assert summary["gate_false_accept"] == 0.0
    assert summary["baseline_resolve_rate"] == 0.5
    assert summary["transfer_resolve_rate"] == 1.0
    assert summary["transfer_gain"] == 0.5
    assert summary["efficiency_gain_steps"] == 0.2
    assert summary["negative_transfer"] == 1.0
    assert summary["adoption_rate"] == 1.0


def test_run_family_orchestration(tmp_path, monkeypatch):
    family = transfer.load_families(["slug"])[0]
    calls = []

    def fake_run_agent(
        workspace, prompt, *, verify="", max_steps=20, timeout=300.0,
        executor="direct", skills_root=None, session=None, env_overrides=None,
    ):
        calls.append({"prompt": prompt, "skills": str(skills_root) if skills_root else None})
        if env_overrides:
            store = transfer.SkillStore(skills_root)
            proposal = transfer.Proposal(
                name=SLUG_PROPOSAL["name"],
                description=SLUG_PROPOSAL["description"],
                body=SLUG_PROPOSAL["body"],
                scripts=SLUG_PROPOSAL["scripts"],
                tests=[
                    transfer.CaseSpec(item["input"], item["expected"])
                    for item in SLUG_PROPOSAL["tests"]
                ],
            )
            proposal.name = family.skill_name
            proposal.description = family.description
            draft = workspace.parent / "generated"
            proposal.materialize(draft)
            store.promote_to_candidate(
                proposal, draft, cases=transfer._cases(family.bank)
            )
        return {
            "exit_code": 0,
            "timed_out": False,
            "seconds": 0.1,
            "output": "",
            "outcome": "success",
            "steps": 2,
            "tokens": 100,
            "trace": [
                {"name": "write_file", "args": json.dumps({"path": "slug.py", "content": "x"})}
            ]
                if prompt.startswith(family.seed_prompt)
            else [],
            "self_gen": {
                "status": (
                    "candidate"
                    if env_overrides
                    else ""
                ),
                "message": "candidate",
            },
        }

    monkeypatch.setattr(transfer, "run_agent", fake_run_agent)
    monkeypatch.setattr(transfer, "score_heldout", lambda *args: (True, ""))

    result = transfer.run_family(
        family, tmp_path, FlakyClient(), max_steps=5, timeout=10, control=True
    )

    assert result.candidate is True, result.learn_reason
    assert result.activated is True
    assert result.hidden_ok is True
    assert len(result.baseline) == len(family.heldout)
    assert len(result.transfer) == len(family.heldout)
    assert result.control_baseline is not None and result.control_post is not None
    # Seed ran against the learn store; transfer runs used that same store.
    learn = str(tmp_path / "slug-learn" / "skills")
    assert any(call["skills"] == learn for call in calls if call["prompt"] == family.heldout[0].prompt)
    # Candidate name/description were pinned to the family (retrieval routing).
    active = tmp_path / "slug-learn" / "skills" / "active" / "slugify-text" / "SKILL.md"
    text = active.read_text(encoding="utf-8")
    assert "slugify-text" in text
    assert "URL slugs" in text


def _failure_result(**overrides):
    return {
        "exit_code": 1,
        "timed_out": False,
        "seconds": 0.1,
        "output": "",
        "outcome": "failure",
        "steps": 3,
        "tokens": 10,
        "trace": [],
        "self_gen": {"status": "", "message": ""},
    }


def test_run_family_replays_the_seed_towards_the_threshold(tmp_path, monkeypatch):
    family = transfer.load_families(["slug"])[0]
    seeds = []

    def fake_run_agent(workspace, prompt, *, verify="", max_steps=20, timeout=300.0,
                       executor="direct", skills_root=None, session=None,
                       env_overrides=None):
        if env_overrides:
            seeds.append(env_overrides["PIRL_SKILL_FAILURE_THRESHOLD"])
        return _failure_result()

    monkeypatch.setattr(transfer, "run_agent", fake_run_agent)
    monkeypatch.setattr(transfer, "score_heldout", lambda *args: (True, ""))

    result = transfer.run_family(
        family, tmp_path, StubClient(), max_steps=5, timeout=10,
        control=False, learn_attempts=3,
    )

    assert len(result.learning_attempts) == 3, "the seed was not replayed"
    assert seeds == ["3", "3", "3"], "attempts must share the production threshold"
    assert result.learn_status == transfer.NO_TRIGGER
    assert result.candidate is False
    assert result.learn_reason, "a miss must explain itself"

    summary = transfer.summarize([result])
    assert summary["not_triggered"] == 1
    assert summary["triggered"] == 0
    assert summary["learning_attempts"] == 3
    assert summary["gain_attributable"] is False
    assert summary["transfer_gain_attributed"] is None


def test_generation_error_stops_the_replay(tmp_path, monkeypatch):
    family = transfer.load_families(["slug"])[0]

    def fake_run_agent(workspace, prompt, *, verify="", max_steps=20, timeout=300.0,
                       executor="direct", skills_root=None, session=None,
                       env_overrides=None):
        return {
            **_failure_result(),
            "self_gen": {"status": "error", "message": "truncated JSON"},
        }

    monkeypatch.setattr(transfer, "run_agent", fake_run_agent)
    monkeypatch.setattr(transfer, "score_heldout", lambda *args: (True, ""))

    result = transfer.run_family(
        family, tmp_path, StubClient(), max_steps=5, timeout=10,
        control=False, learn_attempts=3,
    )

    assert result.learn_status == "error"
    assert len(result.learning_attempts) == 1, "errors are terminal, not retried"
    summary = transfer.summarize([result])
    assert summary["generation_errors"] == 1


def test_run_agent_survives_a_bytes_timeout(tmp_path, monkeypatch):
    """TimeoutExpired carries bytes on Python 3.9/3.10, not str."""
    workspace = tmp_path / "slot" / "repo"
    workspace.mkdir(parents=True)

    def fake_run(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 1, output=b"partial", stderr=b"err")

    monkeypatch.setattr(transfer.subprocess, "run", fake_run)

    result = transfer.run_agent(workspace, "do it", timeout=1)

    assert result["timed_out"] is True
    assert result["outcome"] == "timeout"
    assert "partial" in result["output"] and "err" in result["output"]
    # A killed run must not report the previous attempt's counters.
    assert result["steps"] == 0 and result["tokens"] == 0


def test_family_crash_keeps_measured_attempts(tmp_path, monkeypatch):
    family = transfer.load_families(["slug"])[0]
    calls = {"n": 0}

    def fake_run_agent(workspace, prompt, **kwargs):
        calls["n"] += 1
        if calls["n"] == 3:  # first learn replay explodes
            raise RuntimeError("boom")
        return _failure_result()

    monkeypatch.setattr(transfer, "run_agent", fake_run_agent)
    monkeypatch.setattr(transfer, "score_heldout", lambda *args: (True, ""))

    result = transfer.FamilyResult(name="slug", skill_name=family.skill_name)
    with pytest.raises(RuntimeError):
        transfer.run_family(
            family, tmp_path, StubClient(), max_steps=5, timeout=10,
            control=False, learn_attempts=3, result=result,
        )

    assert len(result.baseline) == 2, "baseline trials were already paid for"


def test_distill_mode_uses_the_real_verifier(tmp_path, monkeypatch):
    """Measuring transfer must not require a fake failure."""
    family = transfer.load_families(["slug"])[0]
    seen = {}

    verifies = []

    def fake_run_agent(workspace, prompt, *, verify="", **kwargs):
        verifies.append(verify)
        return _failure_result()

    def fake_distill(store, fam, client, trace, outcome, **kwargs):
        seen["outcome"] = outcome
        return transfer.LoopResult(True, "rejected", message="bad skill")

    monkeypatch.setattr(transfer, "run_agent", fake_run_agent)
    monkeypatch.setattr(transfer, "_distill", fake_distill)
    monkeypatch.setattr(transfer, "score_heldout", lambda *args: (True, ""))

    result = transfer.run_family(
        family, tmp_path, StubClient(), max_steps=5, timeout=10,
        control=False, learn_mode="distill",
    )

    seed_verifies = [item for item in verifies if item]
    assert seed_verifies, "the seed must run with a verifier"
    assert all("sys.exit(1)" not in item for item in seed_verifies), (
        "distill must not force a failure"
    )
    assert any("pytest" in item for item in seed_verifies), (
        "the seed keeps the family's real verifier"
    )
    assert result.learn_status == "rejected"
    assert len(result.learning_attempts) == 1
    assert result.candidate is False


def _wire_main(monkeypatch, tmp_path, learn_status):
    family = transfer.load_families(["slug"])[0]

    def fake_run_family(fam, workdir, client, **kwargs):
        out = kwargs["result"]
        out.learn_status = learn_status
        out.candidate = learn_status == "candidate"
        out.activated = out.candidate
        out.hidden_ok = out.candidate
        out.baseline = [_trial("a", True)]
        out.transfer = [_trial("a", True)]
        out.learning_attempts = [{"attempt": 1}]

    monkeypatch.setattr(transfer, "load_families", lambda only=(): [family])
    monkeypatch.setattr(transfer, "run_family", fake_run_family)
    monkeypatch.setattr(transfer, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setattr(transfer, "client_from_env", lambda: object())


def test_main_is_green_only_when_a_skill_was_learned(tmp_path, monkeypatch):
    _wire_main(monkeypatch, tmp_path, "candidate")
    code = transfer.main(["--only", "slug", "--workdir", str(tmp_path / "green")])
    assert code == 0


def test_main_fails_when_no_candidate(tmp_path, monkeypatch):
    _wire_main(monkeypatch, tmp_path, transfer.NO_TRIGGER)
    code = transfer.main(["--only", "slug", "--workdir", str(tmp_path / "red")])
    assert code == 1, "a run that learns nothing must not exit 0"


def test_main_allow_no_candidate_relaxes_the_exit_code(tmp_path, monkeypatch):
    _wire_main(monkeypatch, tmp_path, transfer.NO_TRIGGER)
    code = transfer.main(
        ["--only", "slug", "--workdir", str(tmp_path / "ok"), "--allow-no-candidate"]
    )
    assert code == 0


def test_repeats_rerun_a_and_c_on_fresh_slots(tmp_path, monkeypatch):
    family = transfer.load_families(["slug"])[0]
    prompts = []

    def fake_run_agent(workspace, prompt, *, verify="", **kwargs):
        prompts.append((prompt, str(workspace)))
        return _failure_result()

    monkeypatch.setattr(transfer, "run_agent", fake_run_agent)
    monkeypatch.setattr(transfer, "score_heldout", lambda *args: (True, ""))

    result = transfer.run_family(
        family, tmp_path, StubClient(), max_steps=5, timeout=10,
        control=False, repeats=2,
    )

    assert len(result.baseline) == 2 * len(family.heldout)
    assert len(result.transfer) == 2 * len(family.heldout)
    assert {trial.repeat for trial in result.baseline} == {1, 2}
    # Every A/C round gets its own workspace: no shared state between rounds.
    measured = [path for _, path in prompts if "-baseline-" in path or "-transfer-" in path]
    assert len(measured) == 2 * 2 * len(family.heldout)
    assert len(set(measured)) == len(measured)


def test_paired_outcomes_counts_task_level_flips():
    family = transfer.FamilyResult(
        name="x",
        baseline=[
            _trial("a", False),
            _trial("b", True),
            _trial("a", False, repeat=2),
        ],
        transfer=[
            _trial("a", True),          # improved
            _trial("b", True),          # tied
            _trial("a", False, repeat=2),  # tied
        ],
    )
    paired = transfer.paired_outcomes([family])
    assert paired == {
        "paired_total": 3,
        "paired_improved": 1,
        "paired_regressed": 0,
        "paired_tied": 2,
        "sign_test_p": 1.0,
    }


def test_sign_test_is_scale_free():
    assert transfer._sign_test_p(0, 0) == 1.0
    assert transfer._sign_test_p(2, 2) == 1.0
    # 8 wins, no losses out of 8 is the smallest p a 2-sided test can reach.
    assert transfer._sign_test_p(8, 0) == round(2 / 256, 4)
    assert transfer._sign_test_p(0, 8) == round(2 / 256, 4)

