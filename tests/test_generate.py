import json

import pytest

from pirl.generate import (
    build_generation_messages,
    generator_from_client,
    parse_proposal_json,
)
from pirl.proposal import CaseSpec, Proposal, ToolCall

PROPOSAL = {
    "name": "upper-text",
    "description": "Uppercase text. Use when converting text to uppercase.",
    "body": "# Upper\nRun scripts/run with text on stdin.",
    "scripts": {"run": "#!/usr/bin/env python3\nimport sys\nprint(sys.stdin.read().upper(), end='')\n"},
    "tests": [
        {"input": "hello\n", "expected": "HELLO\n"},
        {"input": "x\n", "expected": "X\n"},
    ],
}


def test_parse_proposal_json_plain():
    proposal = parse_proposal_json(json.dumps(PROPOSAL))
    assert proposal.name == "upper-text"
    assert proposal.description.startswith("Uppercase")
    assert proposal.tests == [CaseSpec("hello\n", "HELLO\n"), CaseSpec("x\n", "X\n")]
    assert proposal.scripts["run"].startswith("#!/usr/bin/env")


def test_parse_proposal_json_fenced():
    text = "```json\n" + json.dumps(PROPOSAL) + "\n```"
    proposal = parse_proposal_json(text)
    assert proposal.name == "upper-text"
    assert len(proposal.tests) == 2


def test_parse_proposal_json_tolerates_surrounding_prose():
    text = "Here is the skill:\n" + json.dumps(PROPOSAL) + "\nDone."
    proposal = parse_proposal_json(text)
    assert proposal.name == "upper-text"


def test_parse_proposal_json_requires_name():
    with pytest.raises(ValueError, match="name"):
        parse_proposal_json(json.dumps({"description": "d", "body": "b"}))


def test_parse_proposal_json_requires_description():
    with pytest.raises(ValueError, match="description"):
        parse_proposal_json(json.dumps({"name": "n", "body": "b"}))


def test_parse_proposal_json_requires_body():
    with pytest.raises(ValueError, match="body"):
        parse_proposal_json(json.dumps({"name": "n", "description": "d"}))


def test_parse_proposal_json_tolerates_fences_inside_the_body():
    """A markdown body may contain ``` blocks; they are not the outer fence."""
    body = "# Skill\n\n```python\nprint('hi')\n```\n\nDone."
    payload = json.dumps(
        {
            "name": "fenced",
            "description": "d",
            "body": body,
            "scripts": {"run": "#!/usr/bin/env python3\nprint(1)\n"},
            "tests": [{"input": "a", "expected": "1"}],
        }
    )
    proposal = parse_proposal_json(payload)
    assert proposal.name == "fenced"
    assert "print('hi')" in proposal.body
    assert len(proposal.tests) == 1


def test_parse_proposal_json_tolerates_prose_and_outer_fence():
    payload = json.dumps(
        {"name": "n", "description": "d", "body": "b", "tests": []}
    )
    assert parse_proposal_json(f"Here it is:\n```json\n{payload}\n```\nThanks!").name == "n"
    assert parse_proposal_json(f"prefix {payload} suffix").name == "n"


def test_parse_proposal_json_rejects_truncated_payload():
    with pytest.raises(ValueError, match="unterminated"):
        parse_proposal_json('{"name": "n", "body": "unclosed')


def test_parse_proposal_json_no_json_object():
    with pytest.raises(ValueError, match="no JSON"):
        parse_proposal_json("just some prose")


def test_parse_proposal_json_empty_tests_ok():
    proposal = parse_proposal_json(
        json.dumps({"name": "n", "description": "d", "body": "b"})
    )
    assert proposal.tests == []
    assert proposal.scripts == {}


def test_build_generation_messages_renders_trace():
    messages = build_generation_messages(
        [ToolCall("bash", ""), ToolCall("read_file", ""), "plain"], "failure"
    )
    assert messages[0]["role"] == "system"
    user = messages[1]["content"]
    assert "'failure'" in user
    assert "bash" in user
    assert "read_file" in user
    assert "plain" in user


def test_render_trace_includes_tool_results():
    """The generator must see what the repo answered, not just what was tried."""
    rendered = build_generation_messages(
        [ToolCall("read_file", '{"path": "slug.py"}', "def slugify(t): ...")], "failure"
    )[1]["content"]
    assert "slug.py" in rendered
    assert "def slugify(t)" in rendered


def test_render_trace_truncates_long_results():
    from pirl.generate import _render_trace

    rendered = _render_trace([ToolCall("bash", "{}", "x" * 5000)])
    assert len(rendered) < 1200


def test_contract_states_the_case_execution_protocol():
    """The gate pipes a case input to stdin; the model must be told that."""
    contract = build_generation_messages([], "failure")[0]["content"]
    assert "stdin" in contract
    assert "NO arguments" in contract
    assert "stdout" in contract


def test_generator_retries_once_then_keeps_the_raw_output(tmp_path):
    """Documented behaviour: one retry, and the bad answer is kept."""
    answers = ["not json at all", json.dumps(PROPOSAL)]

    class _Flaky:
        def __init__(self):
            self.calls = 0

        def complete(self, messages):
            self.calls += 1
            return type("C", (), {"text": answers[self.calls - 1]})()

    raw = tmp_path / "generator-raw.txt"
    client = _Flaky()
    proposal = generator_from_client(client, raw_path=raw)(
        [ToolCall("bash", "")], "failure"
    )
    assert isinstance(proposal, Proposal)
    assert client.calls == 2
    assert "not json" in raw.read_text(encoding="utf-8")


def test_generator_from_client_builds_proposal(monkeypatch):
    class _Stub:
        def complete(self, messages):
            assert messages[0]["content"]  # system prompt present
            return type("C", (), {"text": json.dumps(PROPOSAL)})()

    generate = generator_from_client(_Stub())
    proposal = generate([ToolCall("bash", "")], "failure")
    assert isinstance(proposal, Proposal)
    assert proposal.name == "upper-text"
