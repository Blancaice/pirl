import inspect

import core


def test_shared_helper_exists_and_is_used():
    assert hasattr(core, "_normalize")
    for function in (core.normalize_name, core.normalize_tag):
        assert "_normalize(" in inspect.getsource(function), function.__name__


def test_duplication_is_gone():
    source = inspect.getsource(core)
    assert source.count("value.strip().lower().replace") == 1
