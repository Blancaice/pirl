import random

from sampler import take


def test_take_with_seed_is_stable():
    random.seed(1234)
    values = list(range(20))
    random.shuffle(values)
    assert take(values, 3) == values[:3]
    assert len(take(values, 3)) == 3


def test_take_clamps():
    assert take([1], 5) == [1]
