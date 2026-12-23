"""Reading of a page's heading rows (``[["h1", "Text"], ...]`` in document order)."""

from __future__ import annotations

from collections.abc import Sequence

from bs4.element import Tag

from .crawler_utils import _attr

HEADING_TAGS = ("h1", "h2", "h3", "h4", "h5", "h6")


def heading_text(heading: Tag) -> str:
    """Visible text, or the alt text when the heading is only an image (a logo),
    which is what search engines and screen readers read."""
    text = " ".join(heading.stripped_strings)
    alts = (_attr(image, "alt").strip() for image in heading.find_all("img"))
    return text or " ".join(alt for alt in alts if alt)


def _level(row: Sequence[object]) -> int:
    tag = str(row[0]).strip().lower() if row else ""
    return HEADING_TAGS.index(tag) + 1 if tag in HEADING_TAGS else 0


def skipped_level_rows(rows: Sequence[Sequence[object]]) -> frozenset[int]:
    """Rows that go more than one level deeper than the heading before them
    (h2 -> h4). Going back up by any number of levels just closes sections."""
    skipped: set[int] = set()
    previous = 0
    for index, row in enumerate(rows):
        level = _level(row)
        if not level:
            continue
        if previous and level > previous + 1:
            skipped.add(index)
        previous = level
    return frozenset(skipped)


__all__ = ["HEADING_TAGS", "heading_text", "skipped_level_rows"]
