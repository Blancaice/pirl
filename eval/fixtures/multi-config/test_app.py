from app.main import endpoint


def test_defaults():
    assert endpoint({}) == "localhost:80"


def test_host_only():
    assert endpoint({"HOST": "example.com"}) == "example.com:80"


def test_invalid_port_falls_back():
    assert endpoint({"PORT": "not-a-number"}) == "localhost:80"


def test_full():
    assert endpoint({"HOST": "h", "PORT": "8080"}) == "h:8080"
