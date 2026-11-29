import json

from pirl.agent import Agent, RunResult, StepStart, ToolCalled
from pirl.execution import ApprovalExecutor, DirectExecutor, PolicyExecutor
from pirl.llm import Completion, ToolCall, Usage
from pirl.proposal import ToolCall as TraceCall
from pirl.plugins.skills import Skill
from pirl.tools import ToolRegistry, builtin_tools


class _ScriptedClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def complete(self, messages, tools=None):
        self.calls.append((messages, tools))
        return self.responses.pop(0)


def _agent(tmp_path, responses, **kwargs):
    client = _ScriptedClient(responses)
    registry = ToolRegistry(tmp_path, builtin_tools())
    return Agent(client, tools=registry, **kwargs)


def test_run_success(tmp_path):
    agent = _agent(
        tmp_path,
        [
            Completion("", [ToolCall("list_files", '{"path": "."}', "call_1")]),
            Completion("done!", []),
        ],
    )
    result = agent.run("list the files")
    assert result.outcome == "success"
    assert result.answer == "done!"
    assert [(call.name, call.args) for call in result.trace] == [
        ("list_files", '{"path": "."}')
    ]


def test_run_max_steps_is_failure(tmp_path):
    agent = _agent(
        tmp_path,
        [Completion("", [ToolCall("list_files", '{"path": "."}')])] * 10,
        max_steps=3,
    )
    result = agent.run("x")
    assert result.outcome == "failure"
    assert result.message == "max steps exceeded"
    assert len(result.trace) == 3


def test_distinct_verification_commands_do_not_require_file_changes(tmp_path):
    agent = _agent(
        tmp_path,
        [
            Completion("", [ToolCall("exec", '{"argv":["true"]}', "call_1")]),
            Completion("", [ToolCall("exec", '{"argv":["printf","ok"]}', "call_2")]),
            Completion("", [ToolCall("exec", '{"argv":["python","-c","print(1)"]}', "call_3")]),
            Completion("verified", []),
        ],
        no_progress_limit=3,
    )
    # Tests use a non-interactive registry by default; approve structured
    # execution explicitly so this exercises successful verification calls.
    agent.tools.executor = PolicyExecutor(
        ApprovalExecutor(DirectExecutor(), "auto"),
        lambda request: agent.tools.policy.check_exec(request.argv),
    )
    result = agent.run("verify the project")
    assert result.outcome == "success"
    assert result.answer == "verified"


def test_repeated_noop_mutations_still_trigger_no_progress(tmp_path):
    calls = [
        Completion(
            "",
            [
                ToolCall(
                    "apply_patch",
                    json.dumps({"patch": f"not a valid patch {attempt}"}),
                    f"call_{attempt}",
                )
            ],
        )
        for attempt in range(3)
    ]
    agent = _agent(tmp_path, calls, no_progress_limit=3)
    result = agent.run("keep writing the same content")
    assert result.outcome == "failure"
    assert result.message == "no file or test progress"


def test_run_unknown_tool_reports_error_and_continues(tmp_path):
    agent = _agent(
        tmp_path,
        [
            Completion("", [ToolCall("nope", "{}", "call_1")]),
            Completion("ok", []),
        ],
    )
    result = agent.run("x")
    assert result.outcome == "success"
    # The error was fed back to the model as a tool message, then it answered.
    assert result.answer == "ok"


def test_system_message_includes_skills():
    skill = Skill("pdf-tools", "Extract text from PDFs.", "/tmp/x/SKILL.md", "/tmp/x", "path")
    agent = Agent(_ScriptedClient([]), skills=[skill])
    system = agent._system_message()
    assert "pdf-tools" in system
    assert "Extract text from PDFs." in system


def test_finish_success(tmp_path):
    agent = _agent(
        tmp_path,
        [Completion("", [ToolCall("finish", json.dumps({"success": True, "summary": "done"}), "c1")])],
    )
    result = agent.run("x")
    assert result.outcome == "success"
    assert result.answer == "done"


def test_finish_failure(tmp_path):
    agent = _agent(
        tmp_path,
        [Completion("", [ToolCall("finish", json.dumps({"success": False, "summary": "cannot"}), "c1")])],
    )
    result = agent.run("x")
    assert result.outcome == "failure"
    assert result.answer == "cannot"


def test_finish_not_in_trace(tmp_path):
    agent = _agent(
        tmp_path,
        [Completion("", [ToolCall("finish", json.dumps({"success": True, "summary": "d"}), "c1")])],
    )
    result = agent.run("x")
    assert result.trace == []


def test_finish_tool_is_advertised(tmp_path):
    agent = _agent(tmp_path, [Completion("ok", [])])
    assert "finish" in [s.name for s in agent._tool_specs()]


def _activate_skill(store, name="foo"):
    (store.candidate_dir / name).mkdir(parents=True)
    (store.candidate_dir / name / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: d\n---\n# b", encoding="utf-8"
    )
    store.activate(name, reviewer="t", reason="test")
    return str(store.active_dir / name / "SKILL.md")


def test_skill_usage_is_tracked(tmp_path):
    from pirl.lifecycle import SkillStore

    store = SkillStore(tmp_path / "skills")
    skill_path = _activate_skill(store)
    client = _ScriptedClient([
        Completion("", [ToolCall("read_file", json.dumps({"path": skill_path}), "c1")]),
        Completion("", [ToolCall("adopt_skill", json.dumps({"name": "foo", "reason": "used its procedure"}), "c2")]),
        Completion("", [ToolCall("finish", json.dumps({"success": True, "summary": "ok"}), "c3")]),
    ])
    agent = Agent(client, tools=ToolRegistry(tmp_path, builtin_tools()), skill_store=store)
    result = agent.run("use foo")
    assert result.outcome == "success"
    record = store.get("foo")
    assert record is not None
    assert record.retrievals == 1
    assert record.adoptions == 1
    assert record.failures == 0


def test_failed_skill_use_records_failure(tmp_path):
    from pirl.lifecycle import SkillStore

    store = SkillStore(tmp_path / "skills")
    skill_path = _activate_skill(store)
    client = _ScriptedClient([
        Completion("", [ToolCall("read_file", json.dumps({"path": skill_path}), "c1")]),
        Completion("", [ToolCall("adopt_skill", json.dumps({"name": "foo", "reason": "used its procedure"}), "c2")]),
        Completion("", [ToolCall("finish", json.dumps({"success": False, "summary": "nope"}), "c3")]),
    ])
    agent = Agent(client, tools=ToolRegistry(tmp_path, builtin_tools()), skill_store=store)
    agent.run("use foo")
    record = store.get("foo")
    assert record.adoptions == 1
    assert record.failures == 1


def test_reasoning_is_collected(tmp_path):
    agent = _agent(
        tmp_path,
        [
            Completion("", [ToolCall("list_files", '{"path": "."}')], reasoning="think 1"),
            Completion("done", [], reasoning="think 2"),
        ],
    )
    result = agent.run("x")
    assert result.reasoning == ["think 1", "think 2"]


def test_system_prompt_is_sectioned():
    agent = Agent(_ScriptedClient([]), system_prompt="extra rule")
    names = [s.name for s in agent._system_sections()]
    assert names == ["persona", "rules"]


def test_skills_become_a_section():
    skill = Skill("pdf-tools", "Extract text from PDFs.", "/tmp/x/SKILL.md", "/tmp/x", "path")
    agent = Agent(_ScriptedClient([]), skills=[skill])
    names = [s.name for s in agent._system_sections()]
    assert names == ["persona", "skills"]


def test_memory_becomes_a_section():
    agent = Agent(_ScriptedClient([]), memory="outcome: success\n\nfixed calc.py")
    names = [s.name for s in agent._system_sections()]
    assert names == ["persona", "memory"]


def test_usage_accumulates_across_steps(tmp_path):
    agent = _agent(
        tmp_path,
        [
            Completion("", [ToolCall("list_files", '{"path": "."}')], usage=Usage(10, 5, 15)),
            Completion("done", [], usage=Usage(20, 5, 25)),
        ],
    )
    result = agent.run("x")
    assert result.usage.prompt_tokens == 30
    assert result.usage.completion_tokens == 10
    assert result.usage.total_tokens == 40


def test_usage_resets_between_runs(tmp_path):
    client = _ScriptedClient([
        Completion("one", [], usage=Usage(10, 2, 12)),
        Completion("two", [], usage=Usage(3, 1, 4)),
    ])
    agent = Agent(client, tools=ToolRegistry(tmp_path, builtin_tools()))
    assert agent.run("first").usage.total_tokens == 12
    assert agent.run("second").usage.total_tokens == 4


def test_verify_accepts_finish_when_passing(tmp_path):
    agent = _agent(
        tmp_path,
        [Completion("", [ToolCall("finish", json.dumps({"success": True, "summary": "done"}), "c1")])],
        verify_command="true",
    )
    result = agent.run("x")
    assert result.outcome == "success"
    assert result.answer == "done"


def test_verify_rejects_finish_when_failing(tmp_path):
    agent = _agent(
        tmp_path,
        [Completion("", [ToolCall("finish", json.dumps({"success": True, "summary": "done"}), "c1")])] * 10,
        verify_command="false",
        max_steps=3,
    )
    result = agent.run("x")
    assert result.outcome == "failure"  # never accepted; verify always fails
    assert result.message == "max steps exceeded"


def test_verify_failure_feedback_reaches_model(tmp_path):
    client = _ScriptedClient([
        Completion("", [ToolCall("finish", json.dumps({"success": True, "summary": "done"}), "c1")]),
        Completion("", [ToolCall("finish", json.dumps({"success": True, "summary": "done"}), "c2")]),
    ])
    agent = Agent(
        client,
        tools=ToolRegistry(tmp_path, builtin_tools()),
        verify_command="false",
        max_steps=2,
    )
    agent.run("x")
    second_messages = client.calls[1][0]
    tool_contents = [m.get("content", "") for m in second_messages if m.get("role") == "tool"]
    assert any("verification failed" in c for c in tool_contents)


def test_plain_text_cannot_bypass_failing_verification(tmp_path):
    client = _ScriptedClient([Completion("done", []), Completion("still done", [])])
    agent = Agent(
        client,
        tools=ToolRegistry(tmp_path, builtin_tools()),
        verify_command="false",
        max_steps=2,
    )
    result = agent.run("x")
    assert result.outcome == "failure"
    assert result.message == "max steps exceeded"
    assert any(
        "verification failed" in m.get("content", "")
        for m in client.calls[1][0]
        if m.get("role") == "user"
    )


def test_on_step_callback_fires(tmp_path):
    events = []
    agent = _agent(
        tmp_path,
        [
            Completion("", [ToolCall("list_files", '{"path": "."}')]),
            Completion("done", []),
        ],
        on_step=events.append,
    )
    agent.run("x")
    assert any(isinstance(e, StepStart) for e in events)
    assert any(isinstance(e, ToolCalled) and e.name == "list_files" for e in events)


def test_self_gen_called_at_end(tmp_path):
    calls = []

    class _FakeSelfGen:
        def on_run_end(self, trace, outcome):
            calls.append((list(trace), outcome))
            return None

    agent = _agent(
        tmp_path,
        [Completion("finished", [])],
        self_gen=_FakeSelfGen(),
    )
    result = agent.run("task")
    assert result.outcome == "success"
    assert calls == [([], "success")]

def test_tool_finished_event_carries_the_result(tmp_path):
    from pirl.agent import ToolFinished

    events = []
    agent = _agent(
        tmp_path,
        [
            Completion("", [ToolCall("list_files", '{"path": "."}', "c1")]),
            Completion("done", []),
        ],
        on_step=events.append,
    )
    agent.run("x")
    finished = [event for event in events if isinstance(event, ToolFinished)]
    assert finished
    assert finished[0].name == "list_files"
    assert finished[0].ok is True
    assert finished[0].preview
