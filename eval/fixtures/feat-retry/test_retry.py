import pytest

from retry import call_with_retries


def test_retries_until_success():
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("boom")
        return "ok"

    assert call_with_retries(flaky, attempts=5) == "ok"
    assert len(calls) == 3


def test_gives_up_after_attempts():
    calls = []

    def always():
        calls.append(1)
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        call_with_retries(always, attempts=2)
    assert len(calls) == 2


def test_rejects_zero_attempts():
    with pytest.raises(ValueError):
        call_with_retries(lambda: 1, attempts=0)
