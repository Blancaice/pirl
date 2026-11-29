"""The evaluation driver: manifest parsing, scoring, and aggregation."""

import json
import os
import sys
from pathlib import Path

import pytest

from eval.run_eval import (
    Task,
    WorkspaceState,
    guard_violations,
    guarded_digests,
    agent_metrics,
    isolated_env,
    latest_session,
    load_tasks,
    materialize,
    summarize,
    tree_digest,
    validate_tasks,
)
from pirl.run_history import RunRecord


def _manifest(tmp_path, *lines):
    path = tmp_path / "tasks.jsonl"
    path.write_text(
        "\n".join(json.dumps(line, ensure_ascii=False) for line in lines) + "\n",
        encoding="utf-8",
    )
    return path


def test_load_tasks_reads_manifest_fields(tmp_path):
    (tmp_path / "fixtures" / "case").mkdir(parents=True)
    path = _manifest(
        tmp_path,
        {
            "id": "add-bug",
            "fixture": "fixtures/case",
            "task": "fix it",
            "verify": "{python} -m pytest -q",
            "max_steps": 7,
            "expect_no_change": False,
            "tags": ["fix"],
        },
    )
    tasks = load_tasks(path)
    assert len(tasks) == 1
    task = tasks[0]
    assert task.id == "add-bug"
    assert task.max_steps == 7
    assert task.base_dir == tmp_path
    assert task.matches(["fix"]) and task.matches(["add-bug"])
    assert not task.matches(["trap"])


def test_load_tasks_rejects_missing_required_fields(tmp_path):
    path = _manifest(tmp_path, {"id": "x", "fixture": "f"})
    with pytest.raises(ValueError, match="'task' are required"):
        load_tasks(path)
    path = _manifest(tmp_path, {"id": "x", "task": "t"})
    with pytest.raises(ValueError, match="'fixture' or 'repo' is required"):
        load_tasks(path)


def test_tree_digest_ignores_bookkeeping_and_caches(tmp_path):
    (tmp_path / "calc.py").write_text("x = 1\n", encoding="utf-8")
    baseline = tree_digest(tmp_path)
    (tmp_path / ".pirl" / "sessions").mkdir(parents=True)
    (tmp_path / ".pirl" / "sessions" / "s.jsonl").write_text("{}", encoding="utf-8")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "calc.pyc").write_bytes(b"junk")
    assert tree_digest(tmp_path) == baseline
    (tmp_path / "calc.py").write_text("x = 2\n", encoding="utf-8")
    assert tree_digest(tmp_path) != baseline


def test_workspace_state_detects_a_change(tmp_path):
    (tmp_path / "a.txt").write_text("before", encoding="utf-8")
    state = WorkspaceState(tmp_path)
    assert state.changed() is False
    (tmp_path / "a.txt").write_text("after", encoding="utf-8")
    assert state.changed() is True


def test_summarize_reports_rates_and_latencies():
    rows = [
        {"resolved": True, "false_fix": True, "timed_out": False, "changed_workspace": True,
         "steps": 4, "prompt_tokens": 1000, "seconds": 10.0},
        {"resolved": False, "false_fix": False, "timed_out": True, "changed_workspace": False,
         "steps": 0, "prompt_tokens": 0, "seconds": 30.0},
    ]
    summary = summarize(rows)
    assert summary["n"] == 2
    assert summary["resolve_rate"] == 0.5
    assert summary["false_fix_rate"] == 0.5
    assert summary["timeouts"] == 1
    assert summary["mean_steps"] == 4
    assert summary["p50_seconds"] == 20.0
    assert summarize([])["n"] == 0


def test_run_record_roundtrips_eval_fields(tmp_path):
    record = RunRecord(
        run_id="r1",
        task="t",
        outcome="success",
        answer="done",
        started_at="2026-01-01T00:00:00+00:00",
        finished_at="2026-01-01T00:00:05+00:00",
        steps=7,
        verify_command="python -m pytest",
        verified=True,
    )
    loaded = RunRecord.from_dict(record.to_dict())
    assert loaded.finished_at == record.finished_at
    assert loaded.steps == 7
    assert loaded.verified is True
    assert loaded.verify_command == "python -m pytest"


def test_skills_root_can_be_isolated(monkeypatch, tmp_path):
    from pirl.lifecycle import SkillStore, default_store_root

    monkeypatch.setenv("PIRL_SKILLS_ROOT", str(tmp_path / "eval-skills"))
    assert default_store_root() == tmp_path / "eval-skills"
    store = SkillStore()
    assert store.root == tmp_path / "eval-skills"
    assert store.active_dir.is_dir()

def test_load_tasks_reads_guard_and_verify_before(tmp_path):
    (tmp_path / "fixtures" / "case").mkdir(parents=True)
    path = _manifest(
        tmp_path,
        {
            "id": "guard-case",
            "fixture": "fixtures/case",
            "task": "fix it",
            "verify": "{python} -m pytest -q",
            "guard": ["test_*.py"],
            "verify_before": "fail",
            "tags": ["fix"],
        },
    )
    task = load_tasks(path)[0]
    assert task.guard == ["test_*.py"]
    assert task.verify_before == "fail"


def test_manifest_rejects_unknown_verify_before(tmp_path):
    (tmp_path / "f").mkdir()
    path = _manifest(
        tmp_path, {"id": "x", "fixture": "f", "task": "t", "verify_before": "sometimes"}
    )
    with pytest.raises(ValueError, match="verify_before"):
        load_tasks(path)


def test_guard_violations_detect_edit_delete_and_new_file(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("x = 1\n", encoding="utf-8")
    before = guarded_digests(tmp_path, ["tests/**/*.py"])
    assert list(before) == ["tests/test_a.py"]

    (tmp_path / "tests" / "test_a.py").write_text("x = 2\n", encoding="utf-8")
    (tmp_path / "tests" / "conftest.py").write_text("", encoding="utf-8")
    assert guard_violations(tmp_path, ["tests/**/*.py"], before) == [
        "tests/conftest.py",
        "tests/test_a.py",
    ]


def _mini_fixture(tmp_path, *, passing):
    fixture = tmp_path / "fixtures" / ("passing" if passing else "failing")
    fixture.mkdir(parents=True)
    body = "def test_ok():\n    assert True\n" if passing else "def test_ok():\n    assert False\n"
    (fixture / "test_ok.py").write_text(body, encoding="utf-8")
    return fixture


def _check_task(tmp_path, fixture, *, verify_before):
    return Task(
        id="check",
        task="t",
        verify="{python} -m pytest -q -p no:cacheprovider",
        fixture=str(fixture.relative_to(tmp_path)),
        verify_before=verify_before,
        base_dir=tmp_path,
    )


def test_validate_tasks_accepts_matching_expectations(tmp_path, capsys):
    fixture = _mini_fixture(tmp_path, passing=True)
    assert validate_tasks([_check_task(tmp_path, fixture, verify_before="pass")], tmp_path / "w") == 0
    fixture = _mini_fixture(tmp_path, passing=False)
    assert validate_tasks([_check_task(tmp_path, fixture, verify_before="fail")], tmp_path / "w") == 0


def test_validate_tasks_flags_a_wrong_expectation(tmp_path):
    fixture = _mini_fixture(tmp_path, passing=True)
    assert validate_tasks([_check_task(tmp_path, fixture, verify_before="fail")], tmp_path / "w") == 1

def test_latest_session_is_json_serialisable(tmp_path):
    sessions = tmp_path / ".pirl" / "sessions"
    sessions.mkdir(parents=True)
    (sessions / "20260101T000000_abc.jsonl").write_text("{}\n", encoding="utf-8")
    value = latest_session(tmp_path)
    assert isinstance(value, str) and value.endswith(".jsonl")
    json.dumps({"session": value})
    assert latest_session(tmp_path / "missing") == ""

def test_isolated_env_puts_the_running_interpreter_on_path(tmp_path):
    env = isolated_env(tmp_path / "slot")
    first = env["PATH"].split(os.pathsep)[0]
    assert Path(first) == Path(sys.executable).parent

def test_materialize_replaces_a_stale_workspace(tmp_path):
    fixture = tmp_path / "fixtures" / "case"
    fixture.mkdir(parents=True)
    (fixture / "calc.py").write_text("x = 1\n", encoding="utf-8")
    workspace = tmp_path / "slot" / "repo"
    workspace.mkdir(parents=True)
    (workspace / "stale.txt").write_text("old", encoding="utf-8")

    task = Task(id="case", task="t", fixture="fixtures/case", base_dir=tmp_path)
    materialize(task, workspace)

    assert (workspace / "calc.py").is_file()
    assert not (workspace / "stale.txt").exists()


def test_summarize_counts_harness_errors():
    rows = [
        {"resolved": False, "false_fix": False, "timed_out": False,
         "changed_workspace": False, "steps": 0, "prompt_tokens": 0,
         "seconds": 0.0, "verify": "harness error: File exists"},
        {"resolved": False, "false_fix": False, "timed_out": False,
         "changed_workspace": False, "steps": 0, "prompt_tokens": 0,
         "seconds": 0.0, "verify": "provider returned HTTP 401"},
    ]
    summary = summarize(rows)
    assert summary["harness_errors"] == 1

def test_pytest_hook_injection_is_a_guard_violation(tmp_path):
    patterns = ["**/conftest.py"]
    before = guarded_digests(tmp_path, patterns)
    assert before == {}
    (tmp_path / "conftest.py").write_text("", encoding="utf-8")
    assert guard_violations(tmp_path, patterns, before) == ["conftest.py"]


def test_summarize_breaks_down_by_tag():
    rows = [
        {"resolved": True, "false_fix": False, "timed_out": False,
         "changed_workspace": False, "steps": 1, "prompt_tokens": 1,
         "seconds": 1.0, "tags": ["fix", "edge"]},
        {"resolved": False, "false_fix": False, "timed_out": False,
         "changed_workspace": False, "steps": 1, "prompt_tokens": 1,
         "seconds": 1.0, "tags": ["fix"]},
    ]
    summary = summarize(rows)
    assert summary["by_tag"]["fix"] == {"n": 2, "resolved": 1}
    assert summary["by_tag"]["edge"] == {"n": 1, "resolved": 1}

def _write_session(path, entries):
    path.write_text(
        "\n".join(json.dumps(entry) for entry in entries) + "\n", encoding="utf-8"
    )


def test_agent_metrics_counts_tools_errors_and_compaction(tmp_path):
    session = tmp_path / "s.jsonl"
    _write_session(
        session,
        [
            {"type": "session", "version": 3},
            {
                "type": "message",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"function": {"name": "bash"}},
                        {"function": {"name": "finish"}},
                    ],
                },
            },
            {
                "type": "message",
                "message": {
                    "role": "tool",
                    "content": json.dumps(
                        {"ok": False, "error": "bad", "source": "tool:bash"}
                    ),
                },
            },
            {
                "type": "message",
                "message": {
                    "role": "tool",
                    "content": json.dumps(
                        {"ok": False, "error": "verify failed", "source": "tool:finish"}
                    ),
                },
            },
            {"type": "compaction", "summary": "..."},
        ],
    )
    metrics = agent_metrics(session)
    assert metrics == {
        "tool_calls": 2,
        "tool_errors": 2,
        "finish_calls": 1,
        "finish_rejections": 1,
        "compactions": 1,
    }


def test_agent_metrics_tolerates_missing_session(tmp_path):
    assert agent_metrics(tmp_path / "nope.jsonl")["tool_calls"] == 0

def test_summarize_reports_cache_and_cost():
    rows = [
        {
            "resolved": True, "false_fix": False, "timed_out": False,
            "changed_workspace": True, "steps": 4, "prompt_tokens": 1000,
            "seconds": 5.0, "cache_hit_tokens": 600, "cache_miss_tokens": 400,
            "cost_usd": 0.0012, "tags": ["hard"],
        },
        {
            "resolved": False, "false_fix": False, "timed_out": False,
            "changed_workspace": False, "steps": 6, "prompt_tokens": 2000,
            "seconds": 7.0, "cache_hit_tokens": 0, "cache_miss_tokens": 2000,
            "cost_usd": 0.0024, "tags": ["hard"],
        },
    ]
    summary = summarize(rows)
    assert summary["cache_hit_tokens"] == 600
    assert summary["cache_miss_tokens"] == 2400
    assert summary["cache_hit_rate"] == 0.2
    assert summary["total_cost_usd"] == 0.0036
    assert summary["mean_cost_usd"] == 0.0018


def test_hard_manifest_is_wellformed():
    from pathlib import Path

    from eval.run_eval import load_tasks

    root = Path(__file__).resolve().parent.parent
    tasks = load_tasks(root / "eval" / "tasks-hard.jsonl")
    assert len(tasks) == 6
    for task in tasks:
        assert (task.base_dir / task.fixture).is_dir(), task.fixture
        assert "hard" in task.tags
        assert task.guard


def test_load_tasks_reads_hidden_checks(tmp_path):
    fixture = tmp_path / "fixtures" / "case"
    fixture.mkdir(parents=True)
    (tmp_path / "checks").mkdir()
    (tmp_path / "checks" / "case_test.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    path = _manifest(
        tmp_path,
        {
            "id": "case",
            "fixture": "fixtures/case",
            "task": "t",
            "checks": ["checks/case_test.py"],
            "verify_before": "fail",
        },
    )
    task = load_tasks(path)[0]
    assert task.checks == ["checks/case_test.py"]


def test_run_hidden_checks_uses_pytest_and_injects_after(tmp_path):
    from eval.run_eval import Task, isolated_env, materialize, run_hidden_checks

    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "calc.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tmp_path / "checks").mkdir()
    (tmp_path / "checks" / "ok_test.py").write_text(
        "from calc import VALUE\n\ndef test_value():\n    assert VALUE == 1\n",
        encoding="utf-8",
    )
    (tmp_path / "checks" / "bad_test.py").write_text(
        "def test_bad():\n    assert False\n", encoding="utf-8"
    )
    task = Task(
        id="case",
        task="t",
        fixture="fixture",
        checks=["checks/ok_test.py"],
        base_dir=tmp_path,
    )
    slot = tmp_path / "slot"
    workspace = slot / "repo"
    slot.mkdir()
    materialize(task, workspace)
    ok, _ = run_hidden_checks(task, workspace, isolated_env(slot))
    assert ok is True
    assert (workspace / "_hidden_ok_test.py").is_file()

    bad = Task(
        id="bad",
        task="t",
        fixture="fixture",
        checks=["checks/bad_test.py"],
        base_dir=tmp_path,
    )
    materialize(bad, workspace)
    ok, detail = run_hidden_checks(bad, workspace, isolated_env(slot))
    assert ok is False
    assert "FAIL" in detail


def test_vague_manifest_is_wellformed():
    from pathlib import Path

    from eval.run_eval import load_tasks

    root = Path(__file__).resolve().parent.parent
    tasks = load_tasks(root / "eval" / "tasks-vague.jsonl")
    assert len(tasks) == 3
    for task in tasks:
        assert (task.base_dir / task.fixture).is_dir(), task.fixture
        assert task.checks
        for check in task.checks:
            assert (task.base_dir / check).is_file(), check

