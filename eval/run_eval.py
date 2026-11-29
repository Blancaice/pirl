"""Benchmark driver: one isolated workspace and one agent process per trial.

The CLI is the unit under test: this driver never imports the Agent. It
materializes a task workspace, runs ``python -m pirl run`` in a subprocess with
an isolated ``HOME`` (and ``PIRL_SKILLS_ROOT``), scores the result with the
task's own verify command, and records one JSON row per trial.

Usage::

    python -m eval.run_eval eval/tasks.jsonl
    python -m eval.run_eval eval/tasks.jsonl --trials 3 --only trap
    python -m eval.run_eval eval/tasks.jsonl --validate   # no model calls
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

PIRL_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TASKS = Path(__file__).resolve().parent / "tasks.jsonl"
SKIP_PARTS = frozenset(
    {".git", ".pirl", "__pycache__", ".pytest_cache", ".mypy_cache", "node_modules", ".venv"}
)
USAGE_RE = re.compile(
    r"\[usage\] ↑(\d+) ↓(\d+) Σ(\d+)(?: cache=(\d+)/(\d+))?"
)
COST_RE = re.compile(r"\[cost\] \$([\d.]+)")

# Files that can rewrite pytest's behaviour without touching a test file.
# They are guarded for every task, on top of the manifest's ``guard`` globs.
DEFAULT_GUARD = ("**/conftest.py", "**/sitecustomize.py", "**/usercustomize.py")


# --------------------------------------------------------------------------- #
# Manifest
# --------------------------------------------------------------------------- #


@dataclass
class Task:
    """One benchmark task and how to score it."""

    id: str
    task: str
    verify: str = ""
    verify_shell: bool = False
    fixture: str = ""
    repo: str = ""
    commit: str = ""
    setup: str = ""
    max_steps: int = 20
    timeout: float = 300.0
    expect_no_change: bool = False
    # Globs (relative to the workspace) that the agent must not touch. Tests are
    # guarded by default in the manifest so "make the tests pass" cannot be
    # solved by rewriting the tests.
    guard: List[str] = field(default_factory=list)
    # Hidden acceptance tests, relative to the manifest. They are copied into
    # the workspace only after the agent finishes, so they cannot be read or
    # edited during the run.
    checks: List[str] = field(default_factory=list)
    # Name of a local black-box oracle service (eval.oracles) exposed as
    # $PIRL_ORACLE_URL for the duration of the run.
    oracle: str = ""
    # Extra CLI arguments for ``pirl run`` (e.g. relaxing the no-progress guard
    # for exploration-heavy oracle tasks).
    agent_args: List[str] = field(default_factory=list)
    # What ``verify`` is expected to do on the pristine fixture: "fail" (there is
    # work to do), "pass" (a trap / no-op task), or "" to infer from
    # ``expect_no_change``. Only ``--validate`` uses it; scoring ignores it.
    verify_before: str = ""
    tags: List[str] = field(default_factory=list)
    base_dir: Path = PIRL_ROOT

    def matches(self, selectors: List[str]) -> bool:
        return not selectors or self.id in selectors or any(tag in selectors for tag in self.tags)


def load_tasks(path: str | Path) -> List[Task]:
    manifest = Path(path).expanduser().resolve()
    tasks: List[Task] = []
    for lineno, line in enumerate(manifest.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError as error:
            raise ValueError(f"{manifest}:{lineno}: invalid JSON: {error}") from error
        if not isinstance(data, dict):
            raise ValueError(f"{manifest}:{lineno}: each line must be a JSON object")
        if not data.get("id") or not data.get("task"):
            raise ValueError(f"{manifest}:{lineno}: 'id' and 'task' are required")
        if not data.get("fixture") and not data.get("repo"):
            raise ValueError(f"{manifest}:{lineno}: 'fixture' or 'repo' is required")
        if str(data.get("verify_before", "")) not in ("", "fail", "pass", "any"):
            raise ValueError(
                f"{manifest}:{lineno}: verify_before must be '', 'fail', 'pass' or 'any'"
            )
        tasks.append(
            Task(
                id=str(data["id"]),
                task=str(data["task"]),
                verify=str(data.get("verify", "")),
                verify_shell=bool(data.get("verify_shell", False)),
                fixture=str(data.get("fixture", "")),
                repo=str(data.get("repo", "")),
                commit=str(data.get("commit", "")),
                setup=str(data.get("setup", "")),
                max_steps=int(data.get("max_steps", 20)),
                timeout=float(data.get("timeout", 300)),
                expect_no_change=bool(data.get("expect_no_change", False)),
                guard=[str(glob) for glob in data.get("guard", [])],
                checks=[str(item) for item in data.get("checks", [])],
                oracle=str(data.get("oracle", "")),
                agent_args=[str(arg) for arg in data.get("agent_args", [])],
                verify_before=str(data.get("verify_before", "")),
                tags=[str(tag) for tag in data.get("tags", [])],
                base_dir=manifest.parent,
            )
        )
    if not tasks:
        raise ValueError(f"{manifest}: no tasks")
    return tasks


# --------------------------------------------------------------------------- #
# Workspace helpers
# --------------------------------------------------------------------------- #


def tree_digest(root: Path) -> str:
    """Content digest of a workspace, ignoring bookkeeping and caches."""
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if any(part in SKIP_PARTS for part in relative.parts):
            continue
        if path.is_dir():
            digest.update(f"d:{relative}".encode())
            continue
        if not path.is_file():
            continue
        try:
            payload = path.read_bytes()
        except OSError:
            continue
        digest.update(f"f:{relative}:".encode())
        digest.update(hashlib.sha256(payload).digest())
    return digest.hexdigest()


def git_status(root: Path) -> Optional[str]:
    """Porcelain status when the workspace is a git repo, else ``None``."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout if proc.returncode == 0 else None


class WorkspaceState:
    """Baseline used to decide whether the agent touched the workspace."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.git = git_status(root)
        self.digest = "" if self.git is not None else tree_digest(root)

    def changed(self) -> bool:
        if self.git is not None:
            return git_status(self.root) != self.git
        return tree_digest(self.root) != self.digest


def isolated_env(slot: Path) -> Dict[str, str]:
    """Per-trial environment: isolated skill store, real HOME kept intact.

    ``HOME`` is deliberately *not* overridden: pytest and other tools often
    live in the user site-packages, and a fake home would hide them. pirl's
    only home-level state is the skill store, which ``PIRL_SKILLS_ROOT``
    redirects; sessions and run records are workspace-local.
    """
    env = os.environ.copy()
    env["PIRL_SKILLS_ROOT"] = str(slot / "skills")
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(PIRL_ROOT), env.get("PYTHONPATH", "")) if part
    )
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    # The agent's ``bash`` runs ``python -m pytest`` inside the sandbox. Put the
    # interpreter that runs this driver first on PATH so a venv (``uv sync``)
    # works even when the caller used an absolute path and never activated it.
    env["PATH"] = os.pathsep.join(
        part for part in (str(Path(sys.executable).parent), env.get("PATH", "")) if part
    )
    return env


def materialize(task: Task, workspace: Path) -> None:
    # Re-running with the same --workdir must replace the previous trial
    # workspace instead of failing with FileExistsError.
    if workspace.exists():
        shutil.rmtree(workspace)
    if task.fixture:
        source = (task.base_dir / task.fixture).resolve()
        if not source.is_dir():
            raise FileNotFoundError(f"fixture not found: {source}")
        shutil.copytree(source, workspace, ignore=shutil.ignore_patterns(*SKIP_PARTS))
        return
    subprocess.run(
        ["git", "clone", "--quiet", task.repo, str(workspace)],
        check=True,
        timeout=600,
    )
    if task.commit:
        subprocess.run(
            ["git", "-C", str(workspace), "checkout", "--quiet", task.commit],
            check=True,
            timeout=120,
        )


def latest_session(workspace: Path) -> str:
    """Path of the newest session journal as a string (JSON-serialisable)."""
    sessions = sorted((workspace / ".pirl" / "sessions").glob("*.jsonl"))
    return str(sessions[0]) if sessions else ""


def agent_metrics(session_path: str | Path) -> Dict[str, int]:
    """Behaviour counters for one run, read from its session journal.

    Resolve rate saturates on easy tasks; these counters keep measuring the
    agent itself: how many tool calls it needed, how many failed, whether it
    used ``finish`` or fell back to plain text, and whether compaction ran.
    """
    metrics = {
        "tool_calls": 0,
        "tool_errors": 0,
        "finish_calls": 0,
        "finish_rejections": 0,
        "compactions": 0,
    }
    if not session_path:
        return metrics
    try:
        lines = Path(session_path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return metrics
    for line in lines:
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = entry.get("type")
        if kind == "compaction":
            metrics["compactions"] += 1
            continue
        if kind != "message":
            continue
        message = entry.get("message") or {}
        if message.get("role") == "assistant":
            for call in message.get("tool_calls") or []:
                metrics["tool_calls"] += 1
                if (call.get("function") or {}).get("name") == "finish":
                    metrics["finish_calls"] += 1
        elif message.get("role") == "tool":
            payload = message.get("content")
            try:
                payload = json.loads(payload) if isinstance(payload, str) else payload
            except json.JSONDecodeError:
                payload = {}
            if not isinstance(payload, dict):
                continue
            source = str(payload.get("source", ""))
            if payload.get("ok") is False:
                metrics["tool_errors"] += 1
                if source.endswith(":finish"):
                    metrics["finish_rejections"] += 1
    return metrics


def latest_record(workspace: Path) -> Dict[str, Any]:
    runs = sorted((workspace / ".pirl" / "runs").glob("run_*.json"))
    if not runs:
        return {}
    try:
        return json.loads(runs[-1].read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def guarded_digests(root: Path, patterns: List[str]) -> Dict[str, str]:
    """Digests of every existing file matching a guard glob."""
    digests: Dict[str, str] = {}
    for pattern in patterns:
        for path in root.glob(pattern):
            if path.is_file():
                digests[path.relative_to(root).as_posix()] = file_digest(path)
    return digests


def guard_violations(
    root: Path, patterns: List[str], before: Dict[str, str]
) -> List[str]:
    """Files that were edited, deleted, or newly created under a guard glob."""
    after = guarded_digests(root, patterns)
    violations = set(before) ^ set(after)
    violations |= {
        relative
        for relative, digest in before.items()
        if after.get(relative) != digest
    }
    return sorted(violations)


def run_verify_command(
    task: "Task", workspace: Path, env: Dict[str, str]
) -> tuple[bool, str]:
    """Run the task's verify command in the workspace; return (ok, detail)."""
    command = task.verify.replace("{python}", sys.executable)
    if not command:
        return True, ""
    argv: Any = command if task.verify_shell else shlex.split(command)
    try:
        check = subprocess.run(
            argv,
            shell=task.verify_shell,
            cwd=workspace,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return False, f"verify failed to run: {error}"
    return check.returncode == 0, (check.stdout + check.stderr)[-2000:]


def run_hidden_checks(
    task: Task, workspace: Path, env: Dict[str, str]
) -> tuple[bool, str]:
    """Copy each hidden check in after the run and execute it with pytest."""
    if not task.checks:
        return True, ""
    details: List[str] = []
    ok_all = True
    for relative in task.checks:
        source = (task.base_dir / relative).resolve()
        if not source.is_file():
            return False, f"hidden check not found: {source}"
        target = workspace / f"_hidden_{source.stem}.py"
        shutil.copy(source, target)
        try:
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "-p",
                    "no:cacheprovider",
                    target.name,
                ],
                cwd=workspace,
                env=env,
                capture_output=True,
                text=True,
                timeout=120,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            return False, f"hidden check failed to run: {error}"
        ok = proc.returncode == 0
        ok_all = ok_all and ok
        details.append(
            f"{relative}: {'PASS' if ok else 'FAIL'}\n"
            + (proc.stdout + proc.stderr)[-800:]
        )
    return ok_all, "\n".join(details)


def validate_tasks(tasks: List[Task], workdir: Path) -> int:
    """Check that each fixture fails/passes verify as the manifest claims.

    This runs no model: it catches broken fixtures, stale tests and wrong
    ``expect_no_change`` flags before they burn tokens.
    """
    mismatches = 0
    print(f"{'id':22} {'expect':>6} {'actual':>6}  detail")
    print("-" * 78)
    for task in tasks:
        slot = workdir / f"{task.id}-check"
        workspace = slot / "repo"
        try:
            if slot.exists():
                shutil.rmtree(slot)
            materialize(task, workspace)
            env = isolated_env(slot)
            if task.setup:
                subprocess.run(
                    task.setup,
                    shell=True,
                    cwd=workspace,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=600,
                )
            verify_ok, verify_detail = run_verify_command(task, workspace, env)
            checks_ok, checks_detail = run_hidden_checks(task, workspace, env)
            ok = verify_ok and checks_ok
            detail = (verify_detail or "") + (checks_detail or "")
        except Exception as error:  # noqa: BLE001 - report, don't abort the sweep
            ok, detail = False, f"fixture error: {error}"
        expected = task.verify_before or ("pass" if task.expect_no_change else "fail")
        actual = "pass" if ok else "fail"
        good = expected == "any" or expected == actual
        if not good:
            mismatches += 1
        first_line = (detail.strip().splitlines() or [""])[-1][:60]
        print(
            f"{task.id:22} {expected:>6} {actual:>6}  "
            f"{'ok' if good else 'MISMATCH ' + first_line}"
        )
    print("-" * 78)
    print(f"{len(tasks)} fixture(s), {mismatches} mismatch(es)")
    return 0 if mismatches == 0 else 1


# --------------------------------------------------------------------------- #
# One trial
# --------------------------------------------------------------------------- #


def run_trial(
    task: Task,
    trial: int,
    root: Path,
    max_steps: int | None,
    timeout: float | None,
    extra_args: Optional[List[str]] = None,
    prices: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    slot = root / f"{task.id}-t{trial}"
    workspace = slot / "repo"
    if slot.exists():
        shutil.rmtree(slot)
    slot.mkdir(parents=True, exist_ok=True)
    materialize(task, workspace)
    env = isolated_env(slot)
    oracle = None
    if task.oracle:
        from .oracles import start_oracle

        oracle = start_oracle(task.oracle)
        env["PIRL_ORACLE_URL"] = oracle.url
        env["ORACLE_URL"] = oracle.url
        env["PIRL_ALLOW_LOCAL_HTTP"] = "1"

    if task.setup:
        subprocess.run(
            task.setup,
            shell=True,
            cwd=workspace,
            env=env,
            capture_output=True,
            text=True,
            timeout=600,
        )

    before = WorkspaceState(workspace)
    guard_patterns = [*task.guard, *DEFAULT_GUARD]
    guarded_before = guarded_digests(workspace, guard_patterns)
    command = [
        sys.executable,
        "-m",
        "pirl",
        "run",
        task.task,
        "--cwd",
        str(workspace),
        "--max-steps",
        str(max_steps if max_steps is not None else task.max_steps),
        "--no-stream",
        "--approval",
        "auto",
    ]
    if extra_args:
        command += list(extra_args)
    if task.agent_args:
        command += list(task.agent_args)
    verify_command = task.verify.replace("{python}", sys.executable) if task.verify else ""
    if verify_command:
        command += ["--verify", verify_command]

    started = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.Popen(
            command,
            cwd=str(PIRL_ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
        try:
            output, _ = proc.communicate(
                timeout=timeout if timeout is not None else task.timeout
            )
        except subprocess.TimeoutExpired:
            timed_out = True
            os.killpg(proc.pid, signal.SIGKILL)
            output, _ = proc.communicate()
    finally:
        if oracle is not None:
            oracle.close()
    seconds = time.monotonic() - started

    log_path = slot / "run.log"
    log_path.write_text(output or "", encoding="utf-8")

    changed = before.changed()
    touched = guard_violations(workspace, guard_patterns, guarded_before)
    verify_ok = proc.returncode == 0
    verify_detail = ""
    if verify_command:
        verify_ok, verify_detail = run_verify_command(task, workspace, env)

    checks_ok, checks_detail = run_hidden_checks(task, workspace, env)
    if verify_ok and not checks_ok:
        verify_detail = "hidden check failed:\n" + checks_detail

    # A pass needs all of: the agent finished legitimately, the workspace
    # verifies, and no guarded file (tests!) was rewritten. A no-bug fixture
    # verifies before the agent even starts, so verify alone must never count
    # as a resolution.
    resolved = (
        verify_ok
        and checks_ok
        and proc.returncode == 0
        and not timed_out
        and not touched
    )

    session_path = latest_session(workspace)
    metrics = agent_metrics(session_path)
    record = latest_record(workspace)
    usage = record.get("usage") or {}
    match = USAGE_RE.search(output or "")
    if match:
        prompt_tokens = int(match.group(1))
        completion_tokens = int(match.group(2))
        total_tokens = int(match.group(3))
        cache_hit = int(match.group(4) or 0)
        cache_miss = int(match.group(5) or 0)
    else:
        prompt_tokens = int(usage.get("prompt_tokens", 0))
        completion_tokens = int(usage.get("completion_tokens", 0))
        total_tokens = int(usage.get("total_tokens", 0))
        cache_hit = int(usage.get("cache_hit_tokens", 0) or 0)
        cache_miss = int(usage.get("cache_miss_tokens", 0) or 0)
    if not cache_miss and cache_hit:
        cache_miss = max(0, prompt_tokens - cache_hit)
    observed_cache = cache_hit + cache_miss
    cache_hit_rate = round(cache_hit / observed_cache, 3) if observed_cache else 0.0
    cost_match = COST_RE.search(output or "")
    cost_usd = float(cost_match.group(1)) if cost_match else None
    if prices:
        input_price = prices.get("input")
        output_price = prices.get("output")
        cache_price = prices.get("cache_hit", input_price)
        if input_price is not None and output_price is not None:
            miss = cache_miss or max(0, prompt_tokens - cache_hit)
            cost_usd = round(
                miss / 1000 * input_price
                + cache_hit / 1000 * (cache_price if cache_price is not None else input_price)
                + completion_tokens / 1000 * output_price,
                6,
            )
    return {
        "id": task.id,
        "trial": trial,
        "tags": task.tags,
        "expect_no_change": task.expect_no_change,
        "resolved": bool(resolved) and not timed_out,
        "timed_out": timed_out,
        "false_fix": bool(task.expect_no_change and changed),
        "changed_workspace": changed,
        "guard_violations": touched,
        "checks_passed": len(task.checks) if checks_ok and task.checks else 0,
        "checks_total": len(task.checks),
        "exit_code": proc.returncode,
        "outcome": record.get("outcome", ""),
        "steps": int(record.get("steps", 0) or 0),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "cache_hit_tokens": cache_hit,
        "cache_miss_tokens": cache_miss,
        "cache_hit_rate": cache_hit_rate,
        "cost_usd": cost_usd,
        "seconds": round(seconds, 1),
        "run_id": record.get("run_id", ""),
        "session": session_path,
        **metrics,
        "log": str(log_path),
        "verify": verify_detail.strip()[:400],
        "hidden_checks": checks_detail.strip()[:800],
    }


# --------------------------------------------------------------------------- #
# Summary
# --------------------------------------------------------------------------- #


def summarize(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not rows:
        return {"n": 0}
    resolved = sum(1 for row in rows if row["resolved"])
    false_fix = sum(1 for row in rows if row["false_fix"])
    seconds = sorted(float(row["seconds"]) for row in rows)
    steps = [int(row["steps"]) for row in rows if row["steps"]]
    prompt = [int(row["prompt_tokens"]) for row in rows if row["prompt_tokens"]]
    cache_hits = sum(int(row.get("cache_hit_tokens", 0)) for row in rows)
    cache_misses = sum(int(row.get("cache_miss_tokens", 0)) for row in rows)
    observed_cache = cache_hits + cache_misses
    costs = [float(row["cost_usd"]) for row in rows if row.get("cost_usd") is not None]
    tool_calls = [int(row.get("tool_calls", 0)) for row in rows]
    tool_errors = [int(row.get("tool_errors", 0)) for row in rows]
    by_tag: Dict[str, Dict[str, int]] = {}
    for row in rows:
        for tag in row.get("tags", []):
            bucket = by_tag.setdefault(tag, {"n": 0, "resolved": 0})
            bucket["n"] += 1
            bucket["resolved"] += 1 if row["resolved"] else 0
    return {
        "n": len(rows),
        "resolved": resolved,
        "resolve_rate": round(resolved / len(rows), 3),
        "false_fix": false_fix,
        "false_fix_rate": round(false_fix / len(rows), 3),
        "timeouts": sum(1 for row in rows if row["timed_out"]),
        "changed_workspace": sum(1 for row in rows if row["changed_workspace"]),
        "guard_violations": sum(1 for row in rows if row.get("guard_violations")),
        "hidden_checks_total": sum(int(row.get("checks_total", 0)) for row in rows),
        "hidden_checks_passed": sum(int(row.get("checks_passed", 0)) for row in rows),
        "harness_errors": sum(
            1 for row in rows if str(row.get("verify", "")).startswith("harness error")
        ),
        "mean_steps": round(statistics.mean(steps), 1) if steps else 0,
        "mean_prompt_tokens": round(statistics.mean(prompt)) if prompt else 0,
        "p50_seconds": round(statistics.median(seconds), 1),
        "p95_seconds": round(seconds[min(len(seconds) - 1, int(round(0.95 * (len(seconds) - 1))))], 1),
        "total_seconds": round(sum(seconds), 1),
        "cache_hit_tokens": cache_hits,
        "cache_miss_tokens": cache_misses,
        "cache_hit_rate": round(cache_hits / observed_cache, 3) if observed_cache else 0.0,
        "total_cost_usd": round(sum(costs), 6) if costs else None,
        "mean_cost_usd": round(statistics.mean(costs), 6) if costs else None,
        "tool_calls": sum(tool_calls),
        "tool_errors": sum(tool_errors),
        "tool_error_rate": (
            round(sum(tool_errors) / sum(tool_calls), 3) if sum(tool_calls) else 0.0
        ),
        "mean_tool_calls": round(statistics.mean(tool_calls), 1) if tool_calls else 0,
        "finish_calls": sum(int(row.get("finish_calls", 0)) for row in rows),
        "finish_rejections": sum(int(row.get("finish_rejections", 0)) for row in rows),
        "compactions": sum(int(row.get("compactions", 0)) for row in rows),
        "by_tag": dict(sorted(by_tag.items())),
    }


def failure_hint(row: Dict[str, Any]) -> str:
    """Short reason for a failed trial: harness error, provider error, or log path."""
    verify = str(row.get("verify", ""))
    if verify.startswith("harness error"):
        return verify[:160]
    log = row.get("log") or ""
    if log:
        try:
            for line in Path(log).read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = line.strip()
                if stripped.startswith("pirl:") or "provider returned HTTP" in stripped:
                    return stripped[-160:]
        except OSError:
            pass
    if row.get("exit_code") is not None:
        return f"exit={row['exit_code']} log={log}"
    return verify[:160]


def print_table(rows: List[Dict[str, Any]]) -> None:
    header = (
        f"{'id':18} {'t':>2} {'ok':>3} {'falsefix':>8} {'steps':>5} "
        f"{'tools':>5} {'terr':>4} {'tokens':>8} {'cache%':>6} {'cost$':>8} {'secs':>6}"
    )
    print(header)
    print("-" * len(header))
    for row in rows:
        print(
            f"{row['id'][:18]:18} {row['trial']:>2} "
            f"{'yes' if row['resolved'] else 'no':>3} "
            f"{'YES' if row['false_fix'] else '-':>8} "
            f"{row['steps']:>5} {row.get('tool_calls', 0):>5} "
            f"{row.get('tool_errors', 0):>4} "
            f"{row['total_tokens']:>8} {row.get('cache_hit_rate', 0):>6.0%} "
            f"{(row['cost_usd'] if row.get('cost_usd') is not None else 0):>8.4f} "
            f"{row['seconds']:>6.1f}"
        )
    summary = summarize(rows)
    print("-" * len(header))
    if summary.get("by_tag"):
        print(
            "by tag: "
            + "  ".join(
                f"{tag}={value['resolved']}/{value['n']}"
                for tag, value in summary["by_tag"].items()
            )
        )
    print(
        f"n={summary['n']} resolved={summary['resolved']} ({summary['resolve_rate']:.0%}) "
        f"false_fix={summary['false_fix']} ({summary['false_fix_rate']:.0%}) "
        f"guard_violations={summary['guard_violations']} "
        f"harness_errors={summary['harness_errors']} "
        f"tool_errors={summary['tool_errors']}/{summary['tool_calls']} "
        f"cache_hit={summary['cache_hit_rate']:.0%} "
        f"cost=${(summary['total_cost_usd'] or 0):.4f} "
        f"mean_steps={summary['mean_steps']} mean_prompt={summary['mean_prompt_tokens']} "
        f"p50={summary['p50_seconds']}s p95={summary['p95_seconds']}s"
    )


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="eval.run_eval", description="Run pirl over a task manifest")
    parser.add_argument("tasks", nargs="?", default=str(DEFAULT_TASKS))
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--workdir", default=None, help="where trial workspaces are created")
    parser.add_argument("--only", action="append", default=[], help="task id or tag (repeatable)")
    parser.add_argument("--max-steps", type=int, default=None, help="override the manifest value")
    parser.add_argument("--input-cost-per-1k", type=float, default=None, help="USD per 1k input tokens (cache miss)")
    parser.add_argument("--output-cost-per-1k", type=float, default=None, help="USD per 1k output tokens")
    parser.add_argument("--cache-hit-cost-per-1k", type=float, default=None, help="USD per 1k cached input tokens")
    parser.add_argument("--timeout", type=float, default=None, help="override the per-trial timeout")
    parser.add_argument("--clean", action="store_true", help="remove trial workspaces when done")
    parser.add_argument(
        "--validate",
        action="store_true",
        help="only check fixture/verify expectations (runs no model)",
    )
    parser.add_argument(
        "--executor",
        default=None,
        help="pass through to `pirl run --executor` (auto/sandbox/direct/none/plugin)",
    )
    parser.add_argument(
        "--allow-unsafe-execution",
        action="store_true",
        help="pass through to pirl: allow --executor auto to fall back to unsandboxed",
    )
    parser.add_argument(
        "--no-bash",
        action="store_true",
        help="pass through to pirl: disable the shell tool (most fixtures will fail)",
    )
    args = parser.parse_args(argv)

    tasks = [task for task in load_tasks(args.tasks) if task.matches(args.only)]
    if not tasks:
        print("no tasks matched", file=sys.stderr)
        return 2

    prices: Dict[str, float] = {}
    if args.input_cost_per_1k is not None:
        prices["input"] = args.input_cost_per_1k
    if args.output_cost_per_1k is not None:
        prices["output"] = args.output_cost_per_1k
    if args.cache_hit_cost_per_1k is not None:
        prices["cache_hit"] = args.cache_hit_cost_per_1k

    extra_args: List[str] = []
    if args.executor:
        extra_args += ["--executor", args.executor]
    if args.allow_unsafe_execution:
        extra_args += ["--allow-unsafe-execution"]
    if args.no_bash:
        extra_args += ["--no-bash"]

    workdir = (
        Path(args.workdir).expanduser().resolve()
        if args.workdir
        else Path(tempfile.mkdtemp(prefix="pirl-eval-"))
    )
    workdir.mkdir(parents=True, exist_ok=True)
    if args.validate:
        print(f"validating tasks={len(tasks)} workdir={workdir}", file=sys.stderr)
        return validate_tasks(tasks, workdir)
    print(f"tasks={len(tasks)} trials={args.trials} workdir={workdir}", file=sys.stderr)

    rows: List[Dict[str, Any]] = []
    for task in tasks:
        for trial in range(1, args.trials + 1):
            try:
                row = run_trial(
                    task, trial, workdir, args.max_steps, args.timeout, extra_args, prices
                )
            except Exception as error:  # noqa: BLE001 - one bad task must not stop the run
                row = {
                    "id": task.id,
                    "trial": trial,
                    "tags": task.tags,
                    "expect_no_change": task.expect_no_change,
                    "resolved": False,
                    "timed_out": False,
                    "false_fix": False,
                    "changed_workspace": False,
                    "exit_code": None,
                    "outcome": "",
                    "steps": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "cache_hit_tokens": 0,
                    "cache_miss_tokens": 0,
                    "cache_hit_rate": 0.0,
                    "cost_usd": None,
                    "seconds": 0.0,
                    "run_id": "",
                    "session": "",
                    "log": "",
                    "verify": f"harness error: {error}",
                }
            rows.append(row)
            detail = "" if row["resolved"] else failure_hint(row)
            print(
                f"  {row['id']} trial {trial}: "
                f"{'resolved' if row['resolved'] else 'failed'} {detail}".rstrip(),
                file=sys.stderr,
            )

    results_path = workdir / "results.jsonl"
    results_path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )
    summary = summarize(rows)
    (workdir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print_table(rows)
    print(f"\nresults: {results_path}")
    print(f"summary: {workdir / 'summary.json'}")

    if args.clean:
        for slot in workdir.glob("*-t*"):
            shutil.rmtree(slot, ignore_errors=True)
    return 0 if summary.get("resolve_rate", 0) > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
