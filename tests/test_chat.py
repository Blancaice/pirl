"""The interactive ``pirl chat`` REPL: command parsing and a scripted session."""

import argparse

from pirl.cli import _chat_command, _cmd_chat
from pirl.llm import Completion


class FakeClient:
    model = "fake-model"
    base_url = "http://fake"

    def stream(self, messages, tools=None, on_delta=None, on_reasoning=None):
        if on_delta:
            on_delta("hello from fake")
        return Completion("hello from fake", [])

    def complete(self, messages, tools=None):
        return Completion("hello from fake", [])


def test_chat_command_classification():
    assert _chat_command("fix the bug") == ("prompt", "fix the bug")
    assert _chat_command("  ") == ("prompt", "")
    assert _chat_command("/exit") == ("exit", "")
    assert _chat_command("/quit") == ("exit", "")
    assert _chat_command("/new now") == ("new", "now")
    assert _chat_command("/skills") == ("skills", "")
    assert _chat_command("/nope") == ("unknown", "")


def test_chat_repl_runs_one_turn_and_exits(tmp_path, monkeypatch):
    monkeypatch.setenv("PIRL_SKILLS_ROOT", str(tmp_path / "skills"))
    monkeypatch.setattr("pirl.env.load_dotenv", lambda path=None: {})
    monkeypatch.setattr("pirl.llm.client_from_env", lambda: FakeClient())

    answers = iter(["hello", "/exit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    args = argparse.Namespace(
        cwd=str(tmp_path),
        max_steps=3,
        verify=None,
        no_bash=True,
        session=None,
    )
    assert _cmd_chat(args) == 0
    sessions = list((tmp_path / ".pirl" / "sessions").glob("*.jsonl"))
    assert len(sessions) == 1
    assert "hello from fake" in sessions[0].read_text(encoding="utf-8")


def test_chat_rejects_a_missing_session_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PIRL_SKILLS_ROOT", str(tmp_path / "skills"))
    monkeypatch.setattr("pirl.env.load_dotenv", lambda path=None: {})
    monkeypatch.setattr("pirl.llm.client_from_env", lambda: FakeClient())

    args = argparse.Namespace(
        cwd=str(tmp_path),
        max_steps=3,
        verify=None,
        no_bash=True,
        session=str(tmp_path / "missing.jsonl"),
    )
    assert _cmd_chat(args) == 2
    assert "session not found" in capsys.readouterr().err
