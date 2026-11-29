from textpipe.ngrams import bigrams
from textpipe.normalize import normalize
from textpipe.pipeline import pipeline
from textpipe.tokens import remove_stopwords, tokenize


def test_normalize_collapses_and_strips():
    assert normalize("  Hello,   World!  ") == "hello world"


def test_tokenize_splits_punctuation():
    assert tokenize("Hello, world!") == ["hello", "world"]


def test_bigrams_are_in_order():
    assert bigrams(["a", "b", "c"]) == [("a", "b"), ("b", "c")]


def test_stopwords_are_dropped():
    assert remove_stopwords(["the", "cat", "and", "a", "dog"]) == ["cat", "and", "dog"]


def test_pipeline_returns_bigrams_of_content_words():
    assert pipeline("The quick, brown fox and a dog", 2) == [
        ("quick", "brown"),
        ("brown", "fox"),
        ("fox", "and"),
        ("and", "dog"),
    ]


def test_pipeline_tokens_mode():
    assert pipeline("The cat", 1) == ["cat"]
