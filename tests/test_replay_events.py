"""Request delta encoding, replay expansion, and the event vocabulary."""

import json

from pirl.agent import Agent
from pirl.llm import Completion, ToolCall
from pirl.session import SessionManager, strip_runtime_keys
from pirl.tools import ToolRegistry, builtin_tools


class _Client:
    model = "test-model"
    base_url = "https://example.test/v1"

    def __init__(self, responses):
        self.responses = list(responses)

    def complete(self, messages, tools=None):
        return self.responses.pop(0)

    def request_params(self):
        return {"temperature": 0.0}


def _agent(tmp_path, session, responses):
    return Agent(
        _Client(responses),
        tools=ToolRegistry(tmp_path, builtin_tools()),
        session=session,
        context_budget=10 ** 9,
    )


def test_second_request_is_stored_as_a_delta(tmp_path):
    session = SessionManager(tmp_path / "s.jsonl", cwd=str(tmp_path), model="test-model")
    agent = _agent(
        tmp_path,
        session,
        [
            Completion("", [ToolCall("bash", json.dumps({"command": "printf hi"}), "c1")]),
            Completion("done", []),
        ],
    )
    agent.run("task")

    requests = [e for e in session.entries if e["type"] == "model_request"]
    assert len(requests) == 2
    assert "messages" in requests[0]
    assert "messages" not in requests[1]
    assert requests[1]["base"] == requests[0]["id"]
    assert [m["role"] for m in requests[1]["appended"]] == ["assistant", "tool"]
    assert requests[1]["messageCount"] == 4

    report = session.replay()
    assert report["ok"] is True
    expanded = report["requests"][1]["messages"]
    assert [m["role"] for m in expanded] == ["system", "user", "assistant", "tool"]
    assert expanded == strip_runtime_keys(session.build_context())[:4]


def test_replay_expands_a_manual_delta(tmp_path):
    session = SessionManager.create(tmp_path / "s.jsonl", cwd=str(tmp_path))
    first = session.append_model_request(
        1, "hash-1", "tools", [{"role": "user", "content": "one"}]
    )
    second = session.append_model_request(
        2, "hash-2", "tools",
        [{"role": "user", "content": "one"}, {"role": "assistant", "content": "two"}],
        base_request_id=first["id"],
        appended=[{"role": "assistant", "content": "two"}],
    )

    expanded = session.request_messages(second)
    assert expanded == [
        {"role": "user", "content": "one"},
        {"role": "assistant", "content": "two"},
    ]
    assert SessionManager.open(tmp_path / "s.jsonl").replay()["ok"] is True


def test_tool_dispatch_is_journalled_as_an_event(tmp_path):
    session = SessionManager(tmp_path / "s.jsonl", cwd=str(tmp_path), model="test-model")
    agent = _agent(
        tmp_path,
        session,
        [
            Completion("", [ToolCall("bash", json.dumps({"command": "printf hi"}), "c1")]),
            Completion("done", []),
        ],
    )
    agent.run("task")

    events = [e for e in session.entries if e["type"] == "tool_call"]
    assert len(events) == 1
    assert events[0]["callId"] == "c1"
    assert events[0]["name"] == "bash"
    assert events[0]["ok"] is True
    assert events[0]["durationMs"] >= 0
    tool_messages = [
        e for e in session.entries
        if e["type"] == "message" and e["message"].get("role") == "tool"
    ]
    assert events[0]["messageId"] == tool_messages[0]["id"]


def test_request_params_and_system_prompt_are_reconstructable(tmp_path):
    session = SessionManager(tmp_path / "s.jsonl", cwd=str(tmp_path), model="test-model")
    agent = _agent(tmp_path, session, [Completion("done", [])])
    agent.run("task")

    identity = next(e for e in session.entries if e["type"] == "runtime_identity")["identity"]
    assert identity["systemPrompt"] == agent._system_message()
    assert identity["systemPromptHash"]
    assert identity["requestParams"] == {"temperature": 0.0}

    request = next(e for e in session.entries if e["type"] == "model_request")
    assert request["params"] == {"temperature": 0.0}


def test_delta_survives_a_resume(tmp_path):
    path = tmp_path / "s.jsonl"
    session = SessionManager(path, cwd=str(tmp_path), model="test-model")
    _agent(tmp_path, session, [Completion("first", [])]).run("one")

    resumed = SessionManager.open(path, model="test-model")
    _agent(tmp_path, resumed, [Completion("second", [])]).run("two")

    requests = [e for e in resumed.entries if e["type"] == "model_request"]
    assert len(requests) == 2
    assert "base" in requests[1]
    report = resumed.replay()
    assert report["ok"] is True
    assert [m["role"] for m in report["requests"][1]["messages"]] == [
        "system", "user", "assistant", "user",
    ]
