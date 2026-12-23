"""Meta tag table (name, content, length) and what each cell says about the page.

Qt-free so the Meta tab and the Excel sheet cannot disagree on a colour.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from .serp_width import DESCRIPTION_SLOT, TITLE_SLOT, snippet_fit

CellStatus = Literal["good", "warn", "bad", ""]

META_HEADERS = ["Name/Property", "Content", "Length"]
# Listed even when absent, so their absence is visible.
_EXPECTED_FIRST = ("title", "description")
_EXPECTED_LAST = ("viewport", "charset")
MISSING_TEXT = "Missing"
# Tags read once by browsers and crawlers; others (og:image, article:tag) may repeat.
_SINGLE_USE_NAMES = frozenset(
    {"title", "description", "viewport", "charset", "og:title", "og:description", "og:url", "twitter:card"}
)
_SNIPPET_SLOTS = {"title": TITLE_SLOT, "description": DESCRIPTION_SLOT}
_FIT_STATUS: dict[str, CellStatus] = {"missing": "bad", "short": "warn", "long": "warn", "ok": "good"}


@dataclass(frozen=True)
class MetaRowStatus:
    name: CellStatus = ""
    content: CellStatus = ""
    length: CellStatus = ""


def _name(row: Sequence[str]) -> str:
    return str(row[0] or "").strip().lower()


def _robots_status(content: str) -> CellStatus:
    directives = {part.strip().lower() for part in content.split(",")}
    if directives & {"noindex", "none"}:
        return "bad"
    return "warn" if "nofollow" in directives else "good"


def _row_status(name: str, content: str, repeated: bool) -> MetaRowStatus:
    if not content.strip():
        # The charset may come from the HTTP header instead of a tag.
        return MetaRowStatus(name="bad" if repeated else "", content="" if name == "charset" else "bad")
    if repeated:
        return MetaRowStatus(name="bad")
    if name in _SNIPPET_SLOTS:
        return MetaRowStatus(length=_FIT_STATUS[snippet_fit(content, _SNIPPET_SLOTS[name])])
    if name == "robots":
        return MetaRowStatus(content=_robots_status(content))
    return MetaRowStatus(name="good" if name in _EXPECTED_LAST else "")


def with_expected_rows(rows: Sequence[Sequence[str]]) -> list[list[str]]:
    names = {_name(row) for row in rows}
    absent = {name: [name, "", "0"] for name in (*_EXPECTED_FIRST, *_EXPECTED_LAST) if name not in names}
    return [
        *(absent[name] for name in _EXPECTED_FIRST if name in absent),
        *(list(row) for row in rows),
        *(absent[name] for name in _EXPECTED_LAST if name in absent),
    ]


def shown_rows(rows: Sequence[Sequence[str]], statuses: Sequence[MetaRowStatus]) -> list[list[str]]:
    """Cell texts; a required tag with nothing in it says so instead of staying blank."""
    return [
        [row[0], MISSING_TEXT, *row[2:]] if status.content == "bad" and not str(row[1]).strip() else list(row)
        for row, status in zip(rows, statuses, strict=True)
    ]


def meta_row_statuses(rows: Sequence[Sequence[str]]) -> list[MetaRowStatus]:
    counts = Counter(_name(row) for row in rows)
    return [
        _row_status(name, str(row[1]) if len(row) > 1 else "", counts[name] > 1 and name in _SINGLE_USE_NAMES)
        for row, name in ((row, _name(row)) for row in rows)
    ]


__all__ = ["META_HEADERS", "MetaRowStatus", "meta_row_statuses", "shown_rows", "with_expected_rows"]
