"""SWE-bench predictions driver: pirl side only, scoring stays official.

For every instance: clone the repo, check out ``base_commit``, run pirl on the
issue text, then record ``git diff`` as the prediction patch. The official
harness (``swebench.harness.run_evaluation``) applies ``test_patch`` and scores.

    python -m eval.swebench --limit 10 --out predictions.jsonl
    python -m eval.swebench --jsonl swe_lite.jsonl --instance-id django__django-11099
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

PIRL_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATASET = "SWE-bench/SWE-bench_Lite"


def select_instances(
    rows: Iterable[Dict[str, Any]],
    *,
    instance_ids: Iterable[str] = (),
    limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    wanted = set(instance_ids)
    chosen = [row for row in rows if not wanted or row.get("instance_id") in wanted]
    if limit is not None and limit > 0:
        chosen = chosen[:limit]
    return chosen


def load_instances(
    *,
    jsonl: Optional[str] = None,
    dataset: str = DEFAULT_DATASET,
    split: str = "test",
) -> List[Dict[str, Any]]:
    if jsonl:
        path = Path(jsonl).expanduser()
        rows = [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    else:
        from datasets import load_dataset  # imported lazily: not needed with --jsonl

        rows = list(load_dataset(dataset, split=split))
    return [dict(row) for row in rows]


def prediction(instance_id: str, patch: str, model_name: str) -> Dict[str, str]:
    return {
        "instance_id": instance_id,
        "model_name_or_path": model_name,
        "model_patch": patch,
    }


def run_instance(
    row: Dict[str, Any],
    *,
    workdir: Path,
    max_steps: int,
    timeout: float,
    executor: str = "auto",
    allow_unsafe_execution: bool = False,
    no_progress_limit: Optional[int] = None,
) -> Dict[str, str]:
    instance_id = str(row["instance_id"])
    slot = workdir / instance_id
    workspace = slot / "repo"
    slot.mkdir(parents=True, exist_ok=True)
    if not workspace.is_dir():
        subprocess.run(
            [
                "git",
                "clone",
                "--quiet",
                f"https://github.com/{row['repo']}",
                str(workspace),
            ],
            check=True,
            timeout=1800,
        )
    subprocess.run(
        ["git", "-C", str(workspace), "checkout", "--quiet", str(row["base_commit"])],
        check=True,
        timeout=300,
    )
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pirl",
            "run",
            str(row["problem_statement"]),
            "--cwd",
            str(workspace),
            "--max-steps",
            str(max_steps),
            "--no-stream",
            "--approval",
            "auto",
            "--executor",
            executor,
        ]
        + (["--allow-unsafe-execution"] if allow_unsafe_execution else [])
        + (
            ["--no-progress-limit", str(no_progress_limit)]
            if no_progress_limit is not None
            else []
        ),
        cwd=str(PIRL_ROOT),
        timeout=timeout,
    )
    diff = subprocess.run(
        ["git", "-C", str(workspace), "diff"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    return prediction(instance_id, diff, "pirl")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="eval.swebench", description="Produce SWE-bench predictions with pirl")
    parser.add_argument("--dataset", default=DEFAULT_DATASET)
    parser.add_argument("--split", default="test")
    parser.add_argument("--jsonl", default=None, help="read instances from a JSONL file instead of HF")
    parser.add_argument("--instance-id", action="append", default=[], help="only these instances (repeatable)")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--out", default="predictions.jsonl")
    parser.add_argument("--workdir", default=None)
    parser.add_argument("--max-steps", type=int, default=40)
    parser.add_argument("--timeout", type=float, default=1800.0)
    parser.add_argument("--model-name", default="pirl")
    parser.add_argument("--executor", default="auto", help="pass through to pirl run --executor")
    parser.add_argument(
        "--allow-unsafe-execution",
        action="store_true",
        help="pass through to pirl: allow auto to fall back to direct",
    )
    parser.add_argument(
        "--no-progress-limit",
        type=int,
        default=None,
        help="pass through to pirl run: allow more no-progress turns",
    )
    args = parser.parse_args(argv)

    rows = load_instances(jsonl=args.jsonl, dataset=args.dataset, split=args.split)
    chosen = select_instances(rows, instance_ids=args.instance_id, limit=args.limit)
    if not chosen:
        print("no instances selected", file=sys.stderr)
        return 2

    workdir = (
        Path(args.workdir).expanduser().resolve()
        if args.workdir
        else Path(tempfile.mkdtemp(prefix="swe-"))
    )
    workdir.mkdir(parents=True, exist_ok=True)
    out = Path(args.out).expanduser()
    print(f"instances={len(chosen)} workdir={workdir} out={out}", file=sys.stderr)

    with out.open("w", encoding="utf-8") as handle:
        for row in chosen:
            instance_id = str(row["instance_id"])
            try:
                record = run_instance(
                    row,
                    workdir=workdir,
                    max_steps=args.max_steps,
                    timeout=args.timeout,
                    executor=args.executor,
                    allow_unsafe_execution=args.allow_unsafe_execution,
                    no_progress_limit=args.no_progress_limit,
                )
            except subprocess.TimeoutExpired:
                print(f"{instance_id}: timeout, empty patch", file=sys.stderr)
                record = prediction(instance_id, "", args.model_name)
            except Exception as error:  # noqa: BLE001 - keep going, record empty patch
                print(f"{instance_id}: {error}", file=sys.stderr)
                record = prediction(instance_id, "", args.model_name)
            record["model_name_or_path"] = args.model_name
            handle.write(json.dumps(record) + "\n")
            handle.flush()
            print(f"{instance_id}: patch_bytes={len(record['model_patch'])}", file=sys.stderr)

    print(f"predictions: {out}")
    print(
        "score with: python -m swebench.harness.run_evaluation "
        f"--dataset_name {args.dataset} --predictions {out} --max_workers 4 --run_id pirl",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
