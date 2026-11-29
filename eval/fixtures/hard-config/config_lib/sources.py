"""Configuration sources."""

import json


def read_file(path: str) -> dict:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def read_env(env: dict) -> dict:
    result = {}
    if "APP_HOST" in env:
        result["host"] = env["APP_HOST"]
    if "APP_PORT" in env:
        result["port"] = env["APP_PORT"]
    if "APP_DEBUG" in env:
        result["debug"] = env["APP_DEBUG"]
    return result
