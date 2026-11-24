from collect import collect


def test_first_call():
    assert collect(1) == [1]


def test_calls_are_independent():
    assert collect(2) == [2]


def test_explicit_bucket_is_used():
    bucket = [0]
    assert collect(3, bucket) == [0, 3]
    assert bucket == [0, 3]
