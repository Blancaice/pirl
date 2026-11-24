from dataclasses import is_dataclass

from point import Point, distance, make_point


def test_point_is_a_dataclass():
    point = make_point(1, 2)
    assert is_dataclass(point)
    assert (point.x, point.y) == (1, 2)


def test_distance():
    assert distance(Point(0, 0), Point(3, 4)) == 5.0


def test_make_point_returns_point():
    assert make_point(2, 3) == Point(2, 3)
