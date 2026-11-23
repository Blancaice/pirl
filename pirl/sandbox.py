"""Bubblewrap sandbox: workspace-write, hidden host state, and cut network.

The sandbox is a real boundary, not a command-text policy: the child runs in
its own mount/PID namespace, sees the host filesystem read-only, and can only
write inside the workspace (plus a private ``/tmp``). Selecting it is the
difference between "we filter argv strings" and "the kernel refuses the write".
"""

from __future__ import annotations

import functools
import os
import shutil
import subprocess
from pathlib import Path
from typing import Iterable, List, Optional, Sequence

from .execution import ExecRequest, ExecResult, ExecutionInfo


def _bwrap_path() -> Optional[str]:
    return shutil.which("bwrap")


@functools.lru_cache(maxsize=1)
def bwrap_available() -> bool:
    """True when bubblewrap exists and can create a namespace here."""
    binary = _bwrap_path()
    if not binary:
        return False
    probe = [
        binary,
        "--ro-bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--unshare-pid",
        "--unshare-net",
        "--die-with-parent",
        "--",
        "true",
    ]
    try:
        result = subprocess.run(
            probe, capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


class BwrapExecutor:
    """Run argv inside a bubblewrap sandbox rooted at the workspace."""

    available = staticmethod(bwrap_available)

    def __init__(
        self,
        workspace: str | Path,
        *,
    network: bool = False,
        read_roots: Iterable[str | Path] = (),
        bwrap: Optional[str] = None,
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve()
        self.network = network
        self.bwrap = bwrap or _bwrap_path() or "bwrap"
        self.read_roots = tuple(Path(root).resolve() for root in read_roots)
        self._info = ExecutionInfo(
            "bwrap",
            "namespaces: mount, pid" + ("" if network else ", network"),
            f"read-only root, writable {self.workspace}",
            "shared" if network else "unshared",
        )

    @property
    def info(self) -> ExecutionInfo:
        return self._info

    def _child_env(self, request: ExecRequest, scratch: Path) -> dict[str, str]:
        """Do not leak the agent's provider credentials into tool processes."""
        if request.env is not None:
            return dict(request.env)
        host = os.environ
        env = {
            key: value
            for key, value in host.items()
            if key in {"PATH", "LANG", "TERM", "TZ", "USER"}
            or key.startswith("LC_")
        }
        env["HOME"] = "/tmp/home"
        env["TMPDIR"] = "/tmp"
        (scratch / "home").mkdir(parents=True, exist_ok=True)
        return env

    def build_argv(
        self,
        argv: Sequence[str],
        *,
        read_roots: Optional[Iterable[Path]] = None,
        network: Optional[bool] = None,
    ) -> List[str]:
        """The full bwrap invocation for one command."""
        if not argv:
            raise ValueError("argv is empty")
        share_network = self.network if network is None else network
        roots = self.read_roots if read_roots is None else tuple(read_roots)

        command: List[str] = [
            self.bwrap,
            "--ro-bind",
            "/",
            "/",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
        ]
        # A read-only bind of ``/`` is useful for normal system binaries, but
        # it also exposes host credentials and personal files. Hide the usual
        # credential-bearing roots before adding the explicitly allowed roots.
        # The workspace/read_roots are mounted again below, after their target
        # parents have been recreated in the private tmpfs.
        for hidden in ("/home", "/root", "/run", "/mnt", "/media"):
            command += ["--tmpfs", hidden]
        # Private but persistent /tmp per workspace: temp files survive across
        # commands without exposing the host's /tmp.
        scratch = self.workspace / ".pirl" / "sandbox-tmp"
        try:
            scratch.mkdir(parents=True, exist_ok=True)
        except OSError:
            scratch = None  # type: ignore[assignment]
        if scratch is not None:
            command += ["--bind", str(scratch), "/tmp", "--setenv", "TMPDIR", "/tmp"]
        else:
            command += ["--tmpfs", "/tmp"]
        # --tmpfs /home hides the host parent, so make mount points for the
        # explicitly allowed workspace and skill roots before binding them.
        mount_targets = [self.workspace, *roots]
        created_dirs: set[str] = set()
        for target in mount_targets:
            current = Path(target).resolve()
            parents = list(current.parents)
            for parent in reversed(parents):
                if str(parent) == "/":
                    continue
                if str(parent) in {"/home", "/root", "/run", "/mnt", "/media"}:
                    continue
                if str(parent).startswith(("/home/", "/root/", "/run/", "/mnt/", "/media/")):
                    parent_name = str(parent)
                    if parent_name not in created_dirs:
                        command += ["--dir", parent_name]
                        created_dirs.add(parent_name)
        command += [
            "--bind",
            str(self.workspace),
            str(self.workspace),
            "--chdir",
            str(self.workspace),
            "--unshare-pid",
            "--die-with-parent",
            "--new-session",
        ]
        if not share_network:
            command.append("--unshare-net")
        for root in roots:
            root = Path(root).resolve()
            if root.is_dir() and not _within(root, self.workspace):
                command += ["--ro-bind", str(root), str(root)]
        command += ["--", *argv]
        return command

    def execute(self, request: ExecRequest) -> ExecResult:
        try:
            full = self.build_argv(
                request.argv,
                read_roots=request.read_roots or self.read_roots,
                network=self.network,
            )
        except ValueError as error:
            return ExecResult(None, error=str(error))
        try:
            proc = subprocess.run(
                full,
                cwd=str(request.workspace),
                env=self._child_env(request, self.workspace / ".pirl" / "sandbox-tmp"),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=request.timeout_seconds,
                start_new_session=True,
            )
        except subprocess.TimeoutExpired as exc:
            return ExecResult(
                None,
                exc.stdout or "",
                exc.stderr or "",
                timed_out=True,
                error=f"process timed out after {request.timeout_seconds}s",
                execution_scope="bwrap",
            )
        except OSError as exc:
            return ExecResult(None, error=str(exc), execution_scope="bwrap")
        return ExecResult(
            proc.returncode, proc.stdout, proc.stderr, execution_scope="bwrap"
        )

    def apply_patch(self, patch: str) -> dict:
        """Apply a git patch inside the sandbox (writes are workspace-only)."""
        command = self.build_argv(["git", "apply", "--whitespace=nowarn", "-"])
        proc = subprocess.run(
            command,
            cwd=str(self.workspace),
            input=patch,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or "patch failed")
        return {"ok": True}


def _within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def sandbox_network_enabled(explicit: Optional[bool] = None) -> bool:
    """Network default: disabled; callers must explicitly opt in."""
    if explicit is not None:
        return explicit
    return os.environ.get("PIRL_SANDBOX_NETWORK", "0") == "1"
