"""Tokenisation and stop words."""

from .normalize import normalize

STOPWORDS = {"the", "a", "an"}


def tokenize(text: str):
    return normalize(text).split()


def remove_stopwords(tokens):
    return [token for token in tokens if token in STOPWORDS]
