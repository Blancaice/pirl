"""INI settings reader."""

import configparser


def read_settings(path):
    parser = configparser.ConfigParser()
    parser.read(path)
    return {
        "host": parser["service"]["host"],
        "port": int(parser["service"]["port"]),
    }
