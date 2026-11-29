"""Pipeline assembly."""

from .ngrams import bigrams
from .tokens import remove_stopwords, tokenize


def pipeline(text: str, n: int = 2):
    tokens = tokenize(text)
    tokens = remove_stopwords(tokens)
    if n == 2:
        return bigrams(tokens)
    return tokens
