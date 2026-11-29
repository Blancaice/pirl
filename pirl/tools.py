"""Built-in workspace tools and the registry the agent dispatches through.

File tools reject paths that resolve outside ``workspace``. ``bash`` runs with
``cwd=workspace`` and passes through an explicit :class:`ExecutionPolicy`; this
is a command-policy gate, not an OS-level sandbox. Hosts requiring isolation
must inject a sandboxed executor. Tool output is truncated to bound context.
"""

from __future__ import annotations

import os
import signal
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

import json
import re
import shlex

from .execution import ApprovalExecutor, DirectExecutor, ExecRequest, Executor, PolicyExecutor
from .llm import ToolSpec
from .run_history import RunStore

MAX_OUTPUT = 20_000
_SEARCH_SKIP = frozenset({".git", ".pirl", "__pycache__", ".venv", "node_modules", ".pytest_cache"})
BOOKKEEPING_DIR = ".pirl"



@dataclass(frozen=True)
class ToolResult:
    """The text a tool returns to the model; ``error`` marks a failure."""

    content: str
    error: str = ""

    @property
    def ok(self) -> bool:
        return not bool(self.error)

    def to_message(self, *, source: str | None = None, trust: str | None = None) -> str:
        """Stable, machine-readable envelope for the model-facing protocol."""
        payload = {"ok": self.ok, "content": self.content, "error": self.error}
        if source is not None:
            payload["source"] = source
        if trust is not None:
            payload["trust"] = trust
        return json.dumps(payload, ensure_ascii=False)


_URL_RE = re.compile(r"https?://[^\s'\"`]+")
_LOCAL_URL_RE = re.compile(r"^https?://(?:127\.0\.0\.1|localhost)(?::\d+)?(?:[/?#].*)?$")


def _local_http_allowed(command: str) -> bool:
    """Localhost HTTP is allowed only when the host opts in (eval oracles)."""
    if os.environ.get("PIRL_ALLOW_LOCAL_HTTP") != "1":
        return False
    urls = [url.rstrip("',;)]}") for url in _URL_RE.findall(command)]
    if urls:
        return all(_LOCAL_URL_RE.match(url) for url in urls)
    # Policy runs before shell expansion, so ``curl $ORACLE_URL/...`` has no
    # literal URL yet. Allow it only through the opted-in oracle variable.
    return "ORACLE_URL" in command


@dataclass(frozen=True)
class ExecutionPolicy:
    """A lexical guard in front of the shell, not a sandbox.

    It rejects a few destructive/network command patterns and home-relative
    escapes; :class:`ToolRegistry` separately rejects absolute paths that
    resolve outside the workspace. Both are text-level checks: any interpreter
    bypasses them (``python -c "shutil.rmtree(...)"``), and a symlink inside the
    workspace can still point outside. OS-level isolation has to come from the
    executor backend (``--executor bwrap`` or a plugin), never from here.
    """

    allow_bash: bool = True
    allow_exec: bool = True
    deny_patterns: tuple[str, ...] = (
        r"\brm\s+(-[^\s]*f[^\s]*\s+)*-?r",
        r"\bgit\s+reset\s+--hard\b",
        r"\b(curl|wget|ssh|scp|nc|telnet|sudo|mkfs(?:\.\w+)?|shutdown|reboot)\b",
        r"\bdd\s+if=",
        r"(?:^|[\s;|&])\.\.(?=/|$|\s)",
    )

    def check_bash(self, command: str) -> str:
        if not self.allow_bash:
            return (
                "bash execution disabled by policy (this host turned process "
                "execution off; see --executor / --no-bash)"
            )
        for pattern in self.deny_patterns:
            if re.search(pattern, command, flags=re.IGNORECASE):
                if "(curl|wget" in pattern and _local_http_allowed(command):
                    continue
                return f"bash command rejected by policy: {pattern}"
        return ""

    def check_exec(self, argv: Sequence[str]) -> str:
        if not self.allow_exec:
            return "process execution disabled by policy"
        # Reuse the host's hard-deny rules for structured execution.  This is
        # a policy gate, not filesystem isolation: child processes can still
        # access anything available to the host user.
        rendered = shlex.join(argv)
        for pattern in self.deny_patterns:
            if re.search(pattern, rendered, flags=re.IGNORECASE):
                return f"exec argv rejected by policy: {pattern}"
        return ""


@dataclass(frozen=True)
class ToolContext:
    """What a tool may touch: the workspace and the policy for its paths."""

    workspace: Path
    policy: PathPolicy


@dataclass(frozen=True)
class Tool:
    """A model-facing tool: JSON-Schema declaration plus an execute function."""

    name: str
    description: str
    parameters: Dict[str, Any]
    execute: Callable[[Dict[str, Any], ToolContext], ToolResult]
    parallel_safe: bool = False
    # Internal dispatchers (``exec``) stay registered for the host but are
    # never advertised to the model: one execution tool is the whole point.
    model_facing: bool = True

    def to_spec(self) -> ToolSpec:
        return ToolSpec(self.name, self.description, self.parameters)


class ToolRegistry:
    """Name -> Tool lookup; resolves paths against a fixed workspace."""

    def __init__(
        self,
        workspace: str | Path,
        tools: Sequence[Tool] = (),
        *,
        policy: ExecutionPolicy | None = None,
        executor: Executor | None = None,
        approval_mode: str = "on-request",
        approver: Callable[[ExecRequest], bool] | None = None,
        read_roots: Sequence[str | Path] = (),
    ) -> None:
        self.workspace = Path(workspace).resolve()
        self.policy = policy or ExecutionPolicy()
        self.path_policy = PathPolicy.build(self.workspace, read_roots)
        self._context = ToolContext(self.workspace, self.path_policy)
        if executor is None:
            configured: Executor = DirectExecutor()
            configured = ApprovalExecutor(configured, approval_mode, approver)
            configured = PolicyExecutor(
                configured, lambda request: self.policy.check_exec(request.argv)
            )
            self.executor = configured
        else:
            self.executor = executor
        self._tools: Dict[str, Tool] = {t.name: t for t in tools}

    def specs(self) -> List[ToolSpec]:
        """Only tools the model may call; internal dispatchers stay hidden."""
        return [
            t.to_spec()
            for t in self._tools.values()
            if t.model_facing and not (t.name == "bash" and not self.policy.allow_bash)
        ]

    def can_parallel(self, names: Sequence[str]) -> bool:
        """Only explicitly read-only tools may run concurrently."""
        return bool(names) and all(self._tools.get(name) is not None and self._tools[name].parallel_safe for name in names)

    def execute(self, name: str, args: Dict[str, Any]) -> ToolResult:
        tool = self._tools.get(name)
        if tool is None:
            return ToolResult("", f"unknown tool: {name}")
        if name == "bash":
            command = args.get("command", "")
            if not isinstance(command, str):
                return ToolResult("", "command must be a string")
            reason = self.policy.check_bash(command)
            if reason:
                return ToolResult("", reason)
            escape = check_command(
                self.path_policy, command, write=_looks_like_write(command)
            )
            if escape:
                return ToolResult("", escape)
            return self._run_bash(args)
        if name == "exec":
            argv = args.get("argv")
            if (
                not isinstance(argv, list)
                or not argv
                or any(not isinstance(item, str) or not item for item in argv)
            ):
                return ToolResult("", "argv must be a non-empty array of non-empty strings")
            timeout = args.get("timeout_seconds", 60)
            if not isinstance(timeout, int) or isinstance(timeout, bool) or not 1 <= timeout <= 600:
                return ToolResult("", "timeout_seconds must be an integer between 1 and 600")
            escape = check_command(
                self.path_policy, shlex.join(argv), write=False
            )
            if escape:
                return ToolResult("", escape)
            request = ExecRequest(
                tuple(argv), self.workspace, str(args.get("reason", "")), timeout
            )
            try:
                result = self.executor.execute(request)
            except Exception as exc:
                return ToolResult("", f"executor failed: {exc}")
            return _render_exec(result)
        patch_executor = self.executor
        while hasattr(patch_executor, "inner"):
            patch_executor = patch_executor.inner
        if name == "apply_patch" and hasattr(patch_executor, "apply_patch"):
            try:
                result = patch_executor.apply_patch(str(args.get("patch", "")))
                return ToolResult("patch applied" if result.get("ok", True) else "", str(result.get("error", "")))
            except Exception as exc:
                return ToolResult("", f"rust executor failed: {exc}")
        try:
            return tool.execute(args, self._context)
        except Exception as exc:  # noqa: BLE001 - tool impls touch fs/process
            return ToolResult("", f"tool {name} raised: {exc}")

    def _run_bash(self, args: Dict[str, Any]) -> ToolResult:
        """Run one shell command through the host or the configured backend.

        The host backend runs the shell directly (``cwd=workspace``). Any other
        backend (``rust``, ``none``) receives the shell as argv, so selecting a
        sandbox or disabling execution actually applies to the model's only
        execution tool.
        """
        command = str(args.get("command", ""))
        timeout = args.get("timeout_seconds", 60)
        if not isinstance(timeout, int) or isinstance(timeout, bool) or not 1 <= timeout <= 600:
            return ToolResult("", "timeout_seconds must be an integer between 1 and 600")
        backend = self.executor
        while hasattr(backend, "inner"):
            backend = backend.inner
        name = getattr(getattr(backend, "info", None), "name", "direct")
        # Only the host backend runs the shell itself. Every other backend --
        # built-in (rust, none) or third-party (docker, ssh, ...) -- gets the
        # shell as argv, otherwise a selected executor could be silently
        # bypassed by the model's only execution tool.
        if name == "direct":
            return _bash(args, self._context, timeout)
        shell = shutil.which("bash") or os.environ.get("SHELL") or "/bin/sh"
        request = ExecRequest(
            (shell, "-c", command),
            self.workspace,
            str(args.get("reason", "")),
            timeout,
            read_roots=self.path_policy.read_roots,
        )
        try:
            return _render_exec(self.executor.execute(request))
        except Exception as exc:  # noqa: BLE001 - plugins may raise anything
            return ToolResult("", f"executor failed: {exc}")


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _truncate(text: str, limit: int = MAX_OUTPUT) -> str:
    if len(text) <= limit:
        return text
    head = text[: limit // 2]
    tail = text[-(limit // 2) :]
    return f"{head}\n... [truncated {len(text) - limit} chars] ...\n{tail}"


_ABSOLUTE_PATH = re.compile(r"""(?<![\w.~$/-:])(/[^\s;|&<>()'"`$]*)""")
_TRAILING_JUNK = ".,:;)]}"
_BOOKKEEPING_PATH = re.compile(r"""[^\s;|&<>()'"`]*\.pirl[^\s;|&<>()'"`]*""")
_SINKS = frozenset({"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"})
_URL = re.compile(r"^[a-z][a-z0-9+.-]*://", re.IGNORECASE)
_WRITE_HINTS = re.compile(
    r"(?:^|[\s;|&])(?:rm|mv|cp|install|truncate|dd|touch|mkdir|chmod|chown|ln|tee)\b"
)
_READ_ONLY_PROGRAM = re.compile(
    r"^\s*(?:sudo\s+)?(?:ls|cat|head|tail|wc|grep|rg|find|file|stat|du|pwd|echo|printf|"
    r"curl\b(?!.*(?:-o\b|--output|-O\b|--upload-file))|"
    r"git\s+(?:status|diff|log|show|branch|rev-parse)|pytest|"
    r"python\d*\s+-m\s+(?:pytest|unittest))\b"
)
BOOKKEEPING_MESSAGE = (
    f"{BOOKKEEPING_DIR}/ holds pirl's own bookkeeping (session journal, run "
    "history, object store); it is not task content. Leave it alone."
)


@dataclass(frozen=True)
class PathPolicy:
    """Which paths a tool may read and write, decided on resolved paths.

    Order matters: an explicit read root (a skill directory) wins over the
    workspace bookkeeping directory, because skills live under
    ``<workspace>/.pirl/skills`` while journals live in ``<workspace>/.pirl``.
    """

    workspace: Path
    read_roots: tuple[Path, ...] = ()

    @classmethod
    def build(
        cls, workspace: str | Path, read_roots: Sequence[str | Path] = ()
    ) -> "PathPolicy":
        roots: List[Path] = []
        for raw in read_roots:
            try:
                roots.append(Path(raw).expanduser().resolve())
            except (OSError, RuntimeError):
                continue
        return cls(Path(workspace).resolve(), tuple(roots))

    def resolve(self, raw: str) -> Optional[Path]:
        path = Path(_expand_home(str(raw))).expanduser()
        if not path.is_absolute():
            path = self.workspace / path
        try:
            return path.resolve()
        except (OSError, RuntimeError):
            return None

    @staticmethod
    def _under(path: Path, root: Path) -> bool:
        try:
            path.relative_to(root)
            return True
        except ValueError:
            return False

    def kind(self, path: Path) -> str:
        if any(self._under(path, root) for root in self.read_roots):
            return "read_only"
        if self._under(path, self.workspace / BOOKKEEPING_DIR):
            return "bookkeeping"
        if self._under(path, self.workspace):
            return "workspace"
        return "outside"

    def _check_target(self, target: Path, raw: str, *, write: bool) -> str:
        kind = self.kind(target)
        if kind == "bookkeeping":
            return BOOKKEEPING_MESSAGE
        if kind == "outside":
            return f"path outside workspace: {raw}"
        if kind == "read_only" and write:
            return f"read-only root, write refused: {raw}"
        return ""

    def locate(self, raw: str, *, write: bool = False) -> tuple[Optional[Path], str]:
        target = self.resolve(raw)
        if target is None:
            return None, f"cannot resolve path: {raw}"
        error = self._check_target(target, raw, write=write)
        return (target, "") if not error else (None, error)


def _absolute_paths(text: str) -> List[str]:
    """Absolute-path-looking substrings (for paths embedded in code strings)."""
    found: List[str] = []
    for raw in _ABSOLUTE_PATH.findall(text):
        candidate = raw.rstrip(_TRAILING_JUNK)
        if candidate and candidate != "/":
            found.append(candidate)
    return found


def _shell_tokens(command: str) -> List[str]:
    """Split a shell command, keeping punctuation (``;``, ``>``) separate."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        return list(lexer)
    except ValueError:
        return command.split()


def _command_paths(command: str) -> List[str]:
    """Path-looking tokens in a shell command; resolution decides the rest."""
    tokens = _shell_tokens(command)
    candidates: List[str] = []
    for token in tokens:
        text = token
        if _URL.match(text):
            continue
        if "=" in text:
            text = text.split("=", 1)[1]
        text = re.sub(r"^\d*[<>]+", "", text)
        text = _expand_home(text).rstrip(",;")
        if text == "..":
            candidates.append(text)
            continue
        if not text or text in ("-", "|", "&&", "||", ";", "~"):
            continue
        if (
            text.startswith(("/", "~/", "./", "../", ".pirl/"))
            or "/" in text
        ):
            candidates.append(text)
    for raw in _BOOKKEEPING_PATH.findall(command):
        candidates.append(raw)
    return candidates


def _expand_home(text: str) -> str:
    """Resolve ``$HOME`` / ``${HOME}`` so those tokens can be classified."""
    if "$HOME" in text or "${HOME}" in text:
        home = str(Path.home())
        text = text.replace("${HOME}", home).replace("$HOME", home)
    return text


def _looks_like_write(command: str) -> bool:
    """Conservative: a command writes unless it is a known read-only probe."""
    stripped = re.sub(r"\d*>&\d+|\d*>\s*/dev/(?:null|stdout|stderr|tty)", " ", command)
    if ">" in stripped or _WRITE_HINTS.search(stripped):
        return True
    return "sed -i" in stripped or "git apply" in stripped


def _bash_looks_read_only(command: str) -> bool:
    # Agents commonly prefix probes with an explicit ``cd <workspace> &&``.
    # That is still a read-only probe; strip it before matching the program.
    normalized = re.sub(r"^\s*cd\s+[^;&|\n]+\s*(?:&&|;)\s*", "", command)
    if _looks_like_write(normalized):
        return False
    # A black-box oracle probe is an observation, even when it goes through an
    # interpreter (``python3 -c "... urlopen(...)"``). It does not change the
    # workspace, so it must not feed the "no file progress" guard.
    if any(marker in normalized for marker in ("ORACLE_URL", "urlopen(", "urllib.request")):
        return True
    return bool(_READ_ONLY_PROGRAM.match(normalized))


def check_command(policy: PathPolicy, command: str, *, write: bool) -> str:
    """Reject bookkeeping, read-root writes, and paths outside the workspace."""
    seen: set[str] = set()
    for raw in [*_command_paths(command), *_absolute_paths(command)]:
        if not raw or raw in seen or raw in _SINKS:
            continue
        seen.add(raw)
        error = policy.locate(raw, write=write)[1]
        if error:
            return error
    return ""


def _render_exec(result: Any) -> ToolResult:
    """Shared rendering for anything the executor ran (exec, bash backends)."""
    content = result.stdout
    if result.stderr:
        content += ("\n[stderr]\n" if content else "[stderr]\n") + result.stderr
    if result.error and not content:
        return ToolResult("", result.error)
    error = "" if result.ok else result.error or f"exit {result.exit_code}"
    display = content or f"(no output, exit {result.exit_code})"
    return ToolResult(_truncate(display), error)


# --------------------------------------------------------------------------- #
# Built-in tools
# --------------------------------------------------------------------------- #


def _list_files(args: Dict[str, Any], ctx: ToolContext) -> ToolResult:
    target, error = ctx.policy.locate(str(args.get("path", ".")))
    if target is None:
        return ToolResult("", error)
    if not target.is_dir():
        return ToolResult("", f"not a directory: {args.get('path', '.')}")
    lines = []
    for name in sorted(os.listdir(target)):
        if name == BOOKKEEPING_DIR:
            continue
        marker = "d " if (target / name).is_dir() else "  "
        lines.append(marker + name)
    return ToolResult("\n".join(lines) or "(empty)")


def _read_file(args: Dict[str, Any], ctx: ToolContext) -> ToolResult:
    target, error = ctx.policy.locate(str(args.get("path", "")))
    if target is None:
        return ToolResult("", error)
    if not target.is_file():
        return ToolResult("", f"not a file: {args.get('path', '')}")
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return ToolResult("", str(exc))

    lines = text.splitlines()
    total = len(lines)
    start = max(1, int(args.get("start_line", 1)))
    end = int(args.get("end_line", total)) if args.get("end_line") is not None else total
    end = max(start, min(end, total))
    header = f"# {target} (lines {start}-{end} of {total})\n"
    return ToolResult(header + _truncate("\n".join(lines[start - 1 : end])))


def _write_file(args: Dict[str, Any], ctx: ToolContext) -> ToolResult:
    content = args.get("content", "")
    if not isinstance(content, str):
        return ToolResult("", "content must be a string")
    target, error = ctx.policy.locate(str(args.get("path", "")), write=True)
    if target is None:
        return ToolResult("", error)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    except OSError as exc:
        return ToolResult("", str(exc))
    return ToolResult(f"wrote {len(content)} chars to {target}")


def _search(args: Dict[str, Any], ctx: ToolContext) -> ToolResult:
    pattern = args.get("pattern", "")
    if not isinstance(pattern, str) or not pattern:
        return ToolResult("", "pattern is required")
    workspace = ctx.workspace
    root, error = ctx.policy.locate(str(args.get("path", ".")))
    if root is None:
        return ToolResult("", error)

    # Prefer ripgrep for large repositories; retain the pure-Python fallback
    # for minimal hosts where rg is unavailable.
    rg = shutil.which("rg")
    if rg:
        command = [rg, "--fixed-strings", "--line-number", "--no-heading", "--color", "never"]
        for skipped in _SEARCH_SKIP:
            command.extend(["--glob", f"!{skipped}/**"])
        command.extend([pattern, str(root)])
        try:
            proc = subprocess.run(command, capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            proc = None
        if proc is not None:
            if proc.returncode not in (0, 1):
                return ToolResult("", proc.stderr.strip() or "search failed")
            lines = []
            for line in proc.stdout.splitlines()[:200]:
                try:
                    file_name, lineno, text = line.split(":", 2)
                    display = str(Path(file_name).resolve().relative_to(workspace))
                    lines.append(f"{display}:{lineno}:{text}")
                except ValueError:
                    lines.append(line)
            return ToolResult(_truncate("\n".join(lines)) if lines else "no matches")

    hits: List[str] = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root)
        if any(part.startswith(".") or part in _SEARCH_SKIP for part in rel.parts):
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            if pattern in line:
                hits.append(f"{p.relative_to(workspace)}:{lineno}: {line.rstrip()}")
                if len(hits) >= 200:
                    break
        if len(hits) >= 200:
            break
    return ToolResult(_truncate("\n".join(hits)) if hits else "no matches")


def _bash(args: Dict[str, Any], ctx: ToolContext, timeout: int = 60) -> ToolResult:
    command = args.get("command", "")
    if not isinstance(command, str) or not command.strip():
        return ToolResult("", "command is required")
    workspace = ctx.workspace
    try:
        proc = subprocess.Popen(
            command,
            shell=True,
            cwd=workspace,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            return ToolResult("", f"command timed out after {timeout}s")
    except OSError as exc:
        return ToolResult("", str(exc))

    out = stdout
    if stderr:
        out += ("\n[stderr]\n" if out else "[stderr]\n") + stderr
    if proc.returncode != 0:
        out += f"\n[exit {proc.returncode}]"
    return ToolResult(_truncate(out) if out else f"(no output, exit {proc.returncode})")


def _apply_patch(args: Dict[str, Any], ctx: ToolContext) -> ToolResult:
    workspace = ctx.workspace
    patch = args.get("patch", "")
    if not isinstance(patch, str) or not patch.strip():
        return ToolResult("", "patch is required")
    try:
        checked = subprocess.run(
            ["git", "apply", "--check", "--whitespace=nowarn", "-"],
            cwd=workspace,
            input=patch,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if checked.returncode != 0:
            return ToolResult("", f"patch rejected: {checked.stderr.strip()}")
        applied = subprocess.run(
            ["git", "apply", "--whitespace=nowarn", "-"],
            cwd=workspace,
            input=patch,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        return ToolResult("", "patch timed out after 30s")
    except OSError as exc:
        return ToolResult("", str(exc))
    if applied.returncode != 0:
        return ToolResult("", f"patch failed: {applied.stderr.strip()}")
    return ToolResult("patch applied")


def _list_runs(args: Dict[str, Any], ctx: ToolContext) -> ToolResult:
    runs = RunStore(ctx.workspace).list_runs()
    if not runs:
        return ToolResult("no past runs")
    lines = [
        f"{r['run_id']}\t{r['outcome']}\t{r['started_at']}\t{r['task']}"
        for r in runs
    ]
    return ToolResult(_truncate("\n".join(lines)))


def _read_run(args: Dict[str, Any], ctx: ToolContext) -> ToolResult:
    record = RunStore(ctx.workspace).read_run(str(args.get("run_id", "")))
    if record is None:
        return ToolResult("", f"run not found: {args.get('run_id', '')}")
    return ToolResult(_truncate(json.dumps(record.to_dict(), ensure_ascii=False, indent=2)))


def _search_history(args: Dict[str, Any], ctx: ToolContext) -> ToolResult:
    query = str(args.get("query", ""))
    if not query:
        return ToolResult("", "query is required")
    hits = RunStore(ctx.workspace).search(query)
    if not hits:
        return ToolResult("no matches")
    lines = [f"{h['run_id']}\t{h['outcome']}\t{h['task']}" for h in hits]
    return ToolResult(_truncate("\n".join(lines)))


def builtin_tools() -> List[Tool]:
    """Return the default coding-agent tool set."""
    return [
        Tool(
            "list_files",
            "List files and directories under a path.",
            {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Directory path, default '.'"},
                },
            },
            _list_files,
            True,
        ),
        Tool(
            "read_file",
            "Read a file, optionally a line range.",
            {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path"},
                    "start_line": {"type": "integer", "description": "1-based first line"},
                    "end_line": {"type": "integer", "description": "1-based last line"},
                },
                "required": ["path"],
            },
            _read_file,
            True,
        ),
        Tool(
            "write_file",
            "Create or overwrite a file inside the workspace.",
            {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path"},
                    "content": {"type": "string", "description": "Full file content"},
                },
                "required": ["path", "content"],
            },
            _write_file,
        ),
        Tool(
            "search",
            "Search file contents for a literal string.",
            {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Literal substring"},
                    "path": {"type": "string", "description": "Directory to search, default '.'"},
                },
                "required": ["pattern"],
            },
            _search,
            True,
        ),
        Tool(
            "exec",
            "Run one process from a structured argv array without a shell. Host approval may be required.",
            {
                "type": "object",
                "properties": {
                    "argv": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                        "description": "Executable followed by its arguments; no shell syntax",
                    },
                    "reason": {"type": "string", "description": "Why this process is needed"},
                    "timeout_seconds": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 600,
                        "description": "Process timeout, default 60 seconds",
                    },
                },
                "required": ["argv"],
            },
            lambda _args, _workspace: ToolResult("", "exec must be dispatched by ToolRegistry"),
            model_facing=False,
        ),
        Tool(
            "bash",
            "Run a shell command with cwd set to the workspace. Pipes, "
            "redirection, and cd are available; output is truncated to the "
            "last 20k chars.",
            {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Shell command to run"},
                    "reason": {"type": "string", "description": "Why this command is needed"},
                    "timeout_seconds": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 600,
                        "description": "Command timeout, default 60 seconds",
                    },
                },
                "required": ["command"],
            },
            _bash,
            True,
        ),
        Tool(
            "apply_patch",
            "Apply a unified git patch inside the workspace. Prefer this for targeted edits.",
            {
                "type": "object",
                "properties": {"patch": {"type": "string", "description": "Unified diff"}},
                "required": ["patch"],
            },
            _apply_patch,
        ),
        Tool(
            "list_runs",
            "List past runs in this workspace (id, outcome, task).",
            {"type": "object", "properties": {}},
            _list_runs,
            True,
            model_facing=False,
        ),
        Tool(
            "read_run",
            "Read one past run's full record (trace, answer, usage).",
            {
                "type": "object",
                "properties": {"run_id": {"type": "string", "description": "Run id"}},
                "required": ["run_id"],
            },
            _read_run,
            True,
            model_facing=False,
        ),
        Tool(
            "search_history",
            "Search past runs by a literal query (task/answer/trace).",
            {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Literal substring"}},
                "required": ["query"],
            },
            _search_history,
            True,
            model_facing=False,
        ),
    ]
