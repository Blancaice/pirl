import json

from pirl.agent import Agent
from pirl.llm import Completion, ToolCall, Usage
from pirl.tools import ToolRegistry, builtin_tools


class Client:
    def __init__(self, responses):
        self.responses = list(responses)

    def complete(self, messages, tools=None):
        return self.responses.pop(0)


class RecordingClient(Client):
    def __init__(self, responses):
        super().__init__(responses)
        self.calls = []

    def complete(self, messages, tools=None):
        self.calls.append((messages, tools))
        return super().complete(messages, tools)


def test_default_has_no_step_cap_but_repeat_guard_stops(tmp_path):
    client = Client([Completion("", [ToolCall("list_files", '{"path":"."}')])] * 10)
    agent = Agent(client, tools=ToolRegistry(tmp_path, builtin_tools()))
    result = agent.run("x")
    assert result.outcome == "failure"
    assert result.message == "repeated tool call detected"


def test_total_token_budget_stops_before_next_turn(tmp_path):
    client = Client([
        Completion("", [ToolCall("list_files", '{"path":"."}')], usage=Usage(total_tokens=5)),
    ])
    agent = Agent(
        client, tools=ToolRegistry(tmp_path, builtin_tools()), max_total_tokens=5
    )
    result = agent.run("x")
    assert result.outcome == "failure"
    assert result.message == "max total tokens exceeded (5)"


def test_read_only_exploration_does_not_count_as_stagnation(tmp_path):
    client = Client([
        Completion("", [ToolCall("list_files", '{"path":"."}')]),
        Completion("", [ToolCall("read_file", '{"path":"calc.py"}')]),
        Completion("", [ToolCall("read_file", '{"path":"test_calc.py"}')]),
        Completion("The files look correct.", []),
    ])
    agent = Agent(client, tools=ToolRegistry(tmp_path, builtin_tools()))
    result = agent.run("inspect the project")
    assert result.outcome == "success"
    assert result.answer == "The files look correct."

def test_read_only_repetition_is_steered_and_then_stopped(tmp_path):
    calls = [
        Completion(
            "",
            [ToolCall("bash", json.dumps({"command": f"printf {index}"}), f"c{index}")],
            )
        for index in range(6)
    ]
    agent = Agent(
        Client(calls),
        tools=ToolRegistry(tmp_path, builtin_tools()),
        no_progress_limit=1,
    )
    result = agent.run("x")
    assert result.outcome == "failure"
    assert result.message == "no new evidence"


def test_step_cap_no_longer_disables_the_loop_guards(tmp_path):
    client = RecordingClient(
        [Completion("", [ToolCall("list_files", '{"path": "."}')])] * 10
    )
    agent = Agent(client, tools=ToolRegistry(tmp_path, builtin_tools()), max_steps=8)
    result = agent.run("x")
    assert result.message == "repeated tool call detected"
    assert any(
        "Stop investigating" in str(message.get("content"))
        for message in client.calls[3][0]
    )

def test_distinct_programs_count_as_new_evidence(tmp_path):
    calls = [
        Completion("", [ToolCall("bash", json.dumps({"command": "printf a"}), "c1")]),
        Completion("", [ToolCall("bash", json.dumps({"command": "ls"}), "c2")]),
        Completion("", [ToolCall("bash", json.dumps({"command": "echo b"}), "c3")]),
        Completion("done", []),
    ]
    agent = Agent(
        Client(calls),
        tools=ToolRegistry(tmp_path, builtin_tools()),
        no_progress_limit=1,
    )
    result = agent.run("x")
    assert result.outcome == "success"
    assert result.answer == "done"

def test_shell_edits_count_as_workspace_progress(tmp_path, monkeypatch):
    calls = []
    agent = Agent(
        Client(
            [
                Completion(
                    "",
                    [ToolCall("bash", json.dumps({"command": "echo hi > out.txt"}), "c1")],
                ),
                Completion("done", []),
            ]
        ),
        tools=ToolRegistry(tmp_path, builtin_tools()),
    )
    monkeypatch.setattr(agent, "_workspace_fingerprint", lambda: calls.append(1) or "fp")
    result = agent.run("x")
    assert result.outcome == "success"
    # bash is a mutation candidate: one digest before the batch, one after.
    assert len(calls) == 2


def test_verify_reports_disabled_execution(tmp_path):
    from pirl.execution import DisabledExecutor

    agent = Agent(
        Client([]),
        tools=ToolRegistry(tmp_path, builtin_tools(), executor=DisabledExecutor()),
    )
    ok, detail = agent._verify("python -m pytest")
    assert ok is False
    assert "process execution disabled" in detail

def test_mutating_shell_batch_is_not_parallel(tmp_path):
    agent = Agent(Client([]), tools=ToolRegistry(tmp_path, builtin_tools()))
    read_only = [
        (ToolCall("bash", json.dumps({"command": "ls"}), "c1"), "c1"),
        (ToolCall("read_file", json.dumps({"path": "a.txt"}), "c2"), "c2"),
    ]
    mutating = [
        (ToolCall("bash", json.dumps({"command": "echo x > a.txt"}), "c3"), "c3"),
        (ToolCall("read_file", json.dumps({"path": "a.txt"}), "c4"), "c4"),
    ]
    assert agent._parallel_safe_batch(read_only) is True
    assert agent._parallel_safe_batch(mutating) is False


def test_read_only_stagnation_has_a_wider_window(tmp_path):
    default = Agent(Client([]), tools=ToolRegistry(tmp_path, builtin_tools()))
    assert default.read_only_limit == 6  # 2 x no_progress_limit
    tight = Agent(
        Client([]),
        tools=ToolRegistry(tmp_path, builtin_tools()),
        no_progress_limit=1,
    )
    assert tight.read_only_limit == 2

def test_python_scripts_are_not_assumed_read_only(tmp_path):
    agent = Agent(Client([]), tools=ToolRegistry(tmp_path, builtin_tools()))
    batch = [
        (ToolCall("bash", json.dumps({"command": "python migrate.py"}), "c1"), "c1"),
        (ToolCall("read_file", json.dumps({"path": "a.txt"}), "c2"), "c2"),
    ]
    assert agent._parallel_safe_batch(batch) is False

def test_fingerprint_sees_empty_directory_changes(tmp_path):
    agent = Agent(Client([]), tools=ToolRegistry(tmp_path, builtin_tools()))
    before = agent._workspace_fingerprint()
    (tmp_path / "sub").mkdir()
    created = agent._workspace_fingerprint()
    assert created != before
    (tmp_path / "sub").rmdir()
    assert agent._workspace_fingerprint() == before


def test_nudge_is_consumed_so_later_progress_is_not_aborted(tmp_path):
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    calls = [
        Completion("", [ToolCall("bash", '{"command":"ls"}', "c1")]),
        Completion("", [ToolCall("bash", '{"command":"ls -la"}', "c2")]),
        Completion("", [ToolCall("bash", '{"command":"ls -l"}', "c3")]),
        Completion("", [ToolCall("bash", '{"command":"cat a.txt"}', "c4")]),
        Completion("done", []),
    ]
    agent = Agent(
        Client(calls),
        tools=ToolRegistry(tmp_path, builtin_tools()),
        no_progress_limit=1,
        max_steps=6,
    )
    result = agent.run("x")
    assert result.outcome == "success"
    assert result.answer == "done"


def test_guard_close_consults_the_verifier(tmp_path):
    """A guard-terminated failure must be verifier-backed, not silently 'verified'."""
    calls = [
        Completion(
            "",
            [ToolCall("bash", json.dumps({"command": f"printf {index}"}), f"c{index}")],
        )
        for index in range(6)
    ]
    seen = []

    def verifier(command):
        seen.append(command)
        return False, "still broken"

    agent = Agent(
        Client(calls),
        tools=ToolRegistry(tmp_path, builtin_tools()),
        verify_command="pytest",
        verifier=verifier,
        no_progress_limit=1,
    )
    result = agent.run("x")

    assert result.message == "no new evidence"
    assert seen == ["pytest"], "the guard closed without asking the verifier"
    assert result.verification_failed is True
    assert result.verified is False
