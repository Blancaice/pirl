from table import to_csv


def test_basic():
    assert to_csv([{"a": 1, "b": 2}, {"a": 3, "b": 4}]) == "a,b\n1,2\n3,4\n"


def test_quotes_values_with_commas():
    assert to_csv([{"a": "x,y"}]) == 'a\n"x,y"\n'


def test_empty():
    assert to_csv([]) == ""
