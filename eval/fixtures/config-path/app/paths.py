"""Project data locations."""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def data_dir() -> Path:
    return BASE_DIR / "data"
