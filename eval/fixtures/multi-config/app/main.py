"""Application entrypoint helpers."""

from app.config import load_config


def endpoint(raw):
    config = load_config(raw)
    return f"{config['host']}:{int(config['port'])}"
