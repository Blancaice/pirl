from config_app import read_settings


def test_reads_server_section():
    assert read_settings("settings.ini") == {"host": "localhost", "port": 8080}
