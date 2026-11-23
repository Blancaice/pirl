"""Pytest path setup so ``from calc import ...`` works from any cwd."""

import os
import sys

_REPO_ROOT = os.path.dirname(os.path.abspath(__file__))

if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)
