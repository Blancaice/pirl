import pytest

from inventory.ledger import Ledger


def test_add_and_available():
    ledger = Ledger()
    ledger.add("a", 5)
    ledger.reserve("a", 3)
    assert ledger.products["a"].available == 2


def test_reserve_more_than_available_is_rejected():
    ledger = Ledger()
    ledger.add("a", 2)
    with pytest.raises(ValueError):
        ledger.reserve("a", 3)


def test_release_more_than_reserved_is_rejected():
    ledger = Ledger()
    ledger.add("a", 5)
    ledger.reserve("a", 2)
    with pytest.raises(ValueError):
        ledger.release("a", 3)


def test_ship_moves_stock():
    ledger = Ledger()
    ledger.add("a", 5)
    ledger.reserve("a", 4)
    ledger.ship("a", 4)
    product = ledger.products["a"]
    assert (product.on_hand, product.reserved, product.available) == (1, 0, 1)


def test_ship_more_than_reserved_is_rejected():
    ledger = Ledger()
    ledger.add("a", 5)
    ledger.reserve("a", 1)
    with pytest.raises(ValueError):
        ledger.ship("a", 2)


def test_low_stock_threshold_is_inclusive():
    from inventory.report import low_stock

    ledger = Ledger()
    ledger.add("a", 2)
    ledger.add("b", 3)
    assert low_stock(ledger, 2) == ["a"]
    assert low_stock(ledger, 3) == ["a", "b"]
