"""Load and validate configuration."""

from .defaults import DEFAULTS
from .merge import merge
from .sources import read_env, read_file
from .validate import validate


def load(file_path: str | None = None, env: dict | None = None) -> dict:
    layers = [DEFAULTS]
    if file_path:
        layers.append(read_file(file_path))
    if env:
        layers.append(read_env(env))
    config = merge(*layers)
    errors = validate(config)
    if errors:
        raise ValueError("; ".join(errors))
    return config
