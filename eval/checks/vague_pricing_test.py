from pricing.quote import quote


def test_tier_boundary_is_inclusive():
    assert quote(["20.00"], 0)["discount"] == 100


def test_below_tier_has_no_discount():
    assert quote(["19.99"], 0)["discount"] == 0


def test_discount_rounds_half_up():
    assert quote(["20.50"], 0)["discount"] == 103


def test_tax_uses_discounted_subtotal():
    result = quote(["10.00", "10.00"], 7.5)
    assert result["subtotal"] == 2000
    assert result["discount"] == 100
    assert result["tax"] == 143
    assert result["total"] == 2043


def test_tax_rounds_half_up():
    result = quote(["13.33"], 7.5)
    assert result["tax"] == 100
    assert result["total"] == 1433


def test_top_tier():
    result = quote(["100.00"], 0)
    assert result["discount"] == 2000
    assert result["total"] == 8000
