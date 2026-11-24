from users import display_name


def test_normal_name():
    assert display_name({"name": " ada lovelace "}) == "Ada Lovelace"


def test_missing_name():
    assert display_name({}) == "Anonymous"


def test_none_name():
    assert display_name({"name": None}) == "Anonymous"


def test_blank_name():
    assert display_name({"name": "   "}) == "Anonymous"
