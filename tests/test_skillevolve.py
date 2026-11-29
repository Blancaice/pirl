"""The self-evolution gate benchmark must stay green."""

from eval.skillevolve import build_cases, run_skill_checks, summarize


def test_evolution_gate_benchmark_passes():
    outcomes = run_skill_checks()
    assert len(outcomes) == len(build_cases())
    summary = summarize(outcomes)
    failed = [o for o in outcomes if not o.passed]
    assert not failed, "\n".join(f"{o.name}: {o.detail}" for o in failed)
    assert summary["false_accept"] == 0
    assert summary["good_rejected"] == 0
