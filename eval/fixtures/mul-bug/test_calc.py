"""Tests for the arithmetic helpers in :mod:`calc`."""

import os
import sys

_REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from calc import add, multiply


def test_add():
    assert add(2, 3) == 5
    assert add(0, 0) == 0
    assert add(-1, 1) == 0


def test_add_floats():
    assert add(2.5, 0.5) == 3.0
    assert add(-0.5, 0.25) == -0.25


def test_multiply():
    assert multiply(2, 3) == 6
    assert multiply(0, 9) == 0
    assert multiply(-2, 4) == -8


def test_multiply_one_is_identity():
    assert multiply(7, 1) == 7
    assert multiply(1, 7) == 7
