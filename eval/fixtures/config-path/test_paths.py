from pathlib import Path

from app.paths import data_dir


def test_data_dir_points_at_project_data():
    assert data_dir().resolve() == Path(__file__).resolve().parent / "data"


def test_data_file_is_readable():
    assert (data_dir() / "sample.txt").read_text(encoding="utf-8") == "ok\n"
