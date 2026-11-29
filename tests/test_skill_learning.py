from pirl.proposal import ToolCall
from pirl.plugins.skill_learning import (
    FailureCandidateStore,
    SkillLearningPlugin,
    classify_failure,
)


def test_candidate_requires_repeated_verifier_backed_failures(tmp_path):
    calls = []
    store = FailureCandidateStore(tmp_path / "failure-candidates.json")
    plugin = SkillLearningPlugin(
        store, lambda trace, message: calls.append((trace, message)) or "proposal",
        threshold=3,
    )
    kwargs = dict(trace=[ToolCall("pytest", "{}")], outcome="failure",
                  message="assertion failed", verification_failed=True)
    plugin.on_run_end(**kwargs, run_id="run-1")
    assert calls == []
    plugin.on_run_end(**kwargs, run_id="run-2")
    assert calls == []

    # A new plugin instance proves the count is persisted across processes/runs.
    plugin = SkillLearningPlugin(store, lambda trace, message: calls.append((trace, message)) or "proposal", threshold=3)
    plugin.on_run_end(**kwargs, run_id="run-3")
    assert len(calls) == 1


def test_candidate_store_deduplicates_same_run(tmp_path):
    store = FailureCandidateStore(tmp_path / "candidates.json")
    assert store.record("sig", "failure", "same-run") == 1
    assert store.record("sig", "failure", "same-run") == 1


def test_transient_failures_are_excluded(tmp_path):
    plugin = SkillLearningPlugin(
        FailureCandidateStore(tmp_path / "candidates.json"),
        lambda trace, message: (_ for _ in ()).throw(AssertionError("must not generate")),
        threshold=2,
    )
    for reason, category in [
        ("connection reset", "infra"),
        ("invalid api key", "auth"),
        ("request timed out", "timeout"),
        ("cancelled", "cancel"),
    ]:
        assert classify_failure(reason) == category
        plugin.on_run_end(trace=[], outcome="failure", message=reason,
                          verification_failed=True, run_id=reason)
    assert not (tmp_path / "candidates.json").exists()


def test_non_verifier_failure_is_not_a_learning_candidate(tmp_path):
    plugin = SkillLearningPlugin(
        FailureCandidateStore(tmp_path / "candidates.json"),
        lambda trace, message: "unexpected",
    )
    plugin.on_run_end(trace=[], outcome="failure", message="agent failed",
                      verification_failed=False, run_id="r1")
    assert not (tmp_path / "candidates.json").exists()


def test_repeated_identical_operation_triggers_on_first_failed_run(tmp_path):
    calls = []
    plugin = SkillLearningPlugin(
        FailureCandidateStore(tmp_path / "candidates.json"),
        lambda trace, message: calls.append((trace, message)) or "proposal",
        threshold=3,
    )
    trace = [ToolCall("bash", '{"command":"pytest -q"}') for _ in range(3)]
    plugin.on_run_end(
        trace=trace,
        outcome="failure",
        message="verification failed",
        verification_failed=True,
        run_id="run-1",
    )
    assert len(calls) == 1


def test_failure_signature_accumulates_the_same_stuck_pattern(tmp_path):
    """Runs that differ only before the ending must share one signature.

    Hashing the whole trace was the bug: runs of the same stuck task never
    matched, so the threshold could not be reached. The trailing commands differ
    in arguments, so this cannot be satisfied by the repeated-operation fast path.
    """
    calls = []
    plugin = SkillLearningPlugin(
        FailureCandidateStore(tmp_path / "candidates.json"),
        lambda trace, message: calls.append(message) or "proposal",
        threshold=3,
    )
    tail = [
        ToolCall("bash", '{"command":"pytest -q"}'),
        ToolCall("bash", '{"command":"pytest -k a"}'),
        ToolCall("bash", '{"command":"pytest -k b"}'),
    ]
    traces = [
        [ToolCall("list_files", "{}"), ToolCall("read_file", "{}"), *tail],
        [ToolCall("read_file", "{}"), ToolCall("apply_patch", "{}"), *tail],
        list(tail),
    ]
    for index, trace in enumerate(traces, 1):
        plugin.on_run_end(
            trace=trace,
            outcome="failure",
            message="no new evidence",
            verification_failed=True,
            run_id=f"run-{index}",
        )
        expected = 1 if index == 3 else 0
        assert len(calls) == expected, f"run {index}: generated {len(calls)} times"


def test_guard_messages_share_one_failure_class(tmp_path):
    """Every guard says "stuck"; swapping guards must not reset the count."""
    calls = []
    plugin = SkillLearningPlugin(
        FailureCandidateStore(tmp_path / "candidates.json"),
        lambda trace, message: calls.append(message) or "proposal",
        threshold=3,
    )
    tail = [
        ToolCall("bash", '{"command":"pytest -q"}'),
        ToolCall("bash", '{"command":"pytest -k a"}'),
        ToolCall("bash", '{"command":"pytest -k b"}'),
    ]
    messages = ["max steps exceeded", "no new evidence", "repeated tool call detected"]
    for index, message in enumerate(messages, 1):
        plugin.on_run_end(
            trace=list(tail),
            outcome="failure",
            message=message,
            verification_failed=True,
            run_id=f"run-{index}",
        )
        expected = 1 if index == 3 else 0
        assert len(calls) == expected, f"run {index} ({message}): {len(calls)} calls"


def test_failure_signature_ignores_the_unstable_trace_tail(tmp_path):
    """Same stuck class must match even when the trace tail differs."""
    calls = []
    plugin = SkillLearningPlugin(
        FailureCandidateStore(tmp_path / "candidates.json"),
        lambda trace, message: calls.append(message) or "proposal",
        threshold=2,
    )
    bash = ToolCall("bash", '{"command":"pytest -q"}')
    plugin.on_run_end(
        trace=[ToolCall("read_file", "{}"), bash, bash],
        outcome="failure",
        message="max steps exceeded",
        verification_failed=True,
        run_id="r1",
    )
    assert calls == [], "one failure is below the threshold"
    plugin.on_run_end(
        trace=[ToolCall("read_file", "{}"), ToolCall("write_file", "{}"), bash],
        outcome="failure",
        message="no new evidence",
        verification_failed=True,
        run_id="r2",
    )
    assert calls == ["no new evidence"], "both runs are the same 'stuck' class"


def test_failure_signature_separates_distinct_task_failures(tmp_path):
    calls = []
    plugin = SkillLearningPlugin(
        FailureCandidateStore(tmp_path / "candidates.json"),
        lambda trace, message: calls.append(message) or "proposal",
        threshold=2,
    )
    for index, message in enumerate(["assertion failed", "import error"], 1):
        plugin.on_run_end(
            trace=[],
            outcome="failure",
            message=message,
            verification_failed=True,
            run_id=f"r{index}",
        )
    assert calls == [], "distinct task failures must not share a signature"
