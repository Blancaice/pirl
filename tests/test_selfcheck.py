"""The harness self-check suite must stay green (it is CI, not a benchmark)."""

from eval.selfcheck import CHECKS, run_checks


def test_harness_selfcheck_suite_passes():
    results = run_checks()
    assert len(results) == len(CHECKS)
    failed = [result for result in results if not result.passed]
    assert not failed, "\n".join(f"{r.name}: {r.detail}" for r in failed)
