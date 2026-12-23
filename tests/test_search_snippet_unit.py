"""Title / description measurement, and the tables and issues built on it."""

from __future__ import annotations

import pytest
from bs4 import BeautifulSoup

from silentfrog.audit_issues import issues_for_payload
from silentfrog.crawl_types import CrawlPayload
from silentfrog.heading_outline import skipped_level_rows
from silentfrog.meta_table import META_HEADERS, meta_row_statuses, shown_rows, with_expected_rows
from silentfrog.parsers_meta import _page_title, _title_audit
from silentfrog.serp_audit_view import serp_audit_rows
from silentfrog.serp_width import DESCRIPTION_SLOT, TITLE_SLOT, cut_to_slot, snippet_fit, snippet_width
from silentfrog.tabs import HreflangTab, SerpTab

_GOOD_TITLE = "Trail running shoes for beginners"
_LONG_TITLE = "WATERPROOF TRAIL RUNNING SHOES FOR MEN, WOMEN AND CHILDREN"


@pytest.mark.parametrize(
    ("text", "width"),
    [
        ("Sample Title", 111),
        ("Best running shoes for beginners in 2026 - Tested & Reviewed", 556),  # Arial.ttf at 20 px: 556
        ("iiiiiiiiii", 44),
        ("WWWWWWWWWW", 189),
        ("è", 11),  # as wide as "e"
        ("日本", 40),
        ("", 0),
    ],
)
def test_width_follows_the_letters_not_their_number(text: str, width: int) -> None:
    assert snippet_width(text, TITLE_SLOT) == width


def test_fit_and_cut() -> None:
    assert snippet_fit("  ", TITLE_SLOT) == "missing"
    assert snippet_fit("Home", TITLE_SLOT) == "short"
    assert snippet_fit(_GOOD_TITLE, TITLE_SLOT) == "ok"
    assert snippet_fit(_LONG_TITLE, TITLE_SLOT) == "long"
    assert cut_to_slot(_GOOD_TITLE, TITLE_SLOT) == _GOOD_TITLE
    shown = cut_to_slot("word " * 100, DESCRIPTION_SLOT)
    assert shown.endswith("word…") and snippet_width(shown, DESCRIPTION_SLOT) <= DESCRIPTION_SLOT.max_px


def test_audit_measures_the_whole_title_not_the_shortened_preview() -> None:
    title = "word " * 40
    soup = BeautifulSoup(f"<title>{title}</title>", "html.parser")
    audit = _title_audit(_page_title(soup), [])
    assert audit["char_len"] == str(len(title.strip()))
    assert audit["px_over"] == "Yes"


@pytest.mark.parametrize(
    ("title", "first_row"),
    [
        (_GOOD_TITLE, ("Title width", "good")),
        (_LONG_TITLE, ("Title width", "warn")),
        ("Home", ("Title width", "warn")),
        ("", ("Title", "bad")),
    ],
)
def test_audit_rows_say_what_is_wrong(title: str, first_row: tuple[str, str]) -> None:
    row = serp_audit_rows(_title_audit(title, []))[0]
    assert (row.label, row.status) == first_row


def test_audit_rows_are_empty_without_an_audit() -> None:
    assert serp_audit_rows({}) == []


def test_serp_preview_shows_markup_in_a_title_as_text(qtbot) -> None:
    tab = SerpTab()
    qtbot.addWidget(tab)
    tab.update({"title": "How to use <table> & <b>", "url": "https://a.test/?x='1'"}, {})
    assert "How to use <table> & <b>" in tab.preview.toPlainText()


def test_skipped_heading_levels_only_count_downwards() -> None:
    rows = [["h1", "A"], ["h3", "B"], ["h4", "C"], ["h2", "D"], ["h3", "E"]]
    assert skipped_level_rows(rows) == {1}


def test_meta_statuses() -> None:
    rows = with_expected_rows(
        [
            ["title", _GOOD_TITLE, "33"],
            ["description", "Too short", "9"],
            ["og:image", "https://a.test/1.png", "20"],
            ["og:image", "https://a.test/2.png", "20"],
            ["og:title", "One", "3"],
            ["og:title", "Two", "3"],
            ["robots", "noindex, follow", "15"],
        ]
    )
    statuses = dict(zip([(row[0], row[1]) for row in rows], meta_row_statuses(rows), strict=True))
    assert len(META_HEADERS) == 3
    assert statuses["title", _GOOD_TITLE].length == "good"
    assert statuses["description", "Too short"].length == "warn"
    assert statuses["og:image", "https://a.test/1.png"].name == ""  # a page may offer several images
    assert statuses["og:title", "One"].name == "bad"
    assert statuses["robots", "noindex, follow"].content == "bad"
    assert statuses["viewport", ""].content == "bad"
    assert statuses["charset", ""].content == ""  # the HTTP header may declare it


def test_a_page_without_title_and_description_says_so_in_the_meta_table() -> None:
    rows = with_expected_rows([["robots", "index", "5"]])
    shown = [(name, content) for name, content, _length in shown_rows(rows, meta_row_statuses(rows))]
    assert shown == [
        ("title", "Missing"),
        ("description", "Missing"),
        ("robots", "index"),
        ("viewport", "Missing"),
        ("charset", ""),
    ]


def _payload_with_meta(*meta: list[str]) -> CrawlPayload:
    lists = ("ai_crawl", "headers", "hreflang", "images", "keywords", "links")
    groups = ("canonical", "redirect", "robots", "schema", "serp", "serp_audit")
    raw = {**{key: [] for key in lists}, **{key: {} for key in groups}, "meta_robots": "", "meta": list(meta)}
    return CrawlPayload.from_raw(raw)


def test_a_page_without_a_viewport_is_reported() -> None:
    def reported(*meta: list[str]) -> bool:
        issues = issues_for_payload("https://a.test/", _payload_with_meta(*meta))
        return "meta.viewport_missing" in {issue.issue_id for issue in issues}

    assert reported(["title", _GOOD_TITLE, "33"])
    assert not reported(["viewport", "width=device-width", "18"])


def test_an_empty_table_explains_itself(qtbot) -> None:
    tab = HreflangTab()
    qtbot.addWidget(tab)
    tab.resize(500, 300)
    tab.update([])
    blank = tab.grab().toImage()
    tab.view.empty_text = ""
    assert blank != tab.grab().toImage()


@pytest.mark.parametrize(
    ("title", "description", "expected"),
    [
        (_GOOD_TITLE, "", set()),
        (_LONG_TITLE, "", {"meta.title_long"}),
        ("Home", "", {"meta.title_short"}),
        (_GOOD_TITLE, "word " * 60, {"meta.description_long"}),
        (_GOOD_TITLE, "A short one", set()),
    ],
)
def test_snippet_issues_are_informational(title: str, description: str, expected: set[str]) -> None:
    payload = _payload_with_meta(["title", title, "0"], ["description", description, "0"])
    found = {issue.issue_id: issue for issue in issues_for_payload("https://a.test/", payload)}
    snippet = {key for key in found if key.startswith("meta.") and not key.endswith("_missing")}
    assert snippet == expected
    assert all(found[key].severity.value == "info" for key in snippet)
