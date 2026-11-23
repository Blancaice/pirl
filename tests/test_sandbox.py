"""Bubblewrap sandbox: namespace shape and real filesystem enforcement."""

from pathlib import Path

import pytest

from pirl.execution import ExecRequest
from pirl.sandbox import BwrapExecutor, bwrap_available, sandbox_network_enabled

requires_bwrap = pytest.mark.skipif(not bwrap_available(), reason="bubblewrap unavailable")


def test_build_argv_shapes_the_namespace(tmp_path):
    executor = BwrapExecutor(tmp_path, network=True)
    argv = executor.build_argv(["bash", "-c", "echo hi"])
    joined = " ".join(argv)
    assert "--ro-bind / /" in joined
    assert f"--bind {tmp_path} {tmp_path}" in joined
    assert "--unshare-pid" in argv
    assert "--unshare-net" not in argv
    assert argv[-4:] == ["--", "bash", "-c", "echo hi"]


def test_network_off_adds_unshare_net(tmp_path):
    executor = BwrapExecutor(tmp_path, network=False)
    assert "--unshare-net" in executor.build_argv(["true"])
    assert executor.info.network_boundary == "unshared"


def test_network_defaults_to_disabled(monkeypatch):
    monkeypatch.delenv("PIRL_SANDBOX_NETWORK", raising=False)
    assert sandbox_network_enabled() is False
    monkeypatch.setenv("PIRL_SANDBOX_NETWORK", "1")
    assert sandbox_network_enabled() is True
    monkeypatch.setenv("PIRL_SANDBOX_NETWORK", "0")
    assert sandbox_network_enabled() is False


@requires_bwrap
def test_write_inside_workspace_is_allowed(tmp_path):
    executor = BwrapExecutor(tmp_path)
    result = executor.execute(
        ExecRequest(("bash", "-c", "echo hi > inside.txt"), tmp_path)
    )
    assert result.ok
    assert (tmp_path / "inside.txt").read_text(encoding="utf-8").strip() == "hi"


@requires_bwrap
def test_write_outside_workspace_is_denied(tmp_path):
    # pytest's tmp_path lives under /tmp, which the sandbox rebinds to its own
    # private scratch dir; use a home path to prove the read-only root.
    target = Path.home() / f".pirl-sandbox-{tmp_path.name}.txt"
    executor = BwrapExecutor(tmp_path)
    try:
        result = executor.execute(
            ExecRequest(("bash", "-c", f"touch {target}"), tmp_path)
        )
        assert not result.ok
        assert not target.exists()
    finally:
        # The host path is intentionally read-only from the sandbox's mount
        # namespace; cleanup must tolerate an absent or inaccessible target.
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass


@requires_bwrap
def test_tmp_is_private_but_persistent(tmp_path):
    name = f"scratch-{tmp_path.name}.txt"
    executor = BwrapExecutor(tmp_path)
    first = executor.execute(
        ExecRequest(("bash", "-c", f"echo x > /tmp/{name}"), tmp_path)
    )
    assert first.ok
    assert not Path("/tmp", name).exists()  # host /tmp untouched
    second = executor.execute(
        ExecRequest(("bash", "-c", f"cat /tmp/{name}"), tmp_path)
    )
    assert second.ok and "x" in second.stdout


@requires_bwrap
def test_read_root_is_mounted_read_only(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "skill.md").write_text("body", encoding="utf-8")
    workspace = tmp_path / "ws"
    workspace.mkdir()

    executor = BwrapExecutor(workspace, read_roots=(shared,))
    read = executor.execute(
        ExecRequest(("bash", "-c", f"cat {shared}/skill.md"), workspace)
    )
    assert read.ok and "body" in read.stdout
    write = executor.execute(
        ExecRequest(("bash", "-c", f"echo x > {shared}/skill.md"), workspace)
    )
    assert not write.ok


@requires_bwrap
def test_apply_patch_inside_the_sandbox(tmp_path):
    (tmp_path / "a.txt").write_text("old\n", encoding="utf-8")
    patch = (
        "diff --git a/a.txt b/a.txt\n"
        "--- a/a.txt\n"
        "+++ b/a.txt\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new\n"
    )
    BwrapExecutor(tmp_path).apply_patch(patch)
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "new\n"


@requires_bwrap
def test_tool_registry_bash_is_sandboxed(tmp_path):
    from pirl.tools import ToolRegistry, builtin_tools

    registry = ToolRegistry(tmp_path, builtin_tools(), executor=BwrapExecutor(tmp_path))
    assert registry.execute("bash", {"command": "echo hi > in.txt"}).ok
    denial = registry.execute("bash", {"command": "touch /etc/pirl-sandbox-test"})
    assert denial.error or not denial.ok
