from slug import slugify


def test_words_are_joined_with_hyphens():
    assert slugify("Hello World") == "hello-world"


def test_punctuation_and_whitespace_are_collapsed():
    assert slugify("  Hello,   World!  ") == "hello-world"


def test_repeated_separators_collapse():
    assert slugify("a---b") == "a-b"


def test_leading_and_trailing_separators_are_removed():
    assert slugify("--Hi--") == "hi"


def test_empty_input():
    assert slugify("   ") == ""
