"""Write ownership: a stale manager must fail instead of forking the chain."""

import json

import pytest

from pirl.session import SessionError, SessionManager


def _msg(role, content):
    return {"role": role, "content": content}


def test_append_detects_a_second_writer(tmp_path):
    path = tmp_path / "s.jsonl"
    first = SessionManager.create(path, cwd=str(tmp_path))
    first.append_message(_msg("system", "sys"))

    second = SessionManager.open(path)
    second.append_message(_msg("user", "from the other process"))

    with pytest.raises(SessionError):
        first.append_message(_msg("user", "stale"))

    # Reopening is the supported recovery: the chain stays linear.
    reopened = SessionManager.open(path)
    reopened.append_message(_msg("user", "after reopen"))
    assert reopened.replay()["ok"] is True
    assert len(reopened.ancestry()) == 4  # header + 3 entries


def test_migrated_v1_session_can_keep_appending(tmp_path):
    path = tmp_path / "v1.jsonl"
    lines = [
        {"type": "session", "id": "old", "cwd": str(tmp_path)},
        {"type": "message", "message": _msg("system", "sys"), "timestamp": "t1"},
        {"type": "message", "message": _msg("user", "hi"), "timestamp": "t2"},
    ]
    path.write_text(
        "\n".join(json.dumps(entry) for entry in lines) + "\n", encoding="utf-8"
    )

    session = SessionManager.open(path)
    session.append_message(_msg("assistant", "ok"))

    reopened = SessionManager.open(path)
    assert reopened.build_context()[-1] == _msg("assistant", "ok")
    assert reopened.replay()["ok"] is True
