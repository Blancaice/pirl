import inspect

import shop.receipt
from shop.api import price_tag
from shop.formatting import format_price
from shop.receipt import total_line


def test_format_price():
    assert format_price(1999) == "$19.99"


def test_api_uses_shared_formatter():
    assert price_tag(500) == "$5.00"


def test_receipt_uses_shared_formatter():
    assert total_line(1234) == "Total: $12.34"


def test_receipt_has_no_duplicate_formatting():
    source = inspect.getsource(shop.receipt)
    assert "format_price(" in source
    assert 'f"${' not in source


def test_legacy_label_still_works():
    from shop.legacy import label

    assert label("Tea", 250) == "Tea: $2.50"
