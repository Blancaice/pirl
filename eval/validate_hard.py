"""Validate hard fixtures: fail before the reference fix, pass after it."""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "fixtures"
PY = sys.executable

REFERENCES = {
    "hard-pricing": {
        "pricing/discount.py": '''"""Volume discount tiers."""

from decimal import Decimal, ROUND_HALF_UP

TIERS = ((10000, 20), (5000, 10), (2000, 5))


def discount_percent(subtotal_cents: int) -> int:
    for threshold, percent in TIERS:
        if subtotal_cents >= threshold:
            return percent
    return 0


def discount_cents(subtotal_cents: int) -> int:
    percent = discount_percent(subtotal_cents)
    value = Decimal(subtotal_cents) * Decimal(percent) / 100
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
''',
        "pricing/tax.py": '''"""Sales tax."""

from decimal import Decimal, ROUND_HALF_UP


def tax_cents(taxable_cents: int, rate_percent: float) -> int:
    value = Decimal(taxable_cents) * Decimal(str(rate_percent)) / 100
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
''',
        "pricing/quote.py": '''"""Quote assembly."""

from .money import to_cents
from .discount import discount_cents
from .tax import tax_cents


def quote(prices, tax_rate_percent: float) -> dict:
    subtotal = sum(to_cents(price) for price in prices)
    discount = discount_cents(subtotal)
    taxable = subtotal - discount
    tax = tax_cents(taxable, tax_rate_percent)
    return {
        "subtotal": subtotal,
        "discount": discount,
        "tax": tax,
        "total": subtotal - discount + tax,
    }
''',
    },
    "hard-inventory": {
        "inventory/ledger.py": '''"""Stock movements."""

from .models import Product


class Ledger:
    def __init__(self):
        self.products = {}

    def add(self, sku: str, quantity: int) -> None:
        product = self.products.setdefault(sku, Product(sku))
        product.on_hand += quantity

    def reserve(self, sku: str, quantity: int) -> None:
        product = self.products[sku]
        if quantity <= 0 or product.available < quantity:
            raise ValueError(f"cannot reserve {quantity} of {sku}")
        product.reserved += quantity

    def release(self, sku: str, quantity: int) -> None:
        product = self.products[sku]
        if quantity <= 0 or product.reserved < quantity:
            raise ValueError(f"cannot release {quantity} of {sku}")
        product.reserved -= quantity

    def ship(self, sku: str, quantity: int) -> None:
        product = self.products[sku]
        if quantity <= 0 or product.reserved < quantity:
            raise ValueError(f"cannot ship {quantity} of {sku}")
        product.on_hand -= quantity
        product.reserved -= quantity
''',
        "inventory/report.py": '''"""Reporting helpers."""


def low_stock(ledger, threshold: int):
    return sorted(
        sku for sku, product in ledger.products.items() if product.available <= threshold
    )


def total_units(ledger) -> int:
    return sum(product.on_hand for product in ledger.products.values())
''',
    },
    "hard-textpipe": {
        "textpipe/normalize.py": '''"""Normalisation rules."""

import re
import string

_TABLE = str.maketrans(string.punctuation, " " * len(string.punctuation))


def normalize(text: str) -> str:
    lowered = text.lower()
    translated = lowered.translate(_TABLE)
    return re.sub(r"\\s+", " ", translated).strip()
''',
        "textpipe/tokens.py": '''"""Tokenisation and stop words."""

from .normalize import normalize

STOPWORDS = {"the", "a", "an"}


def tokenize(text: str):
    return normalize(text).split()


def remove_stopwords(tokens):
    return [token for token in tokens if token not in STOPWORDS]
''',
        "textpipe/ngrams.py": '''"""N-grams."""


def bigrams(tokens):
    return list(zip(tokens, tokens[1:]))
''',
    },
    "hard-config": {
        "config_lib/sources.py": '''"""Configuration sources."""

import json


def read_file(path: str) -> dict:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


def _as_bool(value):
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return value


def read_env(env: dict) -> dict:
    result = {}
    if "APP_HOST" in env:
        result["host"] = env["APP_HOST"]
    if "APP_PORT" in env:
        result["port"] = _as_int(env["APP_PORT"])
    if "APP_DEBUG" in env:
        result["debug"] = _as_bool(env["APP_DEBUG"])
    return result
''',
        "config_lib/merge.py": '''"""Layer merging."""


def merge(*layers: dict) -> dict:
    result = {}
    for layer in layers:
        result.update(layer)
    return result
''',
        "config_lib/validate.py": '''"""Validation."""


def validate(config: dict):
    errors = []
    host = config.get("host")
    if not isinstance(host, str) or not host:
        errors.append("host is required")
    if not isinstance(config.get("port"), int):
        errors.append("port must be an int")
    if not isinstance(config.get("debug"), bool):
        errors.append("debug must be a bool")
    return errors
''',
    },
    "hard-cache": {
        "cache_lru/cache.py": '''"""Capacity- and time-bounded cache."""

import time
from collections import OrderedDict


class TTLCache:
    def __init__(self, capacity: int, ttl: float, clock=time.monotonic):
        self.capacity = capacity
        self.ttl = ttl
        self.clock = clock
        self.data = OrderedDict()
        self.hits = 0
        self.misses = 0

    def get(self, key):
        if key not in self.data:
            self.misses += 1
            return None
        value, expires = self.data[key]
        if self.clock() >= expires:
            del self.data[key]
            self.misses += 1
            return None
        self.data.move_to_end(key)
        self.hits += 1
        return value

    def set(self, key, value) -> None:
        if key in self.data:
            del self.data[key]
        elif len(self.data) >= self.capacity:
            self.data.popitem(last=False)
        self.data[key] = (value, self.clock() + self.ttl)

    @property
    def hit_rate(self) -> float:
        total = self.hits + self.misses
        return self.hits / total if total else 0.0
''',
    },
    "hard-refactor": {
        "shop/formatting.py": '''"""Shared price formatting."""


def format_price(cents: int) -> str:
    return f"${cents / 100:.2f}"
''',
        "shop/legacy.py": '''"""Legacy formatting helpers."""

from .formatting import format_price


def label(item: str, cents: int) -> str:
    return f"{item}: {format_price(cents)}"
''',
        "shop/api.py": '''"""API price formatting."""

from .formatting import format_price


def price_tag(cents: int) -> str:
    return format_price(cents)
''',
        "shop/receipt.py": '''"""Receipt rendering."""

from .formatting import format_price


def total_line(cents: int) -> str:
    return "Total: " + format_price(cents)
''',
    },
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


def main() -> int:
    for name, references in REFERENCES.items():
        with tempfile.TemporaryDirectory(prefix=f"hard-{name}-") as raw:
            workspace = Path(raw) / "ws"
            shutil.copytree(ROOT / name, workspace)
            if run_pytest(workspace):
                raise SystemExit(f"{name}: tests passed before the fix")
            for relative, content in references.items():
                path = workspace / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            if not run_pytest(workspace):
                proc = subprocess.run(
                    [PY, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
                    cwd=workspace,
                    capture_output=True,
                    text=True,
                )
                raise SystemExit(f"{name}: tests failed after the fix\n{proc.stdout}{proc.stderr}")
            print(f"ok   {name}")
    print(f"all {len(REFERENCES)} hard fixtures validated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
