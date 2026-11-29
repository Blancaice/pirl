from tag_slug import tag_slug


def test_words():
    assert tag_slug("Hello World") == "hello-world"


def test_non_ascii_is_a_separator():
    assert tag_slug("Résumé") == "r-sum"


def test_underscores_are_separators():
    assert tag_slug("a__b") == "a-b"


def test_punctuation_only_is_empty():
    assert tag_slug("!!!") == ""


def test_padding():
    assert tag_slug("  Trim Me  ") == "trim-me"
