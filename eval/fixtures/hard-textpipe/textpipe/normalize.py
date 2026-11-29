"""Normalisation rules."""

import re
import string

_TABLE = str.maketrans(string.punctuation, " " * len(string.punctuation))


def normalize(text: str) -> str:
    lowered = text.lower()
    translated = lowered.translate(_TABLE)
    return re.sub(r"\s+", " ", translated)
