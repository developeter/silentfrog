"""Count and compare words in any script.

Chinese, Japanese, Thai and their neighbours write without spaces: splitting on
spaces would read a whole article as a few dozen words and call it thin.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

_HAN_AND_KANA = r"\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_SOUTHEAST_ASIAN = r"\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff"
# Characters an average word takes, vowel signs included.
_UNSPACED_SCRIPTS = ((re.compile(f"[{_HAN_AND_KANA}]"), 2), (re.compile(f"[{_SOUTHEAST_ASIAN}]"), 5))
_UNSPACED_RE = re.compile(f"[{_HAN_AND_KANA}{_SOUTHEAST_ASIAN}]")
_WORD_RE = re.compile(r"[^\W\d_]+(?:['\u2019-][^\W\d_]+)*")


def count_words(text: str) -> int:
    """Words a reader would count; numbers and loose symbols are not words."""
    unspaced = 0
    if not text.isascii():
        for characters, per_word in _UNSPACED_SCRIPTS:
            text, found = characters.subn(" ", text)
            unspaced += -(-found // per_word)
    return unspaced + sum(token.isalpha() or any(map(str.isalpha, token)) for token in text.split())


def _comparable_parts(text: str) -> Iterator[str]:
    for word in _WORD_RE.findall(text.casefold()):
        if len(word) > 2 and _UNSPACED_RE.search(word):
            yield from (word[index : index + 2] for index in range(len(word) - 1))
        else:
            yield word


def wording_overlap(left: str, right: str) -> float:
    """Share of the shorter text's words that the other text also uses (0 to 1)."""
    left_parts, right_parts = set(_comparable_parts(left)), set(_comparable_parts(right))
    smallest = min(len(left_parts), len(right_parts))
    return len(left_parts & right_parts) / smallest if smallest else 0.0


__all__ = ["count_words", "wording_overlap"]
