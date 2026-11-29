from url_slug import url_slug


def test_basic():
    assert url_slug("Hello World") == "hello-world"


def test_punctuation_and_padding():
    assert url_slug("  Hello,  World! ") == "hello-world"


def test_repeats_and_strip():
    assert url_slug("--A---B--") == "a-b"


def test_mixed_separators_and_empty_result():
    assert url_slug("A__B / C") == "a-b-c"
    assert url_slug("---") == ""


def test_empty():
    assert url_slug("!!!") == ""
