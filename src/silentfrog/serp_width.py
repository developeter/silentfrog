"""How much of a title or description fits in a desktop search result.

Results are cut by rendered width, not by character count: "Illinois" takes
half the room of "WAREHOUSE". Widths use the Arial advance table (thousandths
of the font size), the font Google falls back to on every desktop system, so
the measure needs no font files and is the same on every machine.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Literal

SnippetFit = Literal["missing", "short", "ok", "long"]

ELLIPSIS = "…"

_WIDTH_GROUPS = {
    191: "'",
    222: "ijl",
    260: "|",
    278: " !,./:;I[\\]ft",
    333: "()-`r",
    334: "{}",
    355: '"',
    389: "*",
    469: "^",
    500: "Jckvsxyz",
    556: "#$0123456789?L_abdeghnopqu",
    584: "+<=>~",
    611: "FTZ",
    667: "&ABEKPSVXY",
    722: "CDHNRUw",
    778: "GOQ",
    833: "Mm",
    889: "%",
    944: "W",
    1000: "—…",
    1015: "@",
}
_WIDTHS = {char: width for width, chars in _WIDTH_GROUPS.items() for char in chars}
_DEFAULT_WIDTH = 556
_FULL_WIDTH = 1000


@dataclass(frozen=True)
class SnippetSlot:
    """One line of a search result: its font size and the width worth filling."""

    font_px: int
    min_px: int
    max_px: int


TITLE_SLOT = SnippetSlot(font_px=20, min_px=200, max_px=561)
DESCRIPTION_SLOT = SnippetSlot(font_px=14, min_px=400, max_px=920)


def _char_width(char: str) -> int:
    if unicodedata.combining(char):
        return 0
    if unicodedata.east_asian_width(char) in {"W", "F"}:
        return _FULL_WIDTH
    return _WIDTHS.get(char, _DEFAULT_WIDTH)


def snippet_width(text: str, slot: SnippetSlot) -> int:
    """Rendered width of ``text`` in pixels. Accented letters are as wide as
    their base letter, so the text is decomposed first."""
    units = sum(_char_width(char) for char in unicodedata.normalize("NFD", text))
    return round(units * slot.font_px / 1000)


def snippet_fit(text: str, slot: SnippetSlot) -> SnippetFit:
    if not text.strip():
        return "missing"
    width = snippet_width(text, slot)
    if width < slot.min_px:
        return "short"
    return "long" if width > slot.max_px else "ok"


def cut_to_slot(text: str, slot: SnippetSlot) -> str:
    """``text`` as a search result shows it: whole, or cut with an ellipsis."""
    if snippet_width(text, slot) <= slot.max_px:
        return text
    end = min(len(text), slot.max_px)  # no letter is narrower than a pixel
    while end and snippet_width(text[:end] + ELLIPSIS, slot) > slot.max_px:
        end -= 1
    whole_words = text[:end].rpartition(" ")[0]
    return (whole_words or text[:end]).rstrip() + ELLIPSIS


__all__ = [
    "DESCRIPTION_SLOT",
    "ELLIPSIS",
    "TITLE_SLOT",
    "SnippetFit",
    "SnippetSlot",
    "cut_to_slot",
    "snippet_fit",
    "snippet_width",
]
