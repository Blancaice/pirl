"""N-grams."""


def bigrams(tokens):
    return list(zip(tokens[1:], tokens[:-1]))
