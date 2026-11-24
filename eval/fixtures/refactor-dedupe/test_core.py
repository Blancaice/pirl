from core import normalize_name, normalize_tag


def test_name():
    assert normalize_name("  Hello World  ") == "hello-world"


def test_tag():
    assert normalize_tag("  Hello World  ") == "hello-world"
