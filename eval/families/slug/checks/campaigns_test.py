from campaign_slug import campaign_slug


def test_join():
    assert campaign_slug(["Spring", "Sale 2024"]) == "spring-sale-2024"


def test_non_ascii():
    assert campaign_slug(["Café"]) == "caf"


def test_empty_parts_are_dropped():
    assert campaign_slug(["!!", ""]) == ""
    assert campaign_slug(["a", "!!", "b"]) == "a-b"


def test_empty_list():
    assert campaign_slug([]) == ""
