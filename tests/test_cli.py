"""CLI surface: the temporary step cap and its overrides."""

from pirl.cli import TEMP_MAX_STEPS, _build_parser


def _run_args(*extra):
    return _build_parser().parse_args(["run", "task", *extra])


def test_temporary_step_cap_is_the_default():
    assert TEMP_MAX_STEPS == 20
    assert _run_args().max_steps == TEMP_MAX_STEPS


def test_step_cap_can_be_overridden():
    assert _run_args("--max-steps", "5").max_steps == 5


def test_step_cap_can_be_disabled_with_zero():
    assert _run_args("--max-steps", "0").max_steps == 0

def test_verify_rejects_disabled_execution(tmp_path, capsys):
    from pirl.cli import main

    code = main(
        ["run", "task", "--cwd", str(tmp_path), "--no-bash", "--verify", "true"]
    )
    assert code == 2
    assert "--verify needs process execution" in capsys.readouterr().err


def test_runs_command_prints_nothing_for_an_empty_workspace(tmp_path, capsys):
    from pirl.cli import main

    assert main(["runs", "--cwd", str(tmp_path)]) == 0
    assert "no runs" in capsys.readouterr().out

def test_context_budget_flag():
    assert _run_args().context_budget is None
    assert _run_args("--context-budget", "32000").context_budget == 32000

def test_cost_env_fallback(monkeypatch):
    from pirl.cli import _float_env

    monkeypatch.setenv("PIRL_COST_INPUT_PER_1K", "0.5")
    assert _float_env("PIRL_COST_INPUT_PER_1K") == 0.5
    assert _float_env("PIRL_COST_NOT_SET") is None
    monkeypatch.setenv("PIRL_COST_OUTPUT_PER_1K", "not-a-number")
    assert _float_env("PIRL_COST_OUTPUT_PER_1K") is None

def test_no_subcommand_defaults_to_chat():
    from pirl.cli import _argv_with_default

    assert _argv_with_default([]) == ["chat"]
    assert _argv_with_default(["run", "task"]) == ["run", "task"]
    assert _argv_with_default(["--help"]) == ["--help"]
    assert _argv_with_default(["chat"]) == ["chat"]

def test_env_lookup_reads_workspace_and_keeps_cwd_precedence(tmp_path, monkeypatch):
    import os

    from pirl.cli import _load_environment

    launch = tmp_path / "launch"
    workspace = tmp_path / "ws"
    launch.mkdir()
    workspace.mkdir()
    (workspace / ".env").write_text("PIRL_MODEL=from-workspace\nPIRL_BASE_URL=ws-url\n", encoding="utf-8")
    (launch / ".env").write_text("PIRL_MODEL=from-cwd\n", encoding="utf-8")

    monkeypatch.chdir(launch)
    for key in ("PIRL_MODEL", "PIRL_BASE_URL"):
        monkeypatch.delenv(key, raising=False)
    try:
        candidates = _load_environment(workspace, package_root=tmp_path / "no-root")
        assert [c.name for c in candidates] == [".env", ".env", ".env"]
        assert os.environ["PIRL_MODEL"] == "from-cwd"      # cwd wins
        assert os.environ["PIRL_BASE_URL"] == "ws-url"     # workspace fills gaps
    finally:
        os.environ.pop("PIRL_MODEL", None)
        os.environ.pop("PIRL_BASE_URL", None)

def test_run_defaults_to_auto_sandbox_and_shared_network():
    args = _run_args()
    assert args.executor == "auto"
    assert args.approval is None
    assert args.no_network is False
    assert _run_args("--no-network").no_network is True
    assert _run_args("--executor", "sandbox").executor == "sandbox"
