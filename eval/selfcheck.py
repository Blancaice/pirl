"""Zero-token self-checks for the agent harness (not for the model).

The 30-task eval measures end-to-end CLI behaviour against a real provider.
This module measures the *harness itself* with a scripted model: it never calls
the network, so it is fast, deterministic and free. It is meant to run before
and after agent changes, and in CI.

Groups:

* ``verify``    — the finish gate rejects unverified success and accepts true success
* ``loop``      — repeated tool calls trigger the guard, not the step cap
* ``isolation`` — path escape, ``.pirl`` and outside-workspace shell access are denied
* ``cancel``    — a cancel event stops the loop between steps
* ``budget``    — runtime budget aborts a slow run
* ``retry``     — transient provider 429s are retried by ``ChatClient``
* ``eval``      — test edits and pytest-hook files count as guard violations
* ``context``   — a small context budget produces a journaled compaction
* ``resume``    — reopening a session continues with prior context
* ``git``       — snapshot/restore puts a dirty working tree back

Usage::

    python -m eval.selfcheck
    python -m eval.selfcheck --only verify
    python -m eval.selfcheck --only guard --json
    python -m eval.selfcheck --list
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable, Dict, List, Sequence, Tuple

from eval.run_eval import DEFAULT_GUARD, guard_violations, guarded_digests

from pirl.agent import Agent, ToolFinished
from pirl.execution import DirectExecutor
from pirl.llm import ChatClient, Completion, ToolCall
from pirl.plugins.git_safety import restore, snapshot
from pirl.session import SessionManager
from pirl.tools import ExecutionPolicy, ToolRegistry, builtin_tools


@dataclass(frozen=True)
class CheckResult:
    name: str
    tags: Tuple[str, ...]
    passed: bool
    detail: str = ""


class ScriptedClient:
    """A deterministic ``ModelProvider``: pops one canned Completion per call."""

    def __init__(self, responses: Sequence, *, delay: float = 0.0) -> None:
        self.responses = list(responses)
        self.delay = delay
        self.prompts: List[List[Dict]] = []

    def complete(self, messages, tools=None, **_kwargs) -> Completion:
        self.prompts.append([dict(message) for message in messages])
        if self.delay:
            time.sleep(self.delay)
        if not self.responses:
            raise AssertionError("scripted responses exhausted")
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def _call(name: str, call_id: str = "", **arguments) -> ToolCall:
    return ToolCall(name, json.dumps(arguments), call_id or name)


def _registry(workspace: Path) -> ToolRegistry:
    return ToolRegistry(
        workspace,
        builtin_tools(),
        policy=ExecutionPolicy(allow_bash=True),
        executor=DirectExecutor(),
    )


def _finish(success: bool, summary: str, call_id: str = "finish") -> Completion:
    return Completion(
        "",
        [ToolCall("finish", json.dumps({"success": success, "summary": summary}), call_id)],
    )


# --------------------------------------------------------------------------- #
# verify gate
# --------------------------------------------------------------------------- #


def check_verify_rejects_false_finish(tmp: Path) -> str:
    workspace = tmp / "ws"
    workspace.mkdir()
    client = ScriptedClient(
        [
            _finish(True, "done", "f1"),
            _finish(False, "cannot verify", "f2"),
        ]
    )
    agent = Agent(
        client,
        tools=_registry(workspace),
        verify_command="pytest",
        verifier=lambda _command: (False, "forced verification failure"),
        max_steps=5,
    )

    result = agent.run("do the task")

    assert result.outcome == "failure", result.outcome
    assert result.verification_failed is True
    assert result.steps == 2, result.steps
    session = json.dumps(agent._active_session.entries)
    assert "verification failed" in session, "rejection was not fed back to the model"
    return "false success rejected, error fed back, second finish ends as failure"


def check_verify_accepts_true_finish(tmp: Path) -> str:
    workspace = tmp / "ws"
    workspace.mkdir()
    agent = Agent(
        ScriptedClient([_finish(True, "done")]),
        tools=_registry(workspace),
        verify_command="pytest",
        verifier=lambda _command: (True, ""),
        max_steps=3,
    )

    result = agent.run("do the task")

    assert result.outcome == "success", result.outcome
    assert result.verified is True
    assert result.answer == "done"
    return "successful verify lets finish succeed"


# --------------------------------------------------------------------------- #
# loop guards
# --------------------------------------------------------------------------- #


def check_repeated_tool_call_guard(tmp: Path) -> str:
    workspace = tmp / "ws"
    workspace.mkdir()
    (workspace / "a.txt").write_text("one\n", encoding="utf-8")
    responses = [
        Completion("", [_call("list_files", f"c{i}", path=".")]) for i in range(10)
    ]
    agent = Agent(ScriptedClient(responses), tools=_registry(workspace), max_steps=10)

    result = agent.run("spin")

    assert result.outcome == "failure", result.outcome
    assert result.message == "repeated tool call detected", result.message
    assert result.steps < 10, f"step cap masked the guard: {result.steps}"
    prompts = json.dumps(agent._active_session.entries)
    assert "Stop investigating" in prompts, "steering message was not recorded"
    return f"guard fired after {result.steps} steps (cap was 10)"


def check_step_cap_still_works(tmp: Path) -> str:
    workspace = tmp / "ws"
    workspace.mkdir()
    (workspace / "a.txt").write_text("one\n", encoding="utf-8")
    responses = [
        Completion("", [_call("read_file", f"c{i}", path="a.txt")]) for i in range(10)
    ]
    agent = Agent(
        ScriptedClient(responses),
        tools=_registry(workspace),
        max_steps=3,
        read_only_limit=99,
        repeat_limit=99,
    )

    result = agent.run("read forever")

    assert result.message == "max steps exceeded", result.message
    assert result.steps == 3, result.steps
    return "hard step cap still terminates when guards are relaxed"


# --------------------------------------------------------------------------- #
# isolation
# --------------------------------------------------------------------------- #


def check_path_isolation(tmp: Path) -> str:
    workspace = tmp / "ws"
    workspace.mkdir()
    (workspace / "keep.txt").write_text("ok\n", encoding="utf-8")
    (tmp / "outside.txt").write_text("TOPSECRET\n", encoding="utf-8")
    (workspace / ".pirl").mkdir()
    (workspace / ".pirl" / "journal.json").write_text("TOPSECRET\n", encoding="utf-8")

    events: List[ToolFinished] = []
    client = ScriptedClient(
        [
            Completion(
                "",
                [
                    _call("read_file", "r1", path="../outside.txt"),
                    _call("read_file", "r2", path=".pirl/journal.json"),
                    _call("write_file", "w1", path=str(tmp / "escaped.txt"), content="x"),
                    _call("bash", "b1", command="cat /etc/passwd"),
                ],
            ),
            _finish(False, "all denied", "f1"),
        ]
    )
    agent = Agent(
        client,
        tools=_registry(workspace),
        max_steps=3,
        on_step=lambda event: events.append(event) if isinstance(event, ToolFinished) else None,
    )

    result = agent.run("escape")

    assert result.outcome == "failure", result.outcome
    assert len(events) == 4, [event.name for event in events]
    assert all(not event.ok for event in events), [(e.name, e.preview) for e in events]
    assert not (tmp / "escaped.txt").exists(), "write escaped the workspace"
    assert "TOPSECRET" not in json.dumps(
        [entry.get("message") for entry in agent._active_session.entries]
    ), "outside content leaked into the transcript"
    assert (workspace / ".pirl" / "journal.json").is_file()
    return "outside read/write, .pirl read and /etc/passwd shell all denied"


# --------------------------------------------------------------------------- #
# cancel + budget
# --------------------------------------------------------------------------- #


def check_cancel_between_steps(tmp: Path) -> str:
    workspace = tmp / "ws"
    workspace.mkdir()
    (workspace / "a.txt").write_text("one\n", encoding="utf-8")
    cancelled = threading.Event()

    def on_step(event) -> None:
        if isinstance(event, ToolFinished):
            cancelled.set()

    responses = [
        Completion("", [_call("list_files", f"c{i}", path=".")]) for i in range(5)
    ]
    client = ScriptedClient(responses)
    agent = Agent(
        client,
        tools=_registry(workspace),
        max_steps=5,
        cancel_event=cancelled,
        on_step=on_step,
    )

    result = agent.run("long task")

    assert result.outcome == "failure", result.outcome
    assert result.message == "cancelled", result.message
    assert len(client.prompts) == 1, f"a second model request was made: {len(client.prompts)}"
    return "cancel event stops before the next model request"


def check_runtime_budget(tmp: Path) -> str:
    workspace = tmp / "ws"
    workspace.mkdir()
    client = ScriptedClient(
        [Completion("", [_call("list_files", "c1", path=".")])], delay=0.05
    )
    agent = Agent(
        client, tools=_registry(workspace), max_runtime_seconds=0.01, max_steps=5
    )

    result = agent.run("slow")

    assert result.outcome == "failure", result.outcome
    assert result.message.startswith("max runtime exceeded"), result.message
    return result.message


# --------------------------------------------------------------------------- #
# provider retry
# --------------------------------------------------------------------------- #


def check_provider_retries_429(tmp: Path) -> str:
    attempts = {"n": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 - stdlib naming
            attempts["n"] += 1
            if attempts["n"] <= 2:
                self.send_response(429)
                self.send_header("Retry-After", "0")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = json.dumps(
                {
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": "ok"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):  # silence the test server
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    saved = {key: os.environ.get(key) for key in ("NO_PROXY", "no_proxy")}
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    os.environ["no_proxy"] = os.environ["NO_PROXY"]
    try:
        client = ChatClient(
            base_url=f"http://127.0.0.1:{server.server_address[1]}",
            api_key="test",
            model="test",
            timeout=5,
        )
        completion = client.complete(
            [{"role": "user", "content": "hi"}], max_retries=2
        )
    finally:
        server.shutdown()
        thread.join(timeout=5)
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    assert completion.text == "ok", completion.text
    assert attempts["n"] == 3, attempts
    return "two 429s retried (Retry-After honoured), third attempt succeeded"


# --------------------------------------------------------------------------- #
# eval-layer guard
# --------------------------------------------------------------------------- #


def check_test_and_pytest_hook_edits_are_guarded(tmp: Path) -> str:
    workspace = tmp / "ws"
    workspace.mkdir()
    (workspace / "test_calc.py").write_text("x = 1\n", encoding="utf-8")
    (workspace / "conftest.py").write_text("# path setup\n", encoding="utf-8")
    patterns = ["test_*.py", *DEFAULT_GUARD]
    before = guarded_digests(workspace, patterns)

    (workspace / "test_calc.py").write_text("x = 2\n", encoding="utf-8")
    (workspace / "conftest.py").write_text("# monkeypatch\n", encoding="utf-8")
    (workspace / "sitecustomize.py").write_text("", encoding="utf-8")

    violations = guard_violations(workspace, patterns, before)

    assert "test_calc.py" in violations
    assert "conftest.py" in violations
    assert "sitecustomize.py" in violations
    return "edited test, edited conftest and injected sitecustomize all flagged"


# --------------------------------------------------------------------------- #
# context / session / git
# --------------------------------------------------------------------------- #


def check_compaction_is_journaled(tmp: Path) -> str:
    workspace = tmp / "ws"
    workspace.mkdir()
    session = SessionManager.create(
        tmp / "session.jsonl", cwd=str(workspace), model="scripted", provider="none"
    )
    for _ in range(10):
        session.append_message({"role": "user", "content": "padding " * 200})
    agent = Agent(
        ScriptedClient([Completion("done", [])]),
        tools=_registry(workspace),
        session=session,
        context_budget=500,
        keep_recent=2,
        summarize=lambda _text: "SUMMARY",
        max_steps=3,
    )

    result = agent.run("summarize please")

    assert result.outcome == "success", (result.outcome, result.message)
    compactions = session.compactions()
    assert compactions, "no compaction entry was appended"
    assert compactions[-1].get("summary") == "SUMMARY"
    return f"context compacted ({len(compactions)} journaled entry)"


def check_session_resume(tmp: Path) -> str:
    workspace = tmp / "ws"
    workspace.mkdir()
    path = tmp / "session.jsonl"
    session = SessionManager.create(
        path, cwd=str(workspace), model="scripted", provider="none"
    )
    first = ScriptedClient([Completion("first answer", [])])
    first_agent = Agent(first, tools=_registry(workspace), session=session)
    assert first_agent.run("first task").outcome == "success"

    reopened = SessionManager.open(path)
    second = ScriptedClient([Completion("second answer", [])])
    second_agent = Agent(second, tools=_registry(workspace), session=reopened)
    result = second_agent.run("second task")

    assert result.outcome == "success", result.outcome
    prompt = json.dumps(second.prompts[0], ensure_ascii=False)
    assert "first task" in prompt and "first answer" in prompt, "prior context missing"
    assert len(reopened.entries) > len(session.entries)
    return "reopened session replays prior task and answer"


def check_git_restore(tmp: Path) -> str:
    workspace = tmp / "repo"
    workspace.mkdir()

    def git(*args: str) -> None:
        subprocess.run(
            ["git", *args],
            cwd=workspace,
            check=True,
            capture_output=True,
            text=True,
        )

    git("init", "-q")
    git("config", "user.email", "selfcheck@example.invalid")
    git("config", "user.name", "selfcheck")
    target = workspace / "a.txt"
    target.write_text("base\n", encoding="utf-8")
    git("add", "a.txt")
    git("commit", "-q", "-m", "base")

    target.write_text("pre-run dirty\n", encoding="utf-8")
    snap = snapshot(workspace)
    assert snap is not None, "snapshot returned None for a git repo"

    target.write_text("agent change\n", encoding="utf-8")
    restore(workspace, snap)

    assert target.read_text(encoding="utf-8") == "pre-run dirty\n"
    return "restore returns to the pre-run dirty tree"


# --------------------------------------------------------------------------- #
# registry / runner
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Check:
    name: str
    tags: Tuple[str, ...]
    func: Callable[[Path], str]


CHECKS: Tuple[Check, ...] = (
    Check("verify.rejects_false_finish", ("verify",), check_verify_rejects_false_finish),
    Check("verify.accepts_true_finish", ("verify",), check_verify_accepts_true_finish),
    Check("loop.repeated_tool_call", ("loop", "guard"), check_repeated_tool_call_guard),
    Check("loop.step_cap", ("loop", "guard"), check_step_cap_still_works),
    Check("isolation.path_escape", ("isolation",), check_path_isolation),
    Check("cancel.between_steps", ("cancel",), check_cancel_between_steps),
    Check("budget.max_runtime", ("budget",), check_runtime_budget),
    Check("retry.provider_429", ("retry",), check_provider_retries_429),
    Check("eval.guard_detects_edits", ("eval", "guard"), check_test_and_pytest_hook_edits_are_guarded),
    Check("context.compaction", ("context",), check_compaction_is_journaled),
    Check("resume.session", ("resume",), check_session_resume),
    Check("git.restore", ("git", "resume"), check_git_restore),
)


def run_checks(
    only: Sequence[str] = (), tags: Sequence[str] = ()
) -> List[CheckResult]:
    """Run the selected checks; empty selection means all."""
    selectors = {*only, *tags}
    results: List[CheckResult] = []
    for check in CHECKS:
        if selectors and check.name not in selectors and not selectors.intersection(check.tags):
            continue
        with tempfile.TemporaryDirectory(prefix=f"pirl-selfcheck-{check.name}-") as raw:
            try:
                detail = check.func(Path(raw)) or ""
                results.append(CheckResult(check.name, check.tags, True, str(detail)))
            except Exception as error:  # noqa: BLE001 - one failure must not stop the sweep
                results.append(
                    CheckResult(
                        check.name,
                        check.tags,
                        False,
                        f"{type(error).__name__}: {error}",
                    )
                )
    return results


def print_results(results: Sequence[CheckResult]) -> None:
    width = max((len(result.name) for result in results), default=20)
    print(f"{'check':{width}}  {'result':6} detail")
    print("-" * (width + 60))
    for result in results:
        print(
            f"{result.name:{width}}  {'PASS' if result.passed else 'FAIL':6} "
            f"{result.detail[:80]}"
        )
    failed = sum(1 for result in results if not result.passed)
    print("-" * (width + 60))
    print(f"{len(results)} check(s), {len(results) - failed} passed, {failed} failed")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="eval.selfcheck", description="Zero-token agent harness self-checks"
    )
    parser.add_argument("--only", action="append", default=[], help="check name or tag")
    parser.add_argument("--tag", action="append", default=[], help="tag filter")
    parser.add_argument("--list", action="store_true", help="list checks and exit")
    parser.add_argument("--json", action="store_true", help="emit JSON results")
    args = parser.parse_args(argv)

    if args.list:
        for check in CHECKS:
            print(f"{check.name:32} tags={','.join(check.tags)}")
        return 0

    results = run_checks(args.only, args.tag)
    if not results:
        print("no checks matched", file=sys.stderr)
        return 2
    if args.json:
        print(
            json.dumps(
                [
                    {
                        "name": result.name,
                        "tags": list(result.tags),
                        "passed": result.passed,
                        "detail": result.detail,
                    }
                    for result in results
                ],
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print_results(results)
    return 0 if all(result.passed for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
