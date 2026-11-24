from ranking import rank


def test_highest_score_first():
    players = [{"name": "b", "score": 1}, {"name": "a", "score": 2}]
    assert [p["name"] for p in rank(players)] == ["a", "b"]


def test_ties_break_by_name():
    players = [{"name": "zoe", "score": 5}, {"name": "amy", "score": 5}]
    assert [p["name"] for p in rank(players)] == ["amy", "zoe"]


def test_does_not_mutate_input():
    players = [{"name": "b", "score": 1}, {"name": "a", "score": 2}]
    rank(players)
    assert players[0]["name"] == "b"
