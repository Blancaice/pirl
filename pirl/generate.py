"""Real ``generate_skill``: turn a run trace into a :class:`Proposal` via a model.

Part B's ``SelfGenLoop`` takes a ``SkillGenerator`` callable; this module
supplies the real one. The model is asked to emit a JSON proposal describing a
skill (name, description, body, optional scripts, held-out tests); that JSON is
parsed and validated into a :class:`Proposal`.

The verification gate (:func:`pirl.proposal.verify`) is deliberately *not*
performed here — the caller runs it afterwards on the held-out tests, so the
skill cannot prove itself by replaying the trace it was distilled from.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Sequence

from .llm import ChatClient
from .plugins.self_generation import SkillGenerator
from .proposal import CaseSpec, Proposal

PROPOSAL_CONTRACT = (
    "You distill agent runs into reusable skills. "
    "Respond with ONLY a JSON object (no markdown fences, no prose) shaped like:\n"
    "{\n"
    '  "name": "lowercase-hyphenated name",\n'
    '  "description": "one line: what it does and when to use it (<=1024 chars)",\n'
    '  "body": "markdown instructions for the skill",\n'
    '  "disable_model_invocation": false,\n'
    '  "scripts": {"run": "#!/usr/bin/env ...\\n..."},\n'
    '  "tests": [{"input": "...", "expected": "..."}]\n'
    "}\n"
    '"scripts" and "disable_model_invocation" are optional. '
    '"tests" is required: give 3-5 held-out (input, expected) cases that a fresh '
    "run of scripts/run can check independently of the original trace.\n"
    "How a case is executed (this protocol is fixed, do not invent CLI flags): "
    "scripts/run is run with NO arguments, the case input is piped to its stdin, "
    "and its stdout must equal the case expected text (leading/trailing "
    "whitespace is ignored). Use a python3 shebang and the standard library only, "
    "and read the whole input from stdin."
)


def _render_trace(trace: Sequence, *, limit: int = 1500, result_limit: int = 300) -> str:
    """Render tool calls with arguments *and* what the tool answered.

    Names alone are not enough to distill a skill: the arguments carry the code
    the agent wrote, and the results carry what the repository said back -- the
    source that was read, the assertion that failed. Without the results the
    generator can only guess the project's convention.
    """
    lines: List[str] = []
    for item in trace:
        if hasattr(item, "name"):
            arguments = str(getattr(item, "args", "") or "")
            if len(arguments) > limit:
                arguments = arguments[:limit] + "…"
            line = f"- {item.name} {arguments}".rstrip()
            result = str(getattr(item, "result", "") or "")
            if result:
                if len(result) > result_limit:
                    result = result[:result_limit] + "…"
                line += "\n  ← " + result.replace("\n", "\n    ")
            lines.append(line)
        else:
            lines.append(f"- {item}")
    return "\n".join(lines) if lines else "(empty)"


def build_generation_messages(trace: Sequence, outcome: str) -> List[Dict[str, Any]]:
    """Build the chat messages that ask the model for a skill proposal."""
    user = (
        "The agent just finished a run with outcome "
        f"{outcome!r}.\n\n"
        f"Tool-call trace:\n{_render_trace(trace)}\n\n"
        "Distill this into a reusable, verifiable skill. Write a small "
        "scripts/run entrypoint and 3-5 held-out test cases so the skill can be "
        "verified on fresh inputs, not by replaying this trace."
    )
    return [
        {"role": "system", "content": PROPOSAL_CONTRACT},
        {"role": "user", "content": user},
    ]


def _strip_outer_fence(text: str) -> str:
    """Remove a fence only when it wraps the whole answer.

    A proposal's markdown body legitimately contains code fences. The old code
    searched for the *first* fenced block anywhere in the text, so a body with an
    example block truncated the JSON and such proposals were rejected as
    unparseable.
    """
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    body = stripped[3:]
    if "\n" in body:
        body = body.split("\n", 1)[1]  # drop the language tag
    end = body.rfind("```")
    if end != -1:
        body = body[:end]
    return body.strip()


def _first_object(text: str) -> str:
    """Slice out the first balanced ``{...}``, ignoring braces inside strings."""
    start = text.find("{")
    if start == -1:
        raise ValueError("no JSON object found in model output")
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    raise ValueError("unterminated JSON object in model output")


def _extract_json(text: str) -> Any:
    """Pull the first JSON object out of (possibly fenced, possibly chatty) output."""
    return json.loads(_first_object(_strip_outer_fence(text)))


def parse_proposal_json(text: str) -> Proposal:
    """Parse model output into a :class:`Proposal`, validating required fields.

    Raises ``ValueError`` with a specific message when the output is unusable.
    """
    try:
        data = _extract_json(text)
    except (ValueError, json.JSONDecodeError) as error:
        raise ValueError(f"cannot parse proposal JSON: {error}") from error

    if not isinstance(data, dict):
        raise ValueError("proposal JSON must be an object")

    name = data.get("name")
    description = data.get("description")
    body = data.get("body")
    if not isinstance(name, str) or not name:
        raise ValueError("proposal missing 'name'")
    if not isinstance(description, str) or not description:
        raise ValueError("proposal missing 'description'")
    if not isinstance(body, str):
        raise ValueError("proposal missing 'body'")

    scripts = data.get("scripts") or {}
    if not isinstance(scripts, dict):
        raise ValueError("proposal 'scripts' must be an object")

    tests_raw = data.get("tests") or []
    if not isinstance(tests_raw, list):
        raise ValueError("proposal 'tests' must be an array")
    tests = []
    for item in tests_raw:
        if not isinstance(item, dict):
            raise ValueError("each test case must be an object")
        tests.append(
            CaseSpec(
                input=str(item.get("input", "")),
                expected=str(item.get("expected", "")),
            )
        )

    return Proposal(
        name=name,
        description=description,
        body=body,
        tests=tests,
        scripts={str(k): str(v) for k, v in scripts.items()},
        disable_model_invocation=data.get("disable_model_invocation") is True,
    )


def generator_from_client(
    client: ChatClient,
    *,
    attempts: int = 2,
    raw_path: "str | Path | None" = None,
) -> SkillGenerator:
    """Return a ``SkillGenerator`` backed by a real model client.

    Model output is occasionally truncated or wrapped in prose. ``attempts``
    retries the same contract before giving up, and ``raw_path`` keeps the last
    unparsed answer so a failure can be investigated instead of guessed at.
    """

    def generate(trace: Sequence, outcome: str) -> Proposal:
        messages = build_generation_messages(trace, outcome)
        last_error: ValueError | None = None
        for _attempt in range(max(1, attempts)):
            completion = client.complete(messages)
            text = str(getattr(completion, "text", "") or "")
            try:
                return parse_proposal_json(text)
            except ValueError as error:
                last_error = error
                if raw_path is not None:
                    target = Path(raw_path)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(text, encoding="utf-8")
        raise ValueError(
            f"generator returned no usable proposal after {max(1, attempts)} attempt(s): "
            f"{last_error}"
        )

    return generate
