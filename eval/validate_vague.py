"""Validate vague fixtures: hidden checks fail before the reference fix, pass after."""
import shutil
import sys
import tempfile
from pathlib import Path

from eval.run_eval import isolated_env, load_tasks, materialize, run_hidden_checks
from eval.validate_hard import REFERENCES

ROOT = Path(__file__).resolve().parent.parent
MAPPING = {
    "vague-pricing": "hard-pricing",
    "vague-config": "hard-config",
    "vague-cache": "hard-cache",
}


def main() -> int:
    tasks = {task.id: task for task in load_tasks(ROOT / "eval" / "tasks-vague.jsonl")}
    for vague, hard in MAPPING.items():
        task = tasks[vague]
        with tempfile.TemporaryDirectory(prefix=f"vague-{vague}-") as raw:
            slot = Path(raw) / "slot"
            workspace = slot / "repo"
            slot.mkdir(parents=True)
            materialize(task, workspace)
            env = isolated_env(slot)
            before_ok, _ = run_hidden_checks(task, workspace, env)
            if before_ok:
                raise SystemExit(f"{vague}: hidden checks passed before the fix")
            for relative, content in REFERENCES[hard].items():
                path = workspace / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            after_ok, detail = run_hidden_checks(task, workspace, env)
            if not after_ok:
                raise SystemExit(f"{vague}: hidden checks failed after the fix\n{detail}")
            print(f"ok   {vague}")
    print(f"all {len(MAPPING)} vague fixtures validated")
    return 0


if __name__ == "__main__":
    sys.exit(main())
