"""Command-line helper for inspecting skills, discovery, and the lifecycle.

Usage::

    python -m pirl scan DIR [--source path] [--no-ignore]
    python -m pirl prompt DIR [--file-read-tool read]
    python -m pirl expand DIR SKILL_NAME [ARGS...]

    python -m pirl init [ROOT]
    python -m pirl ls [ROOT] [--status active]
    python -m pirl activate NAME [ROOT] --reason "..." [--reviewer "..."]
    python -m pirl retire NAME [ROOT] --reason "..."
    python -m pirl verify DIR

    python -m pirl run "TASK" [--cwd DIR] [--max-steps N]
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import List, Optional

from . import ui
from .commands import expand_skill_command
from .lifecycle import SkillStore
from .prompt import format_skills_for_prompt
from .proposal import Proposal, verify
from .plugins.skills import Skill, discover_skills

# TEMPORARY runtime guard: cap a single run at 20 model steps.
# Override with ``--max-steps N``; ``--max-steps 0`` disables the cap entirely.
# Remove when per-run step budgeting lands.
TEMP_MAX_STEPS = 20


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pirl", description="Skill system")
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="discover skills in a directory")
    scan.add_argument("directory")
    scan.add_argument("--source", default="path")
    scan.add_argument("--no-ignore", action="store_true", help="do not honour ignore files")

    prompt = sub.add_parser("prompt", help="render the <available_skills> block")
    prompt.add_argument("directory")
    prompt.add_argument("--source", default="path")
    prompt.add_argument(
        "--file-read-tool", choices=["read", "bash", "indirect"], default="read"
    )

    expand = sub.add_parser("expand", help="expand /skill:name args")
    expand.add_argument("directory")
    expand.add_argument("skill_name")
    expand.add_argument("args", nargs="*")

    init = sub.add_parser("init", help="initialise a skills store (active/candidate/retired)")
    init.add_argument("root", nargs="?", default=None)

    ls = sub.add_parser("ls", help="list registry records")
    ls.add_argument("root", nargs="?", default=None)
    ls.add_argument("--status", choices=["draft", "candidate", "active", "retired"])

    activate = sub.add_parser("activate", help="candidate -> active (human-in-the-loop)")
    activate.add_argument("name")
    activate.add_argument("root", nargs="?", default=None)
    activate.add_argument("--reviewer", default="")
    activate.add_argument("--reason", default="")

    retire = sub.add_parser("retire", help="active -> retired")
    retire.add_argument("name")
    retire.add_argument("root", nargs="?", default=None)
    retire.add_argument("--reason", default="")

    reject = sub.add_parser("reject", help="reject a candidate (candidate -> retired)")
    reject.add_argument("name")
    reject.add_argument("root", nargs="?", default=None)
    reject.add_argument("--reason", default="")

    review = sub.add_parser("review", help="interactively review candidate skills")
    review.add_argument("root", nargs="?", default=None)

    verify_cmd = sub.add_parser("verify", help="run a proposal directory's held-out tests")
    verify_cmd.add_argument("directory")
    verify_cmd.add_argument(
        "--independent",
        action="store_true",
        help="also run the evaluator-owned case bank and the regression baseline",
    )
    verify_cmd.add_argument("--root", default=None, help="skills store root")

    audit_cmd = sub.add_parser("audit", help="statically scan a skill directory for danger")
    audit_cmd.add_argument("directory")

    versions_cmd = sub.add_parser("versions", help="list pinned snapshots of a skill")
    versions_cmd.add_argument("name")
    versions_cmd.add_argument("root", nargs="?", default=None)

    rollback_cmd = sub.add_parser(
        "rollback", help="restore a previously verified skill version"
    )
    rollback_cmd.add_argument("name")
    rollback_cmd.add_argument("root", nargs="?", default=None)
    rollback_cmd.add_argument("--to-version", type=int, default=None)
    rollback_cmd.add_argument("--reviewer", default="")
    rollback_cmd.add_argument("--reason", default="")

    cases_cmd = sub.add_parser(
        "cases", help="manage evaluator-owned acceptance cases (the promotion exam)"
    )
    cases_sub = cases_cmd.add_subparsers(dest="cases_command", required=True)
    cases_ls = cases_sub.add_parser("ls", help="show a skill's independent case bank")
    cases_ls.add_argument("name")
    cases_ls.add_argument("root", nargs="?", default=None)
    cases_add = cases_sub.add_parser("add", help="write independent cases from a file")
    cases_add.add_argument("name")
    cases_add.add_argument("--from", dest="source", required=True,
                           help="*.jsonl (input/expected) or a dir of case_N.{in,out}")
    cases_add.add_argument("--author", required=True, help="who authored these cases")
    cases_add.add_argument("--origin", default="human",
                           choices=["human", "ci", "reviewed", "fixture"])
    cases_add.add_argument("--notes", default="")
    cases_add.add_argument("root", nargs="?", default=None)

    runs_cmd = sub.add_parser("runs", help="list recorded runs in a workspace")
    runs_cmd.add_argument("--cwd", default=".")

    show = sub.add_parser("show", help="print one recorded run as JSON")
    show.add_argument("run_id")
    show.add_argument("--cwd", default=".")

    search = sub.add_parser("search", help="search recorded runs")
    search.add_argument("query")
    search.add_argument("--cwd", default=".")

    fork = sub.add_parser(
        "fork", help="copy a session path into a new session file (a new chain)"
    )
    fork.add_argument("source", help="session JSONL to fork")
    fork.add_argument("target", help="new session JSONL (must not exist)")
    fork.add_argument(
        "--from",
        dest="from_entry",
        default=None,
        help="entry id to continue from (default: the source head)",
    )

    gc = sub.add_parser(
        "gc", help="report (or delete) object-store blobs no session references"
    )
    gc.add_argument("--cwd", default=".")
    gc.add_argument("--apply", action="store_true", help="delete orphans (default: dry run)")

    chat = sub.add_parser("chat", help="interactive REPL over the agent loop")
    chat.add_argument("--cwd", default=".")
    chat.add_argument("--max-steps", type=int, default=TEMP_MAX_STEPS)
    chat.add_argument("--verify", default=None, help="gate finish(success=true) on this command")
    chat.add_argument("--no-bash", action="store_true", help="disable shell execution")
    chat.add_argument(
        "--no-network",
        action="store_true",
        help="sandbox only: cut network access (default already disabled)",
    )
    chat.add_argument(
        "--allow-unsafe-execution",
        action="store_true",
        help="allow chat to run without bubblewrap (host permissions)",
    )
    chat.add_argument("--session", default=None, help="resume an existing session JSONL")

    run = sub.add_parser("run", help="run one task in a workspace")
    run.add_argument("task")
    run.add_argument("--cwd", default=".")
    run.add_argument(
        "--max-steps",
        type=int,
        default=TEMP_MAX_STEPS,
        help=(
            f"hard cap on model steps per run (temporary default: {TEMP_MAX_STEPS}); "
            "0 disables the cap"
        ),
    )
    run.add_argument(
        "--no-progress-limit",
        type=int,
        default=None,
        help="turns without file/test progress before the loop guard trips (default 3)",
    )
    run.add_argument("--max-total-tokens", type=int, default=None)
    run.add_argument("--max-runtime-seconds", type=float, default=None)
    run.add_argument("--max-tool-calls", type=int, default=None)
    run.add_argument("--max-cost-usd", type=float, default=None)
    run.add_argument("--input-cost-per-1k", type=float, default=None)
    run.add_argument("--output-cost-per-1k", type=float, default=None)
    run.add_argument("--cache-hit-cost-per-1k", type=float, default=None)
    run.add_argument(
        "--no-bash",
        action="store_true",
        help=(
            "disable shell execution entirely; this is the only execution tool, "
            "so nothing can run without it"
        ),
    )
    run.add_argument(
        "--allow-bash",
        action="store_true",
        help="deprecated no-op: bash is the only execution tool and is enabled by default",
    )
    run.add_argument(
        "--executor",
        default="auto",
        help=(
            "execution backend: auto (bwrap sandbox, fail if unavailable), "
            "sandbox (bwrap, fail if unavailable), direct, none, or a plugin name"
        ),
    )
    run.add_argument(
        "--no-network",
        action="store_true",
        help="sandbox only: cut network access (default already disabled)",
    )
    run.add_argument(
        "--allow-unsafe-execution",
        action="store_true",
        help="allow --executor auto to fall back to direct host execution",
    )
    run.add_argument(
        "--approval",
        choices=["on-request", "auto", "never"],
        default=None,
        help=(
            "approval policy for backend-mediated execution (default: auto inside "
            "the sandbox, on-request for host execution); not a sandbox by itself"
        ),
    )
    run.add_argument(
        "--verify",
        default=None,
        help="command to deterministically verify a finish(success=true)",
    )
    run.add_argument(
        "--session",
        default=None,
        help="resume an existing session JSONL instead of starting a new one",
    )
    run.add_argument(
        "--context-window",
        type=int,
        default=None,
        help="model context window in tokens (enables reserve-based compaction)",
    )
    run.add_argument(
        "--context-budget",
        type=int,
        default=None,
        help=(
            "tokens that trigger compaction when --context-window is unknown "
            "(default: 24000; the window minus reserve wins when both are set)"
        ),
    )
    run.add_argument(
        "--keep-recent-tokens",
        type=int,
        default=None,
        help="tokens to keep verbatim when compacting (default: 20000)",
    )
    run.add_argument(
        "--summarizer-model",
        default=None,
        help="separate (cheaper/faster) model for compaction summaries",
    )
    run.add_argument(
        "--no-stream",
        action="store_true",
        help="disable incremental streaming of model output",
    )

    restore_cmd = sub.add_parser(
        "restore", help="rollback workspace to a run's pre-run git snapshot"
    )
    restore_cmd.add_argument("run_id")
    restore_cmd.add_argument("--cwd", default=".")

    return parser


def _discover(directory: str, source: str, respect_ignore: bool) -> tuple[List[Skill], list]:
    result = discover_skills(directory, source, respect_ignore=respect_ignore)
    return result.skills, result.diagnostics


def _cmd_scan(args: argparse.Namespace) -> int:
    skills, diagnostics = _discover(args.directory, args.source, not args.no_ignore)
    for skill in skills:
        print(f"{skill.name}\t{skill.source}\t{skill.path}")
    for diagnostic in diagnostics:
        print(f"[{diagnostic.type}] {diagnostic.message} ({diagnostic.path})", file=sys.stderr)
    print(f"\n{len(skills)} skill(s), {len(diagnostics)} diagnostic(s)", file=sys.stderr)
    return 0


def _cmd_prompt(args: argparse.Namespace) -> int:
    skills, diagnostics = _discover(args.directory, args.source, True)
    output = format_skills_for_prompt(skills, file_read_tool=args.file_read_tool)
    if output:
        print(output)
    for diagnostic in diagnostics:
        print(f"[{diagnostic.type}] {diagnostic.message} ({diagnostic.path})", file=sys.stderr)
    return 0


def _cmd_expand(args: argparse.Namespace) -> int:
    skills, _diagnostics = _discover(args.directory, "path", True)
    text = f"/skill:{args.skill_name}"
    if args.args:
        text += " " + " ".join(args.args)
    print(expand_skill_command(text, skills))
    return 0


def _store(args: argparse.Namespace) -> SkillStore:
    return SkillStore(args.root)


def _cmd_init(args: argparse.Namespace) -> int:
    store = SkillStore(args.root)
    print(f"initialised store at {store.root}")
    return 0


def _cmd_ls(args: argparse.Namespace) -> int:
    store = _store(args)
    records = store.records(status=args.status)
    for record in records:
        rate = record.success_rate
        print(
            f"{record.status:<10} {record.name:<24} v{record.version} "
            f"retrievals={record.retrievals} adoptions={record.adoptions} "
            f"failures={record.failures} success_rate={rate:.2f}"
        )
    print(f"\n{len(records)} record(s)", file=sys.stderr)
    return 0


def _cmd_activate(args: argparse.Namespace) -> int:
    from .lifecycle import SkillIntegrityError
    from .skill_audit import UnsafeSkillError

    store = _store(args)
    try:
        record = store.activate(args.name, reviewer=args.reviewer, reason=args.reason)
    except (FileNotFoundError, SkillIntegrityError, UnsafeSkillError) as error:
        print(f"pirl: {error}", file=sys.stderr)
        return 1
    print(f"activated {record.name} -> active (reviewer={record.reviewer or '-'})")
    return 0


def _cmd_retire(args: argparse.Namespace) -> int:
    store = _store(args)
    record = store.retire(args.name, reason=args.reason)
    print(f"retired {record.name} -> retired (reason={record.retire_reason or '-'})")
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    proposal = Proposal.from_dir(args.directory)

    if getattr(args, "independent", False):
        from .skill_eval import SkillEvaluator

        report = SkillEvaluator(SkillStore(getattr(args, "root", None))).evaluate(
            proposal, args.directory
        )
        for finding in report.audit_findings():
            print(f"  audit: {finding}", file=sys.stderr)
        for case in report.cases:
            mark = "PASS" if case.passed else "FAIL"
            print(f"[{mark}] independent case {case.case_index}")
            if not case.passed:
                print(f"  expected: {case.expected!r}")
                print(f"  actual:   {case.actual!r}")
        for case in report.regressions:
            if not case.passed:
                print(f"[REGRESSION] baseline case {case.case_index}")
                print(f"  expected: {case.expected!r}")
                print(f"  actual:   {case.actual!r}")
        print(
            f"\n{'PASSED' if report.passed else 'FAILED'}: "
            f"{report.reason or f'all {report.bank_size} independent cases passed'}"
            f" (bank={report.bank_size}, min={report.min_cases}, "
            f"baseline=v{report.baseline_version or '-'})",
            file=sys.stderr,
        )
        return 0 if report.passed else 1

    result = verify(proposal)
    for case in result.results:
        mark = "PASS" if case.passed else "FAIL"
        print(f"[{mark}] case_{case.case_index}")
        if not case.passed:
            print(f"  expected: {case.expected!r}")
            print(f"  actual:   {case.actual!r}")
            if case.error:
                print(f"  error:    {case.error}")
    print(
        f"\n{'PASSED' if result.passed else 'FAILED'}: {result.reason or 'all held-out tests passed'}",
        file=sys.stderr,
    )
    return 0 if result.passed else 1


def _cmd_reject(args: argparse.Namespace) -> int:
    store = _store(args)
    record = store.reject_candidate(args.name, reason=args.reason)
    print(f"rejected {record.name} -> retired (reason={record.retire_reason or '-'})")
    return 0


def _candidate_prompt(store: SkillStore, name: str) -> str:
    """Show one candidate and ask the user; returns activate/reject/skip."""
    skill_md = store.candidate_dir / name / "SKILL.md"
    try:
        body = skill_md.read_text(encoding="utf-8")
    except OSError:
        body = "(unreadable)"
    print(f"\n--- candidate skill「{name}」---", file=sys.stderr)
    print(body[:2000], file=sys.stderr)
    print(f"\n(full file: {skill_md})", file=sys.stderr)
    return ui.select(
        f"Review candidate「{name}」:",
        {"a": "activate", "r": "reject", "s": "skip"},
        default="s",
    )


def _cmd_review(args: argparse.Namespace) -> int:
    store = _store(args)
    candidates = store.records(status="candidate")
    if not candidates:
        print("no candidate skills", file=sys.stderr)
        return 0
    for record in candidates:
        action = _candidate_prompt(store, record.name)
        if action == "activate":
            from .lifecycle import SkillIntegrityError
            from .skill_audit import UnsafeSkillError

            try:
                store.activate(record.name, reason="approved via review")
            except (FileNotFoundError, SkillIntegrityError, UnsafeSkillError) as error:
                print(f"pirl: {error}", file=sys.stderr)
                continue
            print(f"activated {record.name}", file=sys.stderr)
        elif action == "reject":
            store.reject_candidate(record.name, reason="rejected via review")
            print(f"rejected {record.name}", file=sys.stderr)
    return 0


def _cmd_audit(args: argparse.Namespace) -> int:
    from pathlib import Path

    from .skill_audit import audit_skill

    report = audit_skill(Path(args.directory).expanduser())
    for finding in report.findings:
        print(finding.as_text())
    if not report.findings:
        print("no findings")
    print(f"digest: {report.digest}")
    print(
        f"\n{'SAFE' if report.passed else 'UNSAFE'}: "
        f"{len(report.blocked)} blocking / {len(report.warnings)} warning finding(s)",
        file=sys.stderr,
    )
    return 0 if report.passed else 1


def _cmd_versions(args: argparse.Namespace) -> int:
    store = SkillStore(args.root)
    record = store.get(args.name)
    manifests = store.version_manifests(args.name)
    if not manifests:
        print(f"no version snapshots for {args.name!r}", file=sys.stderr)
        return 1
    for manifest in manifests:
        marker = "*" if record is not None and record.version == int(manifest.get("version", 0)) else " "
        print(
            f"{marker} v{manifest.get('version')}\t"
            f"{str(manifest.get('digest', ''))[:12]}\t"
            f"cases={len(manifest.get('cases', []) or [])}\t"
            f"{manifest.get('source', '')}\t{manifest.get('created_at', '')}"
        )
    if record is not None:
        print(
            f"\n{record.name}: status={record.status} pinned=v{record.version} "
            f"digest={record.digest[:12]}… previous=v{record.previous_version}",
            file=sys.stderr,
        )
    return 0


def _cmd_rollback(args: argparse.Namespace) -> int:
    from .lifecycle import SkillIntegrityError
    from .skill_audit import UnsafeSkillError

    store = SkillStore(args.root)
    try:
        record = store.rollback(
            args.name,
            args.to_version,
            reviewer=args.reviewer,
            reason=args.reason,
        )
    except (FileNotFoundError, ValueError, SkillIntegrityError, UnsafeSkillError) as error:
        print(f"pirl: {error}", file=sys.stderr)
        return 1
    print(
        f"rolled back {record.name} to v{record.version} "
        f"(from v{record.rolled_back_from}, digest={record.digest[:12]}…)"
    )
    return 0


def _cmd_cases(args: argparse.Namespace) -> int:
    from .skill_eval import CaseBankError, IndependentCaseBank, load_cases_from_path

    store = SkillStore(args.root)
    bank = IndependentCaseBank(store.evaluator_dir)

    if args.cases_command == "ls":
        try:
            banked = bank.load(args.name)
        except CaseBankError as error:
            print(f"pirl: {error}", file=sys.stderr)
            return 1
        print(
            f"{banked.name}: {len(banked.cases)} case(s), origin={banked.origin}, "
            f"author={banked.author}, created_at={banked.manifest.get('created_at', '-')}"
        )
        for index, case in enumerate(banked.cases, 1):
            print(f"  case_{index}: {case.input!r} -> {case.expected!r}")
        return 0

    try:
        cases = load_cases_from_path(args.source)
        path = bank.save(
            args.name,
            cases,
            author=args.author,
            origin=args.origin,
            notes=args.notes,
        )
    except (CaseBankError, OSError, ValueError) as error:
        print(f"pirl: {error}", file=sys.stderr)
        return 2
    print(f"saved {len(cases)} independent case(s) for {args.name!r} -> {path}")
    return 0


def _cmd_restore(args: argparse.Namespace) -> int:
    from pathlib import Path
    from .plugins.git_safety import GitSnapshot, restore
    from .run_history import RunStore

    workspace = Path(args.cwd).expanduser().resolve()
    record = RunStore(workspace).read_run(args.run_id)
    if record is None or record.git is None:
        print(f"no git snapshot for run {args.run_id}", file=sys.stderr)
        return 1
    snap = GitSnapshot.from_dict(record.git)
    if not ui.confirm(
        f"restore workspace to {snap.head[:8]}? This discards uncommitted changes.",
        default=False,
    ):
        print("cancelled", file=sys.stderr)
        return 1
    restore(workspace, snap)
    print(f"restored to {snap.head[:8]}", file=sys.stderr)
    return 0


_CHAT_COMMANDS = {
    "/help": "help",
    "/?": "help",
    "/exit": "exit",
    "/quit": "exit",
    "/new": "new",
    "/skills": "skills",
    "/cwd": "cwd",
}


def _load_environment(workspace, *, package_root=None) -> list:
    """Load ``.env`` from the launch dir, the task workspace, and the checkout.

    ``pirl`` is usually started from the repository under work, so a single
    ``.env`` next to the pirl checkout must not require ``cd ~/pirl``. Keys
    already present in the environment (or in an earlier file) win.
    """
    from pathlib import Path

    from .env import load_dotenv

    root = (
        Path(package_root).expanduser()
        if package_root is not None
        else Path(__file__).resolve().parent.parent
    )
    candidates = [Path.cwd() / ".env", Path(workspace) / ".env", root / ".env"]
    for path in candidates:
        load_dotenv(path)
    return candidates


def _chat_command(line: str) -> tuple[str, str]:
    """Classify one REPL line: (kind, payload). ``kind`` is prompt or a command."""
    stripped = line.strip()
    if not stripped.startswith("/"):
        return "prompt", stripped
    name, _, rest = stripped.partition(" ")
    return _CHAT_COMMANDS.get(name, "unknown"), rest.strip()


def _render_chat_event(event: object, *, color: bool = True) -> str:
    from .agent import FinishCalled, ToolCalled, ToolFinished
    from .render import finish_line, result_line, tool_line

    match event:
        case ToolCalled(name, arguments):
            return tool_line(name, arguments, enabled=color)
        case ToolFinished(name, ok, preview):
            return result_line(ok, preview, enabled=color)
        case FinishCalled(arguments):
            return finish_line(arguments[:200], enabled=color)
        case _:
            return ""


def _cmd_chat(args: argparse.Namespace) -> int:
    import time
    from pathlib import Path

    from .agent import Agent
    from .llm import LLMConfigError, LLMError, client_from_env
    from .plugins.memory import read_memory
    from .plugins.skills import discover_skills
    from .render import (
        MarkdownRenderer,
        paint,
        status_line,
        thinking_prefix,
        thinking_text,
    )
    from .sandbox import BwrapExecutor, sandbox_network_enabled
    from .session import SessionManager, default_session_path
    from .tools import ExecutionPolicy, ToolRegistry, builtin_tools

    workspace = Path(args.cwd).expanduser().resolve()
    if not workspace.is_dir():
        print(f"pirl: not a directory: {workspace}", file=sys.stderr)
        return 2
    env_candidates = _load_environment(workspace)
    try:
        client = client_from_env()
    except LLMConfigError as error:
        print(f"pirl: {error}", file=sys.stderr)
        print("set PIRL_BASE_URL / PIRL_API_KEY / PIRL_MODEL (see README)", file=sys.stderr)
        print(
            "looked for .env in: "
            + ", ".join(str(path) for path in env_candidates),
            file=sys.stderr,
        )
        return 2

    store = SkillStore()
    skills = list(store.load_active_skills().skills)
    known = {skill.name for skill in skills}
    for skill in discover_skills(workspace / ".pirl" / "skills", "project").skills:
        if skill.name not in known:
            skills.append(skill)
            known.add(skill.name)
    skills_block = ", ".join(skill.name for skill in skills) or "(none)"

    read_roots = (store.active_dir, workspace / ".pirl" / "skills")
    sandbox_name = "direct (no isolation)"
    chat_executor = None
    if BwrapExecutor.available():
        chat_executor = BwrapExecutor(
            workspace,
            network=sandbox_network_enabled(
                False if getattr(args, "no_network", False) else None
            ),
            read_roots=read_roots,
        )
        sandbox_name = (
            f"bwrap (network {'shared' if chat_executor.network else 'unshared'})"
        )
    elif not args.no_bash and not args.allow_unsafe_execution:
        print(
            "pirl: bubblewrap is unavailable; refusing unsandboxed chat execution "
            "(use --allow-unsafe-execution or --no-bash)",
            file=sys.stderr,
        )
        return 2
    registry = ToolRegistry(
        workspace,
        builtin_tools(),
        policy=ExecutionPolicy(allow_bash=not args.no_bash),
        executor=chat_executor,
        read_roots=read_roots,
    )
    max_steps = None if not args.max_steps or args.max_steps <= 0 else int(args.max_steps)
    streamed: list[str] = []
    renderer = MarkdownRenderer(sys.stdout)
    color = renderer.color
    thinking = {"open": False}

    def close_thinking() -> None:
        if thinking["open"]:
            print(file=sys.stderr, flush=True)
            thinking["open"] = False

    def emit_text(chunk: str) -> None:
        if chunk:
            close_thinking()
            streamed.append(chunk)
            renderer.feed(chunk)

    def emit_reasoning(chunk: str) -> None:
        if not chunk:
            return
        if not thinking["open"]:
            print(thinking_prefix(enabled=color), end="", file=sys.stderr, flush=True)
            thinking["open"] = True
        print(thinking_text(chunk, enabled=color), end="", file=sys.stderr, flush=True)

    def emit_step(event: object) -> None:
        close_thinking()
        rendered = _render_chat_event(event, color=color)
        if rendered:
            print(rendered, file=sys.stderr, flush=True)

    def build(session_path):
        session = SessionManager.create(
            session_path,
            cwd=workspace,
            model=str(getattr(client, "model", "") or ""),
            provider=str(getattr(client, "base_url", "") or ""),
        )
        agent = Agent(
            client,
            skills=skills,
            tools=registry,
            skill_store=store,
            memory=read_memory(workspace),
            session=session,
            max_steps=max_steps,
            verify_command=args.verify,
            stream=True,
            on_text=emit_text,
            on_reasoning=emit_reasoning,
            on_step=emit_step,
        )
        return session, agent

    if args.session:
        session_path = Path(args.session).expanduser().resolve()
        if not session_path.is_file():
            print(f"pirl: session not found: {session_path}", file=sys.stderr)
            return 2
        session = SessionManager.open(session_path, cwd=workspace)
        agent = Agent(
            client,
            skills=skills,
            tools=registry,
            skill_store=store,
            memory=read_memory(workspace),
            session=session,
            max_steps=max_steps,
            verify_command=args.verify,
            stream=True,
            on_text=emit_text,
            on_reasoning=emit_reasoning,
            on_step=emit_step,
        )
    else:
        session_path = default_session_path(workspace)
        session, agent = build(session_path)

    def dim(text: str) -> str:
        from .render import paint

        return paint(text, "gray", enabled=color)

    print(
        f"{paint('pirl', 'bold', 'cyan', enabled=color)} chat | {dim('model=' + str(getattr(client, 'model', '?')))}"
        f" | {dim('cwd=' + str(workspace))}\n"
        f"{dim('tools: ' + ', '.join(spec.name for spec in registry.specs()))}\n"
        f"{dim('sandbox: ' + sandbox_name)}\n"
        f"{dim('skills: ' + skills_block)}\n"
        f"{dim('session: ' + str(session_path))}\n"
        f"{dim('commands: /help /skills /cwd /new /exit')}",
        file=sys.stderr,
    )

    while True:
        try:
            line = input("\n" + paint("pirl> ", "cyan", "bold", enabled=color))
        except EOFError:
            print()
            return 0
        except KeyboardInterrupt:
            print()
            continue

        kind, payload = _chat_command(line)
        if kind == "exit":
            return 0
        if kind == "new":
            session_path = default_session_path(workspace)
            session, agent = build(session_path)
            print(f"new session: {session_path}", file=sys.stderr)
            continue
        if kind == "help":
            print(
                "输入任务直接回车开始；/skills 列出技能；/cwd 显示工作区；"
                "/new 新会话；/exit 退出。Ctrl-C 取消当前轮。",
                file=sys.stderr,
            )
            continue
        if kind == "skills":
            print(skills_block, file=sys.stderr)
            continue
        if kind == "cwd":
            print(str(workspace), file=sys.stderr)
            continue
        if kind == "unknown":
            print("未知命令，/help 查看可用命令", file=sys.stderr)
            continue
        if not payload:
            continue

        streamed.clear()
        started = time.monotonic()
        try:
            result = agent.run(payload)
        except KeyboardInterrupt:
            print("\n[interrupted]", file=sys.stderr)
            continue
        except LLMError as error:
            print(f"\npirl: {error}", file=sys.stderr)
            continue
        except Exception as error:  # noqa: BLE001 - a REPL must not die on one turn
            print(f"\npirl: {error}", file=sys.stderr)
            continue
        renderer.flush()
        close_thinking()
        if result.answer.strip() and result.answer.strip() not in "".join(streamed):
            renderer.feed(result.answer + "\n")
            renderer.flush()
        elapsed = time.monotonic() - started
        print(
            status_line(
                f"[{result.outcome}] {result.steps} steps · "
                f"{result.usage.total_tokens} tokens · {elapsed:.1f}s · {session_path.name}",
                enabled=color,
            ),
            file=sys.stderr,
        )


def _cmd_run(args: argparse.Namespace) -> int:
    from pathlib import Path

    from .agent import Agent, FinishCalled, StepStart, ToolCalled, ToolFinished
    from .generate import generator_from_client
    from .harness import TaskHarness, TaskSpec
    from .lifecycle import SkillStore
    from .llm import ChatClient, LLMConfigError, LLMError, client_from_env
    from .render import MarkdownRenderer, result_line
    from .plugins.self_generation import SelfGenLoop
    from .skill_eval import SkillEvaluator
    from .plugins.skill_learning import FailureCandidateStore, SkillLearningPlugin
    from .plugins.memory import read_memory
    from .plugins.skills import discover_skills
    from .execution import ApprovalExecutor, PolicyExecutor, builtin_executor_registry
    from .session import SessionManager, default_session_path
    from .tools import ExecutionPolicy, ToolRegistry, builtin_tools
    from .sandbox import BwrapExecutor, sandbox_network_enabled

    def render_step(event) -> str:
        match event:
            case StepStart(step, max_steps):
                return (
                    f"[step {step}/{max_steps}] asking model..."
                    if max_steps is not None
                    else f"[step {step}] asking model..."
                )
            case ToolCalled(name, arguments):
                return f"  → {name} {arguments}"
            case ToolFinished(name, ok, preview):
                return result_line(ok, preview)
            case FinishCalled(arguments):
                return f"  → finish({arguments})"
            case _:
                return str(event)

    workspace = Path(args.cwd).expanduser().resolve()
    if args.verify and (args.no_bash or args.executor == "none"):
        print(
            "pirl: --verify needs process execution; it cannot run with "
            "--no-bash or --executor none",
            file=sys.stderr,
        )
        return 2
    env_candidates = _load_environment(workspace)
    try:
        client = client_from_env()
    except LLMConfigError as error:
        print(f"pirl: {error}", file=sys.stderr)
        print("set PIRL_BASE_URL / PIRL_API_KEY / PIRL_MODEL (see README)", file=sys.stderr)
        print(
            "looked for .env in: "
            + ", ".join(str(path) for path in env_candidates),
            file=sys.stderr,
        )
        return 2

    store = SkillStore()
    skills = list(store.load_active_skills().skills)
    # project-local skills: any SKILL.md under <cwd>/.pirl/skills (deduped by name)
    active_names = {s.name for s in skills}
    for skill in discover_skills(workspace / ".pirl" / "skills", "project").skills:
        if skill.name not in active_names:
            skills.append(skill)
            active_names.add(skill.name)

    # One execution tool (bash), enabled by default like pi/dsh. The old
    # ``--allow-bash`` opt-in is kept as an accepted no-op.
    execution_policy = ExecutionPolicy(allow_bash=not args.no_bash)
    executors = builtin_executor_registry()
    if BwrapExecutor.available():
        sandbox_network = sandbox_network_enabled(
            False if getattr(args, "no_network", False) else None
        )
        executors.register(
            "bwrap",
            lambda root: BwrapExecutor(
                root,
                network=sandbox_network,
                read_roots=(store.active_dir, root / ".pirl" / "skills"),
            ),
        )
    executor_name = args.executor
    if executor_name in ("auto", "sandbox"):
        if "bwrap" in executors.names():
            executor_name = "bwrap"
        elif executor_name == "sandbox":
            print(
                "pirl: sandbox requested but bubblewrap is unavailable "
                "(install bubblewrap or use --executor direct)",
                file=sys.stderr,
            )
            return 2
        elif getattr(args, "allow_unsafe_execution", False):
            print(
                "pirl: sandbox unavailable; explicitly allowing unsandboxed execution",
                file=sys.stderr,
            )
            executor_name = "direct"
        else:
            print(
                "pirl: sandbox unavailable (bwrap not installed); refusing unsandboxed execution "
                "(use --executor direct or --allow-unsafe-execution)",
                file=sys.stderr,
            )
            return 2
    if executor_name not in executors.names():
        try:
            executors.load_entry_point(executor_name)
        except (TypeError, ValueError) as error:
            print(f"pirl: cannot load executor plugin: {error}", file=sys.stderr)
            return 2
    try:
        executor = executors.create(executor_name, workspace)
    except ValueError as error:
        print(f"pirl: {error}", file=sys.stderr)
        return 2
    approval_mode = args.approval or (
        "auto" if executor_name == "bwrap" else "on-request"
    )
    executor = ApprovalExecutor(
        executor,
        approval_mode,
        lambda request: ui.confirm(
            "Allow process execution?\n"
            f"  backend: {executor.info.name}\n"
            f"  cwd: {request.workspace}\n"
            f"  argv: {request.argv!r}\n"
            + (f"  reason: {request.reason}\n" if request.reason else ""),
            default=False,
        ),
    )
    executor = PolicyExecutor(
        executor, lambda request: execution_policy.check_exec(request.argv)
    )
    registry = ToolRegistry(
        workspace,
        builtin_tools(),
        policy=execution_policy,
        executor=executor,
        # Skills live outside the workspace (global store) or under
        # ``<workspace>/.pirl/skills`` (project store); both are read-only roots
        # so the model can actually open a skill body it was told about.
        read_roots=(store.active_dir, workspace / ".pirl" / "skills"),
    )
    # A model-generated proposal may only run its own examples as a basic
    # smoke test. Promotion requires an evaluator-owned verifier; without one
    # it is deliberately rejected instead of becoming a candidate.
    def generate_skill(trace, outcome):
        proposal = generator_from_client(client)(trace, outcome)
        # Evaluation can pin the route name so its evaluator-owned bank is
        # available before the failure trigger fires. This does not affect
        # trigger selection or any verification gate.
        forced_name = os.environ.get("PIRL_SELF_GEN_NAME", "").strip()
        forced_description = os.environ.get("PIRL_SELF_GEN_DESCRIPTION", "").strip()
        if forced_name:
            proposal.name = forced_name
        if forced_description:
            proposal.description = forced_description
        return proposal

    loop = SelfGenLoop(
        store,
        generator=generate_skill,
        evaluator=SkillEvaluator(store),
        require_independent_verification=True,
    )
    learning = SkillLearningPlugin(
        FailureCandidateStore(workspace / ".pirl" / "failure-candidates.json"),
        generate_skill,
        threshold=int(os.environ.get("PIRL_SKILL_FAILURE_THRESHOLD", "3")),
        proposal_handler=lambda proposal: loop.on_run_end(
            [], "success", proposal=proposal
        ),
    )
    session_path = (
        Path(args.session).expanduser().resolve()
        if getattr(args, "session", None)
        else default_session_path(workspace)
    )
    if session_path.exists():
        session = SessionManager.open(
            session_path,
            cwd=workspace,
            model=str(getattr(client, "model", "") or ""),
            provider=str(getattr(client, "base_url", "") or ""),
        )
    else:
        session = SessionManager.create(
            session_path,
            cwd=workspace,
            model=str(getattr(client, "model", "") or ""),
            provider=str(getattr(client, "base_url", "") or ""),
        )
    window = args.context_window or int(os.environ.get("PIRL_CONTEXT_WINDOW", "0") or 0) or None
    context_budget = (
        args.context_budget
        or int(os.environ.get("PIRL_CONTEXT_BUDGET", "0") or 0)
        or None
    )
    keep_recent_tokens = (
        args.keep_recent_tokens
        or int(os.environ.get("PIRL_KEEP_RECENT_TOKENS", "0") or 0)
        or None
    )
    summarizer_model = (
        args.summarizer_model or os.environ.get("PIRL_SUMMARIZER_MODEL", "").strip() or None
    )
    summarizer_client = (
        ChatClient(
            base_url=client.base_url,
            api_key=client.api_key,
            model=summarizer_model,
            timeout=client.timeout,
        )
        if summarizer_model
        else None
    )
    input_cost = args.input_cost_per_1k
    if input_cost is None:
        input_cost = _float_env("PIRL_COST_INPUT_PER_1K")
    output_cost = args.output_cost_per_1k
    if output_cost is None:
        output_cost = _float_env("PIRL_COST_OUTPUT_PER_1K")
    cache_cost = getattr(args, "cache_hit_cost_per_1k", None)
    if cache_cost is None:
        cache_cost = _float_env("PIRL_COST_CACHE_HIT_PER_1K")
    stream_enabled = not args.no_stream

    renderer = MarkdownRenderer(sys.stdout)

    def emit_text(chunk: str) -> None:
        if chunk:
            streamed_text.append(chunk)
            renderer.feed(chunk)

    def emit_reasoning(chunk: str) -> None:
        if chunk:
            print(chunk, end="", file=sys.stderr, flush=True)

    streamed_text: list[str] = []

    # Temporary per-run guard: None means unlimited (``--max-steps 0``).
    max_steps = None if not args.max_steps or args.max_steps <= 0 else int(args.max_steps)
    if max_steps is not None:
        print(f"[limit] max {max_steps} steps per run", file=sys.stderr)

    agent = Agent(
        client,
        skills=skills,
        tools=registry,
        self_gen=learning,
        skill_store=store,
        memory=read_memory(workspace),
        session=session,
        max_steps=max_steps,
        no_progress_limit=(
            args.no_progress_limit if getattr(args, "no_progress_limit", None) else 3
        ),
        verify_command=args.verify,
        max_total_tokens=args.max_total_tokens,
        max_runtime_seconds=args.max_runtime_seconds,
        max_tool_calls=args.max_tool_calls,
        max_cost_usd=args.max_cost_usd,
        input_cost_per_1k=input_cost,
        output_cost_per_1k=output_cost,
        context_window=window,
        context_budget=context_budget,
        keep_recent_tokens=keep_recent_tokens,
        summarizer_client=summarizer_client,
        stream=stream_enabled,
        on_text=emit_text if stream_enabled else None,
        on_reasoning=emit_reasoning if stream_enabled else None,
        on_step=lambda event: print(render_step(event), file=sys.stderr, flush=True),
    )
    harness = TaskHarness(workspace)
    spec = TaskSpec.from_values(args.task, workspace, max_steps=max_steps, verify=args.verify)
    try:
        run = harness.run(agent, spec)
        result = run.result
    except LLMError as error:
        print(f"pirl: {error}", file=sys.stderr)
        return 1

    # Reasoning was rendered live while streaming; only replay it when the run
    # did not stream (so nothing is printed twice).
    if not stream_enabled:
        for step, block in enumerate(result.reasoning, 1):
            print(f"--- thinking (step {step}) ---", file=sys.stderr)
            print(block, file=sys.stderr)
    answer = result.answer or f"[{result.outcome}] {result.message}"
    if stream_enabled and result.answer and result.answer.strip() in "".join(streamed_text):
        renderer.flush()
        print(flush=True)  # answer already streamed incrementally
    else:
        renderer.feed(answer + "\n")
        renderer.flush()
    usage = result.usage
    print(
        f"[usage] ↑{usage.prompt_tokens} ↓{usage.completion_tokens} Σ{usage.total_tokens} "
        f"cache={usage.cache_hit_tokens}/{usage.cache_miss_tokens}",
        file=sys.stderr,
    )
    if input_cost is not None and output_cost is not None:
        hit = usage.cache_hit_tokens
        miss = usage.cache_miss_tokens or max(0, usage.prompt_tokens - hit)
        cache_price = cache_cost if cache_cost is not None else input_cost
        cost = (
            miss / 1000 * input_cost
            + hit / 1000 * cache_price
            + usage.completion_tokens / 1000 * output_cost
        )
        print(f"[cost] ${cost:.4f}", file=sys.stderr)
    print(f"[session] {session_path}", file=sys.stderr)
    if result.loop_result is not None:
        loop_result = result.loop_result
        print(
            f"[self-gen] {loop_result.status}: {loop_result.message}",
            file=sys.stderr,
        )
        if loop_result.status == "candidate" and loop_result.name:
            action = _candidate_prompt(store, loop_result.name)
            if action == "activate":
                store.activate(loop_result.name, reason="approved interactively")
                print(f"activated {loop_result.name}", file=sys.stderr)
            elif action == "reject":
                store.reject_candidate(loop_result.name, reason="rejected interactively")
                print(f"rejected {loop_result.name}", file=sys.stderr)

    return 0 if result.outcome == "success" else 1


def _float_env(name: str) -> Optional[float]:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _cmd_runs(args: argparse.Namespace) -> int:
    from pathlib import Path

    from .run_history import RunStore

    runs = RunStore(Path(args.cwd).expanduser().resolve()).list_runs()
    if not runs:
        print("no runs")
        return 0
    for record in runs:
        print(
            f"{record['run_id']}\t{record['outcome']}\t"
            f"{record['started_at']}\t{record['task']}"
        )
    return 0


def _cmd_show(args: argparse.Namespace) -> int:
    import json
    from pathlib import Path

    from .run_history import RunStore

    record = RunStore(Path(args.cwd).expanduser().resolve()).read_run(args.run_id)
    if record is None:
        print(f"pirl: run not found: {args.run_id}", file=sys.stderr)
        return 1
    print(json.dumps(record.to_dict(), ensure_ascii=False, indent=2))
    return 0


def _cmd_fork(args: argparse.Namespace) -> int:
    from pathlib import Path

    from .session import SessionError, SessionManager

    source = Path(args.source).expanduser().resolve()
    target = Path(args.target).expanduser().resolve()
    if not source.is_file():
        print(f"pirl: session not found: {source}", file=sys.stderr)
        return 2
    try:
        forked = SessionManager.open(source).fork(target, args.from_entry)
    except SessionError as error:
        print(f"pirl: {error}", file=sys.stderr)
        return 2
    print(
        f"forked {source} -> {forked.store.path} (head {forked.head_id})",
        file=sys.stderr,
    )
    return 0


def _cmd_gc(args: argparse.Namespace) -> int:
    import json
    from pathlib import Path

    from .objects import collect_garbage

    report = collect_garbage(Path(args.cwd).expanduser().resolve(), apply=args.apply)
    print(json.dumps(report, ensure_ascii=False))
    return 0


def _cmd_search(args: argparse.Namespace) -> int:
    from pathlib import Path

    from .run_history import RunStore

    hits = RunStore(Path(args.cwd).expanduser().resolve()).search(args.query)
    if not hits:
        print("no matches")
        return 0
    for hit in hits:
        print(f"{hit['run_id']}\t{hit['outcome']}\t{hit['task']}")
    return 0


def _argv_with_default(argv: Optional[list]) -> list:
    """No subcommand means interactive chat: ``pirl`` == ``pirl chat``."""
    values = list(sys.argv[1:] if argv is None else argv)
    return values or ["chat"]


def main(argv: Optional[list] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(_argv_with_default(argv))
    handlers = {
        "scan": _cmd_scan,
        "prompt": _cmd_prompt,
        "expand": _cmd_expand,
        "init": _cmd_init,
        "ls": _cmd_ls,
        "activate": _cmd_activate,
        "retire": _cmd_retire,
        "reject": _cmd_reject,
        "review": _cmd_review,
        "restore": _cmd_restore,
        "runs": _cmd_runs,
        "show": _cmd_show,
        "search": _cmd_search,
        "fork": _cmd_fork,
        "gc": _cmd_gc,
        "verify": _cmd_verify,
        "audit": _cmd_audit,
        "versions": _cmd_versions,
        "rollback": _cmd_rollback,
        "cases": _cmd_cases,
        "chat": _cmd_chat,
        "run": _cmd_run,
    }
    handler = handlers.get(args.command)
    if handler is None:
        return 1
    return handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
