from title_slug import title_slug


def test_basic():
    assert title_slug("One Two") == "one-two"


def test_underscore():
    assert title_slug("A_B") == "a-b"


def test_padding():
    assert title_slug("  Trim  ") == "trim"


def test_punctuation_and_empty_result():
    assert title_slug("One---Two!") == "one-two"
    assert title_slug("___") == ""
