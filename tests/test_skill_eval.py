"""Independent evaluation: provenance, minimum bank, overlap, regression."""

import json

import pytest

from pirl.lifecycle import STATUS_ACTIVE, STATUS_CANDIDATE, SkillStore
from pirl.proposal import CaseSpec, Proposal
from pirl.skill_eval import (
    CaseBankError,
    IndependentCaseBank,
    SkillEvaluator,
    case_digest,
)

UPPER = (
    "#!/usr/bin/env python3\n"
    "import sys\n"
    "print(sys.stdin.read().upper(), end='')\n"
)

MAP_SCRIPT = """#!/usr/bin/env python3
import sys
mapping = {X}
print(mapping.get(sys.stdin.read().strip(), "MISS"), end='')
"""


def make_proposal(name="upper", *, script=UPPER, tests=None):
    return Proposal(
        name=name,
        description="Uppercase input.",
        body="# Uppercase\n",
        scripts={"run": script},
        tests=tests if tests is not None else [CaseSpec("hello\n", "HELLO\n")],
    )


def materialize(tmp_path, proposal, directory="skill"):
    target = tmp_path / directory
    proposal.materialize(target)
    return target


def seed_bank(store, name, pairs, *, author="evaluator", origin="human"):
    bank = IndependentCaseBank(store.evaluator_dir)
    cases = [CaseSpec(input_text, expected) for input_text, expected in pairs]
    bank.save(name, cases, author=author, origin=origin)
    return cases


@pytest.fixture
def store(tmp_path):
    return SkillStore(tmp_path / "skills")


# --------------------------------------------------------------------------- #
# Case bank provenance
# --------------------------------------------------------------------------- #


def test_bank_requires_author_and_human_origin(store):
    bank = IndependentCaseBank(store.evaluator_dir)
    with pytest.raises(CaseBankError):
        bank.save("upper", [CaseSpec("a", "A")], author="")
    with pytest.raises(CaseBankError):
        bank.save("upper", [CaseSpec("a", "A")], author="gen", origin="generator")
    with pytest.raises(CaseBankError):
        bank.save("upper", [], author="evaluator")


def test_generator_origin_bank_is_refused_even_if_written_manually(store):
    directory = store.evaluator_dir / "upper"
    directory.mkdir(parents=True)
    (directory / "cases.jsonl").write_text(
        json.dumps({"input": "a", "expected": "A"}) + "\n", encoding="utf-8"
    )
    (directory / "manifest.json").write_text(
        json.dumps({"origin": "generator", "author": "the model"}), encoding="utf-8"
    )
    report = SkillEvaluator(store).evaluate(
        make_proposal(), store.root / "missing"
    )
    assert report.passed is False
    assert "generated" in report.reason or "generator" in report.reason


def test_case_digest_is_stable():
    case = CaseSpec("hello\n", "HELLO\n")
    assert case_digest(case) == case_digest(CaseSpec("hello\n", "HELLO\n"))
    assert case_digest(case) != case_digest(CaseSpec("hello", "HELLO\n"))


# --------------------------------------------------------------------------- #
# The gate
# --------------------------------------------------------------------------- #


def test_missing_bank_blocks_promotion(store, tmp_path):
    target = materialize(tmp_path, make_proposal())
    report = SkillEvaluator(store).evaluate(make_proposal(), target)
    assert report.passed is False
    assert "no evaluator-owned case bank" in report.reason
    assert "pirl cases add" in report.reason


def test_too_small_bank_blocks_promotion(store, tmp_path):
    seed_bank(store, "upper", [("a\n", "A\n"), ("b\n", "B\n")])
    target = materialize(tmp_path, make_proposal())
    report = SkillEvaluator(store).evaluate(make_proposal(), target)
    assert report.passed is False
    assert "at least 5" in report.reason


def test_bank_shared_with_generated_examples_blocks_promotion(store, tmp_path):
    proposal = make_proposal(tests=[CaseSpec("hello\n", "HELLO\n")])
    pairs = [("hello\n", "HELLO\n")] + [(f"w{i}\n", f"W{i}\n") for i in range(4)]
    seed_bank(store, "upper", pairs)
    target = materialize(tmp_path, proposal)
    report = SkillEvaluator(store).evaluate(proposal, target)
    assert report.passed is False
    assert "shares 1 input" in report.reason


def test_one_shared_input_is_excluded_but_a_large_bank_still_passes(store, tmp_path):
    # 6 cases, one collides with a proposal example: 5 independent remain.
    pairs = [("hello\n", "HELLO\n")] + [(f"w{i}\n", f"W{i}\n") for i in range(5)]
    seed_bank(store, "upper", pairs)
    proposal = make_proposal(tests=[CaseSpec("hello\n", "HELLO\n")])
    target = materialize(tmp_path, proposal)

    report = SkillEvaluator(store).evaluate(proposal, target)

    assert report.passed is True
    assert report.shared_inputs == 1
    assert report.independent_cases == 5


def test_bank_of_five_passes_and_reports_digest(store, tmp_path):
    pairs = [("a\n", "A\n"), ("b\n", "B\n"), ("c\n", "C\n"), ("d\n", "D\n"), ("e\n", "E\n")]
    seed_bank(store, "upper", pairs)
    proposal = make_proposal()
    target = materialize(tmp_path, proposal)
    report = SkillEvaluator(store).evaluate(proposal, target)
    assert report.passed is True
    assert report.reason == ""
    assert report.bank_size == 5
    assert len(report.digest) == 64
    assert all(case.passed for case in report.cases)


def test_wrong_behaviour_fails_independent_cases(store, tmp_path):
    seed_bank(
        store,
        "upper",
        [(f"w{i}\n", f"W{i}\n") for i in range(5)],
    )
    proposal = make_proposal(script="#!/usr/bin/env python3\nprint('WRONG')\n")
    target = materialize(tmp_path, proposal)
    report = SkillEvaluator(store).evaluate(proposal, target)
    assert report.passed is False
    assert "independent tests failed" in report.reason


def test_dangerous_skill_is_blocked_before_cases_run(store, tmp_path):
    seed_bank(store, "upper", [(f"w{i}\n", f"W{i}\n") for i in range(5)])
    proposal = make_proposal(
        script="#!/usr/bin/env python3\nimport os\nos.system('rm -rf /')\n"
    )
    target = materialize(tmp_path, proposal)
    report = SkillEvaluator(store).evaluate(proposal, target)
    assert report.passed is False
    assert "unsafe skill content" in report.reason
    assert report.audit is not None and report.audit.blocked


# --------------------------------------------------------------------------- #
# Regression against the pinned previous version
# --------------------------------------------------------------------------- #


def _activate_v1(store, tmp_path):
    pairs = [(f"old{i}\n", f"OLD{i}\n") for i in range(5)]
    cases = seed_bank(store, "upper", pairs)
    proposal = make_proposal(
        tests=[CaseSpec("seed\n", "SEED\n"), CaseSpec("x\n", "X\n"), CaseSpec("y\n", "Y\n")]
    )
    draft = materialize(tmp_path, proposal, "v1")
    record = store.promote_to_candidate(proposal, draft, cases=cases)
    activated = store.activate("upper", reviewer="human", reason="baseline")
    assert record.version == 1 and activated.version == 1
    assert store.baseline_cases("upper")[0] == 1
    return pairs


def test_regression_against_pinned_version_blocks_promotion(store, tmp_path):
    old_pairs = _activate_v1(store, tmp_path)

    # The evaluator rewrites the bank for the new candidate.
    new_pairs = [(f"new{i}\n", f"NEW{i}\n") for i in range(5)]
    seed_bank(store, "upper", new_pairs)
    mapping = {key.strip(): value for key, value in new_pairs}
    script = MAP_SCRIPT.replace("{X}", repr(mapping))
    proposal = make_proposal(
        script=script,
        tests=[CaseSpec(f"p{i}\n", f"P{i}\n") for i in range(3)],
    )
    target = materialize(tmp_path, proposal, "v2")

    report = SkillEvaluator(store).evaluate(proposal, target)

    assert report.passed is False
    assert "regression" in report.reason
    assert report.baseline_version == 1
    assert report.baseline_cases == 5
    failed = [case for case in report.regressions if not case.passed]
    assert len(failed) == 5
    assert {case.expected for case in failed} == {expected for _, expected in old_pairs}


def test_candidate_that_keeps_baseline_passes(store, tmp_path):
    _activate_v1(store, tmp_path)
    # A correct uppercase implementation keeps passing the old cases.
    new_pairs = [(f"new{i}\n", f"NEW{i}\n") for i in range(5)]
    seed_bank(store, "upper", new_pairs)
    proposal = make_proposal(
        tests=[CaseSpec(f"p{i}\n", f"P{i}\n") for i in range(3)],
    )
    target = materialize(tmp_path, proposal, "v2")

    report = SkillEvaluator(store).evaluate(proposal, target)

    assert report.passed is True
    assert report.baseline_version == 1
    assert report.baseline_cases == 5


def test_store_baseline_cases_only_exist_for_candidates_revising_a_pin(store, tmp_path):
    assert store.baseline_cases("nope") == (0, ())
    _activate_v1(store, tmp_path)
    proposal = make_proposal(
        tests=[CaseSpec(f"p{i}\n", f"P{i}\n") for i in range(3)]
    )
    draft = materialize(tmp_path, proposal, "v2")
    record = store.promote_to_candidate(proposal, draft, cases=())
    assert record.status == STATUS_CANDIDATE
    assert record.previous_version == 1
    assert store.get("upper").status == STATUS_CANDIDATE
    assert store.get("upper").version == 2
    version, cases = store.baseline_cases("upper")
    assert version == 1 and len(cases) == 5


def test_summary_marks_active_record(store, tmp_path):
    _activate_v1(store, tmp_path)
    assert store.get("upper").status == STATUS_ACTIVE
