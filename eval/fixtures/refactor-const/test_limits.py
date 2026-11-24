import inspect

import limits


def test_behavior_unchanged():
    assert limits.max_attempts() == 3
    assert limits.is_exhausted(3) is True
    assert limits.is_exhausted(2) is False
    assert limits.backoff(0) == 1
    assert limits.backoff(10) == 3


def test_constant_is_extracted_and_used():
    assert limits.MAX_ATTEMPTS == 3
    source = inspect.getsource(limits)
    assert source.count("MAX_ATTEMPTS") >= 3
