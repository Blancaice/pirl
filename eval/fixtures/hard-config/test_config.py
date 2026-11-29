import pytest

from config_lib.load import load


def test_file_overrides_defaults():
    config = load("settings.json")
    assert config == {"host": "file.local", "port": 8080, "debug": False}


def test_env_overrides_file_and_coerces_types():
    config = load("settings.json", {"APP_PORT": "9000", "APP_DEBUG": "true"})
    assert config == {"host": "file.local", "port": 9000, "debug": True}


def test_host_env_wins():
    config = load("settings.json", {"APP_HOST": "env.local"})
    assert config["host"] == "env.local"


def test_validation_collects_every_error():
    with pytest.raises(ValueError) as error:
        load(None, {"APP_HOST": "", "APP_PORT": "nope", "APP_DEBUG": "maybe"})
    message = str(error.value)
    assert "host is required" in message
    assert "port must be an int" in message
    assert "debug must be a bool" in message
