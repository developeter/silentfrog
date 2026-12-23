"""Findings that real, healthy pages used to trigger."""

from __future__ import annotations

import pytest
from bs4 import BeautifulSoup

from silentfrog.ai_visibility import (
    _build_access_checks,
    _build_answerability_checks,
    _build_entity_checks,
    _build_topic_clarity_checks,
)
from silentfrog.audit_issues import _link_issues
from silentfrog.content_quality import detect_text_glitches, extract_content_quality
from silentfrog.crawl_types import ContentQuality, SocialPayload, StructuredDataPayload
from silentfrog.eeat_signals import EeatPayload, build_eeat_checks, extract_eeat_signals
from silentfrog.issue_model import IssueSeverity
from silentfrog.link_status import is_broken_link_status, link_status_note
from silentfrog.perf_metrics import _build_performance_issues

_PAGE = "https://example.com/page"
_FILLER = "Our workshop builds oak tables by hand and ships every one of them within two weeks of the order date."


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def _glitches(markup: str) -> dict:
    quality = extract_content_quality(_soup(f"<body><p>{_FILLER} {_FILLER}</p><p>{markup}</p></body>"))
    return quality["text_glitches"]


@pytest.mark.parametrize(
    "markup",
    [
        "Read the <a href='/a'>guide</a>, then the <b>manual</b>.",
        "It is a win, win for everyone.",
        "Runs on .NET and scales by .5 at most :)",
        "First line<br>then another",
    ],
)
def test_ordinary_copy_has_no_text_glitches(markup: str) -> None:
    assert _glitches(markup)["samples"] == []


def test_real_text_glitches_are_still_found() -> None:
    found = _glitches("It is <b>the</b> the best table , really.")
    assert (found["duplicate_words"], found["space_before_punct"]) == (1, 1)
    assert detect_text_glitches([_FILLER, _FILLER, "A stray mark at the end ."])["space_before_punct"] == 1


@pytest.mark.parametrize("status", ["401", "403", "429", "999"])
def test_a_link_that_turns_crawlers_away_is_not_broken(status: str) -> None:
    link = ["https://shop.example.org/", "Shop", "External", "-", status, link_status_note(int(status)), "", "", ""]
    issues = {issue.issue_id: issue for issue in _link_issues(_PAGE, [link])}
    assert "links.bad_status" not in issues
    assert issues["links.unverified"].severity == IssueSeverity.INFO
    assert link_status_note(int(status)) == "Refused automated check"


def test_missing_pages_and_failed_requests_are_still_broken_links() -> None:
    assert [is_broken_link_status(status) for status in ("404", "410", "500", "0", "200", "301", "503", "")] == [
        True,
        True,
        True,
        True,
        False,
        False,
        False,
        False,
    ]


def _performance_issues(count: int, hosts: int, size: int = 0) -> dict[str, dict[str, str]]:
    empty = {"count": 0, "bytes": 0}
    issues = _build_performance_issues(
        {key: dict(empty) for key in ("css", "js", "img", "font", "other")},
        {"blocking": {"count": 2, "bytes": size}, "async": dict(empty)},
        {
            "transfer_size": 0,
            "total_page_bytes": size,
            "request_count": count,
            "third_party_bytes": size,
            "third_party_count": 90,
            "third_party_site_count": hosts,
        },
        [{"host": "cdn.example.net", "bytes": size}],
    )
    return {issue["key"]: issue for issue in issues}


def test_resource_counts_alone_are_never_critical() -> None:
    assert {key: issue["severity"] for key, issue in _performance_issues(80, 6).items()} == {
        "blocking_js": "warning",
        "request_count": "info",
        "third_party_weight": "info",
    }
    assert {key: issue["severity"] for key, issue in _performance_issues(300, 90).items()} == {
        "blocking_js": "warning",
        "request_count": "warning",
        "third_party_weight": "warning",
    }


def test_unmeasured_sizes_are_not_reported_as_zero_bytes() -> None:
    issues = _performance_issues(30, 6)
    assert issues["blocking_js"]["evidence"] == "2 blocking script(s)."
    assert (
        issues["third_party_weight"]["evidence"]
        == "90 third-party resource(s) from 6 domain(s). Hosts include: cdn.example.net."
    )
    measured = _performance_issues(30, 6, size=300_000)
    assert "KB" in measured["blocking_js"]["evidence"]
    assert "Heaviest hosts: cdn.example.net (" in measured["third_party_weight"]["evidence"]


def _eeat_statuses(html: str, schema: dict | None = None) -> dict[str, str]:
    payload = extract_eeat_signals(_soup(html), schema or {}, _PAGE)
    return {check.key: check.status for check in build_eeat_checks(EeatPayload.from_raw(payload.to_dict()))}


_ARTICLE_ONLY = ("eeat_author_byline", "eeat_publish_date", "eeat_update_freshness", "eeat_author_bio")


def test_author_and_dates_are_only_expected_on_articles() -> None:
    shop = _eeat_statuses("<body><h1>Oak tables</h1><footer><address>Via Roma 1, Torino</address></footer></body>")
    assert {shop[key] for key in _ARTICLE_ONLY} == {"info"}
    by_open_graph = _eeat_statuses('<head><meta property="og:type" content="article"></head>')
    assert {by_open_graph[key] for key in _ARTICLE_ONLY} == {"info"}  # common CMS plugins set it everywhere
    by_schema = _eeat_statuses("<body></body>", {"blocks": [{"@type": ["BlogPosting"]}]})
    assert {by_schema[key] for key in _ARTICLE_ONLY} == {"warning"}


def test_page_updated_today_is_fresh_after_a_reload() -> None:
    stored = EeatPayload(update_date="2026-12-23", days_since_update=0).to_dict()
    assert EeatPayload.from_raw(stored).days_since_update == 0


def test_social_filter_matches_domains_not_substrings() -> None:
    html = '<a href="https://www.netflix.com/a">n</a><a href="https://x.com/b">x</a><a href="https://m.facebook.com/c">f</a>'
    assert extract_eeat_signals(_soup(html), {}, _PAGE).external_citations == ("https://www.netflix.com/a",)


@pytest.mark.parametrize(
    "html",
    [
        "<nav><p>Menu</p><p>Shop</p><p>Help</p></nav><main><p>{text}</p></main>",
        "<p>By Ann Roe</p><p>2 January 2026</p><p>{text}</p>",
    ],
)
def test_the_intro_may_follow_a_menu_or_a_byline(html: str) -> None:
    quality = extract_content_quality(_soup(html.format(text=_FILLER)))
    assert quality["intro_paragraph"] == "Present"


def _access_status(**verdicts: str) -> tuple[str, str]:
    rows = [[name, name.lower(), "-", "-", "-", verdict, "-"] for name, verdict in verdicts.items()]
    check = _build_access_checks(rows)[0]
    return check.status, check.details


def test_blocking_training_crawlers_is_a_choice_not_a_defect() -> None:
    status, details = _access_status(GPTBot="Blocked", CCBot="Blocked", PerplexityBot="Allowed")
    assert status == "info"
    assert "Blocked, training only: GPTBot, CCBot;" in details
    assert _access_status(GPTBot="Blocked", PerplexityBot="Blocked")[0] == "critical"
    assert _access_status(GPTBot="Blocked", Googlebot="Limited")[0] == "warning"


def test_a_slogan_as_h1_is_only_worth_a_look() -> None:
    quality = ContentQuality.from_raw({"title_present": True, "h1_count": 1, "title_h1_alignment": "Different"})
    checks = _build_topic_clarity_checks(quality, "Welcome to GOV.UK", "The best place to find government services")
    assert {check.key: check.status for check in checks}["topic_alignment"] == "info"


def test_a_missing_h1_is_a_warning_and_not_a_naming_problem() -> None:
    quality = ContentQuality.from_raw({"title_present": True, "h1_count": 0, "heading_structure": "Missing H1"})
    checks = (
        *_build_answerability_checks(quality),
        *_build_topic_clarity_checks(quality, "Oak tables", ""),
        *_build_entity_checks("Oak tables", "", StructuredDataPayload.empty(), SocialPayload.from_raw({})),
    )
    statuses = {check.key: check.status for check in checks}
    assert statuses["topic_alignment"] == statuses["answer_chunking"] == "warning"
    assert statuses["entity_naming"] == "good"


def test_several_h1_headings_are_not_a_structure_problem() -> None:
    quality = ContentQuality.from_raw(
        {
            "title_present": True,
            "h1_count": 3,
            "title_h1_alignment": "Aligned",
            "heading_structure": "Multiple H1s",
            "substantial_paragraph_count": 4,
        }
    )
    statuses = {
        check.key: check.status
        for check in (*_build_answerability_checks(quality), *_build_topic_clarity_checks(quality, "Oak", "Oak"))
    }
    assert (statuses["answer_chunking"], statuses["topic_alignment"]) == ("good", "good")
