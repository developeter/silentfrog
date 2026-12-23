"""Markup found on real sites that used to produce false findings."""

from __future__ import annotations

import pytest
from bs4 import BeautifulSoup

from silentfrog.audit_issues import _image_issues
from silentfrog.eeat_signals import extract_eeat_signals
from silentfrog.image_diagnostics import DIAGNOSTIC_COL, MISSING_ALT_NOTE, normalize_image_rows
from silentfrog.parsers_meta import (
    _check_canonical,
    _extract_hreflang,
    _extract_images,
    _extract_links,
    _srcset_entries,
)
from silentfrog.structure_signals import extract_structure_signals

_PAGE = "https://example.com/it/pagina"


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


@pytest.mark.asyncio
async def test_relative_addresses_follow_the_base_tag() -> None:
    soup = _soup(
        '<head><base href="/shop/"><link rel="canonical" href="item">'
        '<link rel="alternate" hreflang="en" href="en/item"></head><a href="cart">Cart</a><img src="a.png" alt="">'
    )
    canonical, is_self, _multiple, _status = await _check_canonical(_PAGE, soup, probe=False)
    hreflang = await _extract_hreflang(_PAGE, soup, probe=False)

    assert (canonical, is_self) == ("https://example.com/shop/item", False)
    assert hreflang[0][1] == "https://example.com/shop/en/item"
    assert _extract_links(_PAGE, soup)[0][0] == "https://example.com/shop/cart"
    assert _extract_images(_PAGE, soup)[0][0] == "https://example.com/shop/a.png"


def test_link_rows_describe_what_a_browser_would_open() -> None:
    soup = _soup(
        '<a href="  /spaced  ">s</a><a href="mailto:a@b.it">m</a><a href="tel:+39">t</a>'
        '<a href="/img" rel="NoFollow"><img src="x.png" alt="Blue shoes"></a><a href="http://[broken">b</a>'
    )
    rows = _extract_links(_PAGE, soup)

    assert [(row[0], row[1], row[2], row[3]) for row in rows] == [
        ("https://example.com/spaced", "s", "Internal", "follow"),
        ("mailto:a@b.it", "m", "Other", "follow"),
        ("tel:+39", "t", "Other", "follow"),
        ("https://example.com/img", "Blue shoes", "Internal", "nofollow"),
    ]


def test_malformed_links_do_not_abort_the_page_signals() -> None:
    soup = _soup('<a href="http://[broken">b</a><a href="https://www.example.com/a">a</a><a href="tel:1">t</a>')

    signals = extract_structure_signals(soup, _PAGE)

    assert (signals.internal_link_count, signals.total_link_count) == (1, 1)
    assert extract_eeat_signals(soup, [], _PAGE).external_citations == ()


def test_lazy_images_report_the_real_file_not_the_placeholder() -> None:
    soup = _soup(
        '<img src="data:image/gif;base64,R0lGOD==" data-src="/real.jpg" alt="x">'
        '<img src="data:image/gif;base64,R0lGOD==" alt="inline only">'
        '<img src="https://cdn.example.com/w_400,h_300/a.jpg" alt="x">'
    )
    assert [row[0] for row in _extract_images(_PAGE, soup)] == [
        "https://example.com/real.jpg",
        "https://cdn.example.com/w_400,h_300/a.jpg",
    ]


@pytest.mark.parametrize(
    ("srcset", "entries"),
    [
        ("a.png 1x, b.png 2x", [("a.png", "1x"), ("b.png", "2x")]),
        ("a.png, b.png 2x", [("a.png", ""), ("b.png", "2x")]),
        ("/w_1,h_2/a.png 100w,\n /w_3,h_4/a.png 200w", [("/w_1,h_2/a.png", "100w"), ("/w_3,h_4/a.png", "200w")]),
        ("data:image/gif;base64,AA== 1x", [("data:image/gif;base64,AA==", "1x")]),
        ("", []),
        (" , ", []),
    ],
)
def test_srcset_commas_inside_a_url_do_not_split_it(srcset: str, entries: list[tuple[str, str]]) -> None:
    assert _srcset_entries(srcset) == entries


def test_only_a_missing_alt_attribute_is_reported_not_a_decorative_one() -> None:
    size = 'width="10" height="10"'
    rows = normalize_image_rows(
        _extract_images(_PAGE, _soup(f'<img src="/a.webp" {size}><img src="/b.webp" alt="" {size}>'))
    )

    assert [row[DIAGNOSTIC_COL] for row in rows] == [MISSING_ALT_NOTE, "OK"]
    assert normalize_image_rows(rows) == rows
    assert [(issue.issue_id, issue.severity.value) for issue in _image_issues(_PAGE, rows)] == [
        ("images.missing_alt", "warning")
    ]


def test_image_findings_are_separated_by_what_needs_fixing() -> None:
    row = ["https://example.com/a.jpg", *[""] * 14]
    broken_and_heavy = [*row, "Image does not load (HTTP 404); Consider WebP or AVIF"]
    issues = {issue.issue_id: issue for issue in _image_issues(_PAGE, [broken_and_heavy, broken_and_heavy])}

    assert set(issues) == {"images.broken", "images.diagnostic"}
    assert issues["images.diagnostic"].severity.value == "info"
    assert [item.value for item in issues["images.broken"].evidence] == [
        "https://example.com/a.jpg (Image does not load (HTTP 404))"
    ]


def test_density_candidates_do_not_need_a_sizes_attribute() -> None:
    html = '<img src="/a.webp" srcset="/a.webp 1x, /b.webp 2x" alt="x" width="10" height="10">'
    assert normalize_image_rows(_extract_images(_PAGE, _soup(html)))[0][DIAGNOSTIC_COL] == "OK"
