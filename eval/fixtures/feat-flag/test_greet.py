from greet import main


def test_default():
    assert main([]) == "hello world"


def test_name():
    assert main(["--name", "ada"]) == "hello ada"


def test_upper_flag():
    assert main(["--name", "ada", "--upper"]) == "HELLO ADA"


def test_upper_default():
    assert main(["--upper"]) == "HELLO WORLD"
