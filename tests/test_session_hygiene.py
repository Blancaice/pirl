"""Journal hygiene: crash repair, chain semantics, forks, and audit hashes."""

import json

import pytest

from pirl.agent import Agent
from pirl.context import ContextManager
from pirl.llm import Completion
from pirl.session import (
    SessionError,
    SessionManager,
    SessionStore,
    stable_hash,
)
from pirl.tools import ToolRegistry, builtin_tools


def _msg(role, content):
    return {"role": role, "content": content}


def _exchange(call_id, name, args, content):
    return [
        {
            "role": "assistant",
            "tool_calls": [{
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }],
        },
        {"role": "tool", "tool_call_id": call_id, "content": content},
    ]


# ---------------------------------------------------------------------------
# Torn tail vs real corruption
# ---------------------------------------------------------------------------


def test_torn_tail_is_dropped_and_recorded_as_interrupted(tmp_path):
    path = tmp_path / "s.jsonl"
    session = SessionManager.create(path, cwd=str(tmp_path))
    session.append_message(_msg("system", "sys"))
    session.append_message(_msg("user", "hi"))
    committed = path.read_bytes()
    path.write_bytes(committed + b'{"id":"torn","parentId":"x","type":"mess')

    reopened = SessionManager.open(path)

    assert reopened.build_context()[-1] == _msg("user", "hi")
    assert reopened.entries[-1]["type"] == "interrupted"
    assert reopened.entries[-1]["droppedBytes"] > 0
    assert reopened.entries[-1]["parentId"] == reopened.entries[-2]["id"]
    assert b'"torn"' not in path.read_bytes()
    assert reopened.replay()["ok"] is True


def test_mid_file_corruption_is_still_fatal(tmp_path):
    path = tmp_path / "s.jsonl"
    session = SessionManager.create(path, cwd=str(tmp_path))
    session.append_message(_msg("system", "sys"))
    session.append_message(_msg("user", "hi"))
    session.append_message(_msg("assistant", "ok"))
    lines = path.read_text(encoding="utf-8").splitlines()
    lines[1] = "{not json"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    with pytest.raises(SessionError):
        SessionManager.open(path)


def test_valid_final_line_without_newline_is_normalized(tmp_path):
    session = SessionManager.create(tmp_path / "s.jsonl", cwd=str(tmp_path))
    session.append_message(_msg("system", "sys"))
    path = tmp_path / "s.jsonl"
    path.write_bytes(path.read_bytes().rstrip(b"\n"))

    reopened = SessionManager.open(path)
    reopened.append_message(_msg("user", "after"))

    assert len(SessionStore(path).load()) == 3


# ---------------------------------------------------------------------------
# Chain semantics: read history, write at the head, fork to rewind
# ---------------------------------------------------------------------------


def test_ancestry_is_read_only_and_rejects_unknown_ids(tmp_path):
    session = SessionManager.create(tmp_path / "s.jsonl", cwd=str(tmp_path))
    first = session.append_message(_msg("system", "sys"))
    second = session.append_message(_msg("user", "task"))

    assert session.ancestry(first["id"])[-1]["id"] == first["id"]
    with pytest.raises(SessionError):
        session.ancestry("does-not-exist")

    third = session.append_message(_msg("assistant", "done"))
    assert third["parentId"] == second["id"]
    assert session.head_id == third["id"]
    assert session.head_id == third["id"]


def test_fork_copies_the_prefix_into_an_independent_chain(tmp_path):
    source = SessionManager.create(tmp_path / "a.jsonl", cwd=str(tmp_path))
    system = source.append_message(_msg("system", "sys"))
    user = source.append_message(_msg("user", "task"))
    assistant = source.append_message(_msg("assistant", "first answer"))
    tail = source.append_message(_msg("user", "second task"))

    forked = source.fork(tmp_path / "b.jsonl", assistant["id"])

    assert forked.session_id != source.session_id
    assert forked.entries[0]["parentSession"] == str(source.store.path)
    assert [e["id"] for e in forked.entries[1:]] == [
        system["id"], user["id"], assistant["id"],
    ]
    assert forked.build_context()[-1] == _msg("assistant", "first answer")

    continued = forked.append_message(_msg("user", "branch task"))
    assert continued["parentId"] == assistant["id"]
    assert forked.build_context()[-1] == _msg("user", "branch task")

    # The source timeline is untouched and still ends at its own head.
    assert source.head_id == tail["id"]
    assert source.build_context()[-1] == _msg("user", "second task")


def test_fork_refuses_to_overwrite_or_use_unknown_entries(tmp_path):
    source = SessionManager.create(tmp_path / "a.jsonl", cwd=str(tmp_path))
    source.append_message(_msg("system", "sys"))
    target = tmp_path / "b.jsonl"
    target.write_text("occupied\n", encoding="utf-8")

    with pytest.raises(SessionError):
        source.fork(target)
    with pytest.raises(SessionError):
        source.fork(tmp_path / "c.jsonl", "missing")


# ---------------------------------------------------------------------------
# Audit hashes bind the bytes that were actually stored
# ---------------------------------------------------------------------------


def test_model_request_hashes_the_redacted_copy_it_stores(tmp_path):
    path = tmp_path / "s.jsonl"
    session = SessionManager.create(path, cwd=str(tmp_path))
    wire = [_msg("user", "use api_key=sk-live-123456")]
    entry = session.append_model_request(1, stable_hash(wire), "tools", wire)

    assert entry["requestHash"] != entry["storedHash"]
    assert entry["redacted"] is True
    assert entry["storedHash"] == stable_hash(entry["messages"])
    assert "[REDACTED]" in entry["messages"][0]["content"]

    report = SessionManager.open(path).replay()
    assert report["ok"] is True
    assert report["redactedRequests"] == 1


def test_clean_model_request_is_marked_unredacted(tmp_path):
    session = SessionManager.create(tmp_path / "s.jsonl", cwd=str(tmp_path))
    wire = [_msg("user", "plain task")]
    entry = session.append_model_request(1, stable_hash(wire), "tools", wire)

    assert entry["redacted"] is False
    assert entry["storedHash"] == entry["requestHash"]


# ---------------------------------------------------------------------------
# Projection settings are frozen, so rendering cannot drift with config
# ---------------------------------------------------------------------------


def test_projection_settings_are_recorded_once(tmp_path):
    session = SessionManager.create(tmp_path / "s.jsonl", cwd=str(tmp_path))
    assert session.projection_settings() is None

    session.append_projection({"maxInlineChars": 1000, "dedupe": False, "keepRecent": 6})
    session.append_projection({"maxInlineChars": 9999, "dedupe": True, "keepRecent": 1})

    settings = session.projection_settings()
    assert settings["maxInlineChars"] == 1000
    assert settings["dedupe"] is False


def test_recorded_settings_override_live_config_for_rendering(tmp_path):
    messages = [_msg("system", "s"), _msg("user", "task")]
    messages += _exchange("c1", "read_file", {"path": "a.py"}, "x" * 500)
    manager = ContextManager(lambda _: "S", None, object_dir=tmp_path, max_inline_chars=4000)

    frozen = manager.prepare_view(messages, "task", settings={"maxInlineChars": 300})
    live = manager.prepare_view(messages, "task")

    assert frozen.messages[3]["content"].startswith("[COMPRESSED]")
    assert not live.messages[3]["content"].startswith("[COMPRESSED]")


def test_agent_freezes_projection_settings_in_the_journal(tmp_path):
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
    agent.run("hello")

    settings = session.projection_settings()
    assert settings is not None
    assert settings["maxInlineChars"] == 4000
    assert session.stats()["kinds"].get("projection") == 1


# ---------------------------------------------------------------------------
# A compaction renders the same bytes before and after being persisted
# ---------------------------------------------------------------------------


def _compactable_session(tmp_path):
    session = SessionManager.create(tmp_path / "s.jsonl", cwd=str(tmp_path))
    session.append_message(_msg("system", "sys"))
    session.append_message(_msg("user", "task"))
    for index in range(4):
        session.append_message(_msg("assistant", f"step {index} " + "x" * 600))
        session.append_message(_msg("assistant", "continue"))
    return session


def test_summary_note_is_byte_identical_after_persisting(tmp_path):
    session = _compactable_session(tmp_path)
    manager = ContextManager(lambda _: "SUMMARY", budget=200, keep_recent=2)

    view = manager.prepare_view(session.build_context(), "task")
    assert view.compaction is not None
    owners = session.message_owners()
    session.append_compaction(
        view.compaction.summary,
        owners[view.compaction.first_kept_index],
        kind=view.compaction.kind,
    )

    assert view.messages[1] == session.build_context()[1]


def test_fallback_note_is_byte_identical_after_persisting(tmp_path):
    session = _compactable_session(tmp_path)

    def broken(_text):
        raise RuntimeError("offline")

    manager = ContextManager(broken, budget=200, keep_recent=2)
    view = manager.compact_now(session.build_context(), "task")
    assert view.compaction is not None and view.compaction.kind == "fallback"
    owners = session.message_owners()
    session.append_compaction(
        view.compaction.summary,
        owners[view.compaction.first_kept_index],
        kind=view.compaction.kind,
    )

    assert view.messages[1] == session.build_context()[1]
