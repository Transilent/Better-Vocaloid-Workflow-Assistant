"""Shared lightweight lyric text normalization (no acoustic dependencies)."""

import re
import unicodedata

_ENGLISH_JOINERS = str.maketrans("‘’‐‑", "''--")
_ENGLISH_WORD = re.compile(r"[A-Za-z]+(?:['-][A-Za-z]+)*")


def normalize_english_punctuation(text):
    return unicodedata.normalize("NFKC", str(text or "")).translate(_ENGLISH_JOINERS)


def english_words(text):
    """Split using the same English word rules for ASR, reference and TiFA."""
    return _ENGLISH_WORD.findall(normalize_english_punctuation(text))
