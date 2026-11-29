from path_slug import path_slug


def test_segments():
    assert path_slug("Docs/Getting Started/") == "docs/getting-started"


def test_empty_segments_are_dropped():
    assert path_slug("A__B//C") == "a-b/c"


def test_only_separators_is_empty():
    assert path_slug("/") == ""
    assert path_slug("///a///") == "a"


def test_non_ascii_segment():
    assert path_slug("Café/Menu") == "caf/menu"
