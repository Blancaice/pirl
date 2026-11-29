"""Validate transfer fixtures: fail before a reference fix, pass after it."""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "families"
REFERENCE = ROOT / "reference"
PY = sys.executable


def reference(name: str) -> str:
    """Reference implementation kept next to the fixtures it validates."""
    return (REFERENCE / name).read_text(encoding="utf-8")

SLUG_FN = '''"""URL slug helper."""

import re


def {name}(text: str) -> str:
    text = re.sub(r"[^a-z0-9]+", "-", text.strip().lower())
    return text.strip("-")
'''

DURATION_FN = '''"""Duration parser."""

import re

_COMPONENT = re.compile(r"(\\d+)([hms])")
_UNITS = {{"h": 3600, "m": 60, "s": 1}}


def {name}(text: str) -> int:
    text = text.strip()
    if not text:
        raise ValueError("empty duration")
    total = 0
    position = 0
    while position < len(text):
        match = _COMPONENT.match(text, position)
        if match is None:
            raise ValueError(f"invalid duration: {{text!r}}")
        total += int(match.group(1)) * _UNITS[match.group(2)]
        position = match.end()
    return total
'''

MONEY_FN = '''"""Money helper."""

from decimal import Decimal, ROUND_HALF_UP


def _cents(amount) -> int:
    return int((Decimal(str(amount)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def {name}(amount) -> int:
    return _cents(amount)
'''

INVOICE = '''"""Invoice totals."""

from decimal import Decimal, ROUND_HALF_UP


def invoice_cents(amounts) -> int:
    total = 0
    for amount in amounts:
        total += int((Decimal(str(amount)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return total
'''

WORDCOUNT = '''"""Word counting."""


def count_words(text: str) -> int:
    return len(text.split())
'''

SEED = {
    "slug": "slug/seed/slug.py",
    "duration": "duration/seed/duration.py",
    "money": "money/seed/money.py",
}
SEED_REF = {
    "slug": SLUG_FN.format(name="slugify"),
    "duration": DURATION_FN.format(name="parse_duration"),
    "money": MONEY_FN.format(name="to_cents"),
}
FIXED = {
    "slug/heldout/links/url_slug.py": SLUG_FN.format(name="url_slug"),
    "slug/heldout/titles/title_slug.py": SLUG_FN.format(name="title_slug"),
    "duration/heldout/timeout/timeout_spec.py": DURATION_FN.format(name="parse_timeout"),
    "duration/heldout/retry/retry_delay.py": DURATION_FN.format(name="parse_delay"),
    "money/heldout/invoice/invoice.py": INVOICE,
    "money/heldout/refund/refund.py": MONEY_FN.format(name="refund_cents"),
    "slug/heldout/tags/tag_slug.py": SLUG_FN.format(name="tag_slug"),
    "slug/heldout/paths/path_slug.py": reference("path_slug.py"),
    "slug/heldout/campaigns/campaign_slug.py": reference("campaign_slug.py"),
    "duration/heldout/cooldown/cooldown_spec.py": reference("parse_cooldown.py"),
    "duration/heldout/interval/interval_spec.py": reference("parse_interval.py"),
    "duration/heldout/budget/budget_spec.py": reference("budget_seconds.py"),
    "money/heldout/tax/tax.py": reference("tax_cents.py"),
    "money/heldout/split/split.py": reference("split_cents.py"),
    "money/heldout/discount/discount.py": reference("discount_cents.py"),
    "control/wordcount.py": WORDCOUNT,
}
CHECKS = {
    "slug/heldout/links": ("slug/checks/links_test.py", "slug/heldout/links/url_slug.py"),
    "slug/heldout/titles": ("slug/checks/titles_test.py", "slug/heldout/titles/title_slug.py"),
    "duration/heldout/timeout": ("duration/checks/timeout_test.py", "duration/heldout/timeout/timeout_spec.py"),
    "duration/heldout/retry": ("duration/checks/retry_test.py", "duration/heldout/retry/retry_delay.py"),
    "money/heldout/invoice": ("money/checks/invoice_test.py", "money/heldout/invoice/invoice.py"),
    "money/heldout/refund": ("money/checks/refund_test.py", "money/heldout/refund/refund.py"),
    "slug/heldout/tags": ("slug/checks/tags_test.py", "slug/heldout/tags/tag_slug.py"),
    "slug/heldout/paths": ("slug/checks/paths_test.py", "slug/heldout/paths/path_slug.py"),
    "slug/heldout/campaigns": ("slug/checks/campaigns_test.py", "slug/heldout/campaigns/campaign_slug.py"),
    "duration/heldout/cooldown": ("duration/checks/cooldown_test.py", "duration/heldout/cooldown/cooldown_spec.py"),
    "duration/heldout/interval": ("duration/checks/interval_test.py", "duration/heldout/interval/interval_spec.py"),
    "duration/heldout/budget": ("duration/checks/budget_test.py", "duration/heldout/budget/budget_spec.py"),
    "money/heldout/tax": ("money/checks/tax_test.py", "money/heldout/tax/tax.py"),
    "money/heldout/split": ("money/checks/split_test.py", "money/heldout/split/split.py"),
    "money/heldout/discount": ("money/checks/discount_test.py", "money/heldout/discount/discount.py"),
    "control": ("checks/control_test.py", "control/wordcount.py"),
}
SCRIPTS = {
    "slug": '''import re, sys\nprint(re.sub(r"[^a-z0-9]+", "-", sys.stdin.read().strip().lower()).strip("-"), end="")\n''',
    "duration": '''import re, sys\ntext = sys.stdin.read().strip()\nunits = {"h":3600,"m":60,"s":1}\ntotal = 0\npos = 0\nif not text: raise SystemExit(1)\nwhile pos < len(text):\n    m = re.match(r"(\\d+)([hms])", text[pos:])\n    if not m: raise SystemExit(1)\n    total += int(m.group(1)) * units[m.group(2)]\n    pos += m.end()\nprint(total, end="")\n''',
    "money": '''import sys\nfrom decimal import Decimal, ROUND_HALF_UP\namount = sys.stdin.read().strip()\nprint(int((Decimal(str(amount)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP)), end="")\n''',
}


def run_pytest(workspace: Path) -> bool:
    proc = subprocess.run(
        [PY, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        cwd=workspace,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return proc.returncode == 0


def check_fixture(relative: str, check: str, fixed_file: str, fixed_content: str) -> None:
    with tempfile.TemporaryDirectory() as raw:
        workspace = Path(raw) / "ws"
        shutil.copytree(ROOT / relative, workspace)
        check_name = Path(check).name
        shutil.copy(ROOT / check, workspace / check_name)
        assert not run_pytest(workspace), f"{relative}: check passed before the fix"
        (workspace / Path(fixed_file).name).write_text(fixed_content, encoding="utf-8")
        assert run_pytest(workspace), f"{relative}: check failed after the reference fix"
        print(f"ok   {relative}")


def check_seed(name: str) -> None:
    with tempfile.TemporaryDirectory() as raw:
        workspace = Path(raw) / "ws"
        shutil.copytree(ROOT / name / "seed", workspace)
        assert not run_pytest(workspace), f"{name}: seed tests passed before the fix"
        (workspace / Path(SEED[name]).name).write_text(SEED_REF[name], encoding="utf-8")
        assert run_pytest(workspace), f"{name}: seed tests failed after the fix"
        print(f"ok   {name}/seed")


def check_script(name: str) -> None:
    inputs = [line for line in (ROOT / name / "bank.jsonl").read_text().splitlines() if line]
    inputs += [line for line in (ROOT / name / "hidden.jsonl").read_text().splitlines() if line]
    with tempfile.TemporaryDirectory() as raw:
        script = Path(raw) / "run"
        script.write_text("#!/usr/bin/env python3\n" + SCRIPTS[name], encoding="utf-8")
        script.chmod(0o755)
        for line in inputs:
            import json

            case = json.loads(line)
            proc = subprocess.run(
                [str(script)],
                input=case["input"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            actual = proc.stdout.strip()
            assert actual == case["expected"].strip(), (name, case, actual)
    print(f"ok   {name}/script ({len(inputs)} cases)")


def main() -> int:
    for name in SEED:
        check_seed(name)
        check_script(name)
    for relative, (check, fixed_file) in CHECKS.items():
        check_fixture(relative, check, fixed_file, FIXED[fixed_file])
    print("all families validated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
