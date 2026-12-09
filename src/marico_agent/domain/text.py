"""Script-agnostic normalisation of spoken text (English, romanised Hindi and Devanagari).

`re`'s `\\w` does not cover Devanagari vowel signs (matras, which are combining marks), so
`re.sub(r"[^\\w\\s]", " ", "थोड़ा")` gives "थ ड", and `\\b` never fires inside a Devanagari
word. Here punctuation and symbols are removed by Unicode category instead, and matching is
done on whole space-separated tokens, which works the same for every script.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def normalise_speech(text: str, *, keep_decimal_point: bool = False) -> str:
    """NFC, case-folded, single-spaced text without punctuation or symbols.

    * Devanagari digits become ASCII digits ("१५" -> "15").
    * Nukta forms compare equal: NFC decomposes "ज़" (U+095B) to "ज" + "़" either way.
    * Zero-width joiners and other format characters are dropped.
    * With `keep_decimal_point`, a "." between two digits survives ("1.5 litre").
    """
    text = unicodedata.normalize("NFC", text).casefold().translate(_DEVANAGARI_DIGITS)
    out: list[str] = []
    last = len(text) - 1
    for i, ch in enumerate(text):
        category = unicodedata.category(ch)
        if category == "Cf":
            continue
        if category[0] in "PSZC":
            is_decimal = (
                keep_decimal_point
                and ch == "."
                and 0 < i < last
                and text[i - 1].isdigit()
                and text[i + 1].isdigit()
            )
            out.append(ch if is_decimal else " ")
        else:
            out.append(ch)
    return " ".join("".join(out).split())


def phrase_set(phrases: Iterable[str]) -> frozenset[str]:
    """Normalise a word list once, so it matches normalised input in any Unicode form."""
    return frozenset(filter(None, (normalise_speech(p) for p in phrases)))


def contains_phrase(norm: str, phrase: str) -> bool:
    """Whole-token containment; both arguments must already be normalised."""
    return bool(phrase) and f" {phrase} " in f" {norm} "


def find_phrases(norm: str, phrases: Iterable[str]) -> list[str]:
    """The phrases present in `norm` as whole tokens, sorted for stable error details."""
    return sorted(p for p in phrases if contains_phrase(norm, p))
