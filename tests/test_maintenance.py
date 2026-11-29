"""Maintenance paths: schema migration, summary continuity, memory, object GC."""

import json

import pytest

from pirl.agent import Agent
from pirl.context import ContextManager
from pirl.llm import Completion
from pirl.objects import collect_garbage
from pirl.plugins.memory import read_memory, write_memory
from pirl.session import SessionError, SessionManager
from pirl.tools import ToolRegistry, builtin_tools


def _msg(role, content):
    return {"role": role, "content": content}


def _write_lines(path, entries):
    path.write_text(
        "\n".join(json.dumps(entry, ensure_ascii=False) for entry in entries) + "\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Version validation / migration
# ---------------------------------------------------------------------------


def test_newer_session_version_is_refused(tmp_path):
    path = tmp_path / "future.jsonl"
    _write_lines(path, [{
        "type": "session", "version": 999, "id": "x", "cwd": str(tmp_path),
    }])

    with pytest.raises(SessionError):
        SessionManager.open(path)


def test_v1_linear_session_is_migrated_deterministically(tmp_path):
    path = tmp_path / "v1.jsonl"
    _write_lines(path, [
        {"type": "session", "id": "old", "cwd": str(tmp_path), "model": "m"},
        {"type": "message", "message": _msg("system", "sys"), "timestamp": "t1"},
        {"type": "message", "message": _msg("user", "hi"), "timestamp": "t2"},
    ])

    migrated = SessionManager.open(path)

    assert migrated.version == 3
    assert migrated.entries[0]["version"] == 3
    assert migrated.build_context() == [_msg("system", "sys"), _msg("user", "hi")]
    assert migrated.entries[1]["parentId"] is None
    assert migrated.entries[2]["parentId"] == migrated.entries[1]["id"]
    assert migrated.entries[-1]["type"] == "migration"
    assert migrated.entries[-1]["fromVersion"] == 1
    assert migrated.replay()["ok"] is True

    ids = [entry["id"] for entry in migrated.entries]
    reopened = SessionManager.open(path)
    assert [entry["id"] for entry in reopened.entries] == ids
    assert sum(entry["type"] == "migration" for entry in reopened.entries) == 1


def test_v2_tree_session_gets_only_a_version_marker(tmp_path):
    path = tmp_path / "v2.jsonl"
    _write_lines(path, [
        {"type": "session", "version": 2, "id": "x", "cwd": str(tmp_path)},
        {"type": "message", "id": "a", "parentId": None,
         "message": _msg("system", "sys"), "timestamp": "t1"},
        {"type": "message", "id": "b", "parentId": "a",
         "message": _msg("user", "hi"), "timestamp": "t2"},
    ])

    migrated = SessionManager.open(path)

    assert [entry["id"] for entry in migrated.entries[1:3]] == ["a", "b"]
    assert migrated.entries[-1]["type"] == "migration"
    assert migrated.entries[-1]["fromVersion"] == 2


# ---------------------------------------------------------------------------
# Summary continuity across a resume
# ---------------------------------------------------------------------------


def _grow(session, prefix, count=4):
    for index in range(count):
        session.append_message(_msg("assistant", f"{prefix} {index} " + "x" * 600))
        session.append_message(_msg("assistant", "continue"))


def test_previous_summary_is_reused_after_a_resume(tmp_path):
    session = SessionManager.create(tmp_path / "s.jsonl", cwd=str(tmp_path))
    session.append_message(_msg("system", "sys"))
    session.append_message(_msg("user", "task"))
    _grow(session, "first")

    prompts = []

    def first_summary(text):
        prompts.append(text)
        return "FIRST SUMMARY"

    first = ContextManager(first_summary, budget=200, keep_recent=2)
    view = first.prepare_view(session.build_context(), "task")
    assert view.compaction is not None
    owners = session.message_owners()
    session.append_compaction(
        view.compaction.summary, owners[view.compaction.first_kept_index],
        kind=view.compaction.kind,
        summarized_entry_ids=owners[:view.compaction.first_kept_index],
    )
    assert session.latest_compaction()["summary"] == "FIRST SUMMARY"
    assert session.latest_compaction()["summarizedEntryIds"]

    # A resume builds a brand-new ContextManager, so only the journal carries
    # the previous summary.
    _grow(session, "second")
    resumed = ContextManager(
        lambda text: prompts.append(text) or "SECOND SUMMARY",
        budget=200,
        keep_recent=2,
    )
    previous = session.latest_compaction()["summary"]
    second = resumed.prepare_view(
        session.build_context(), "task", previous_summary=previous
    )

    assert second.compaction is not None
    assert second.compaction.previous_summary_used is True
    assert "<previous-summary>" in prompts[-1]
    assert "FIRST SUMMARY" in prompts[-1]


# ---------------------------------------------------------------------------
# Memory file hardening
# ---------------------------------------------------------------------------


def test_memory_write_is_atomic_and_redacted(tmp_path):
    write_memory(tmp_path, "success", "finished with api_key=sk-live-123456")

    text = read_memory(tmp_path)
    assert "sk-live-123456" not in text
    assert "[REDACTED]" in text
    assert text.startswith("outcome: success")
    assert not list((tmp_path / ".pirl").glob("*.tmp"))


# ---------------------------------------------------------------------------
# Object store: offload events + GC
# ---------------------------------------------------------------------------


def test_offload_decisions_are_recorded_once(tmp_path):
    events = []
    objects = tmp_path / ".pirl" / "objects"
    manager = ContextManager(
        lambda _: "S", None, object_dir=objects, max_inline_chars=256,
        on_offload=lambda digest, source, chars: events.append((digest, source, chars)),
    )
    messages = [_msg("system", "s"), _msg("user", "task")]
    messages += [
        {"role": "assistant", "tool_calls": [{
            "id": "c1", "type": "function",
            "function": {"name": "read_file", "arguments": json.dumps({"path": "a.py"})},
        }]},
        {"role": "tool", "tool_call_id": "c1", "content": "x" * 500},
    ]

    manager.prepare(messages, "task")
    manager.prepare(messages, "task")

    assert len(events) == 1
    digest, source, chars = events[0]
    assert source == "read_file"
    assert chars == 500
    assert (objects / f"{digest}.txt").exists()

    session = SessionManager.create(tmp_path / "s.jsonl", cwd=str(tmp_path))
    entry = session.append_offload(digest, chars, source)
    assert entry["object"] == f"sha256:{digest}"
    assert session.replay()["ok"] is True


def test_object_gc_keeps_referenced_blobs_and_dry_runs(tmp_path):
    objects = tmp_path / ".pirl" / "objects"
    objects.mkdir(parents=True)
    live_hash = "a" * 64
    dead_hash = "b" * 64
    live = objects / f"{live_hash}.txt"
    dead = objects / f"{dead_hash}.txt"
    live.write_text("live", encoding="utf-8")
    dead.write_text("dead", encoding="utf-8")

    sessions = tmp_path / ".pirl" / "sessions"
    session = SessionManager.create(sessions / "s.jsonl", cwd=str(tmp_path))
    session.append_message(
        _msg("tool", f"[COMPRESSED] {{\"object\": \"sha256:{live_hash}\"}}")
    )

    dry = collect_garbage(tmp_path)
    assert dry == {
        "objects": 2, "referenced": 1, "orphans": 1,
        "removed": 0, "orphanBytes": 4, "apply": False,
    }
    assert live.exists() and dead.exists()

    applied = collect_garbage(tmp_path, apply=True)
    assert applied["removed"] == 1
    assert live.exists()
    assert not dead.exists()


def test_agent_binds_the_offload_sink_to_the_journal(tmp_path):
    class _Client:
        model = "m"
        base_url = "https://example.test"

        def complete(self, messages, tools=None):
            return Completion("done", [])

    session = SessionManager(tmp_path / "s.jsonl", cwd=str(tmp_path))
    agent = Agent(
        _Client(),
        tools=ToolRegistry(tmp_path, builtin_tools()),
        session=session,
        context_budget=1000,
    )
    agent._bind_offload_sink(session)
    agent.context_manager._store("z" * 20, "test")

    offloads = [entry for entry in session.entries if entry["type"] == "offload"]
    assert len(offloads) == 1
    assert offloads[0]["chars"] == 20
    assert offloads[0]["source"] == "test"
