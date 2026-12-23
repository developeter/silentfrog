from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from silentfrog.audit_issues import (  # type: ignore[reportMissingImports]
    AuditIssue,
    IssueCategory,
    IssueEvidence,
    IssueSeverity,
    _without_restatements,
    dedupe_issues,
    issues_for_payload,
    issues_for_site_report,
    severity_color_role,
    severity_rank,
)
from silentfrog.crawl_run_repository import CrawlRunRef  # type: ignore[reportMissingImports]
from silentfrog.crawl_store import CrawlStore, StoredAudit  # type: ignore[reportMissingImports]
from silentfrog.crawl_types import CrawlPayload  # type: ignore[reportMissingImports]
from silentfrog.image_diagnostics import normalize_image_row  # type: ignore[reportMissingImports]
from silentfrog.site_crawl_types import SiteCrawlReport, SiteCrawlResult  # type: ignore[reportMissingImports]


def _payload(url: str = "https://example.com/page") -> CrawlPayload:
    return CrawlPayload.from_raw(
        {
            "meta": [["title", "", "0"], ["description", "", "0"]],
            "headers": [],
            "images": [
                normalize_image_row(
                    [
                        "https://example.com/hero.jpg",
                        "Hero",
                        "",
                        "image/jpeg",
                        "",
                        "",
                        "",
                        "",
                        "Lazy",
                        "High",
                    ]
                )
            ],
            "links": [
                [
                    "https://example.com/missing",
                    "Missing",
                    "Internal",
                    "follow",
                    "404",
                    "Client error",
                    "Body",
                    "",
                    "com",
                ]
            ],
            "schema": {
                "summary": {"total": 1, "by_type": {"Product": 1}, "errors": ["missing offers"]},
                "blocks": [],
                "issues": [],
                "eligibility": [
                    {
                        "type": "Product",
                        "detected": True,
                        "count": 1,
                        "eligibility": "Incomplete",
                        "missing_fields": ["offers"],
                        "warnings": ["missing price"],
                    }
                ],
            },
            "canonical": {
                "target": "https://example.com/other",
                "self": False,
                "multiple": False,
                "status": "200",
            },
            "redirect": {"chain": [url], "hops": 0, "final_status": "200", "loop": False},
            "robots": {"*": [["Allow", "/"]]},
            "meta_robots": "index, follow",
            "hreflang": [],
            "ai_crawl": [],
            "serp": {
                "title": "",
                "description": "",
                "url": url,
                "site_name": "",
                "breadcrumb": "",
                "favicon": "",
            },
            "serp_audit": {},
            "keywords": [],
            "content_quality": {
                "word_count": 80,
                "thin_content_risk": "High",
                "heading_structure": "Missing H1",
                "title_h1_alignment": "Missing",
                "verdict": "Weak",
            },
            "ai_visibility": {
                "summary": {
                    "verdict": "Needs work",
                    "good_count": 0,
                    "warning_count": 1,
                    "critical_count": 0,
                },
                "checks": [
                    {
                        "area": "Answerability",
                        "check": "Intro answers the topic quickly",
                        "status": "warning",
                        "details": "The answer is not explicit.",
                        "recommendation": "Add a concise answer near the top.",
                        "key": "answerability_intro",
                    }
                ],
            },
            "performance": {
                "summary": {"verdict": "Needs work"},
                "issues": [
                    {
                        "key": "image_weight",
                        "severity": "warning",
                        "message": "Large image",
                        "evidence": "Hero image is heavy.",
                        "recommendation": "Compress the hero image.",
                    }
                ],
            },
            "social": {},
        }
    )


def test_issues_for_site_report_streams_full_payload_from_run_repository(tmp_path: Path) -> None:
    # H1/H2: a store-backed report carries only a CrawlRunRef (no per-URL
    # results); issues_for_site_report streams every URL through the run-bound
    # repository, so the full payload-derived issues are recovered — identical to
    # the in-memory (store-less) report that kept the payload inline.
    url = "https://example.com/page"
    payload = _payload(url)
    assert issues_for_payload(url, payload)  # precondition: this payload yields issues

    db = tmp_path / "crawl.db"
    store = CrawlStore(db)
    run_id = store.start_run("example.com", "https://example.com/", "list")
    store.save_audit(run_id, StoredAudit(url=url, http_status="200", payload=payload.to_mapping()))
    store.finish_run(run_id)
    store.close()

    run_report = SiteCrawlReport.from_run(
        CrawlRunRef(db, run_id),
        discovered_count=1,
        crawled_count=1,
        skipped_count=0,
        failed_count=0,
        base_url="https://example.com/",
    )
    inline_report = SiteCrawlReport.from_results([SiteCrawlResult.from_payload(url, payload)], discovered_count=1)

    streamed = issues_for_site_report(run_report)
    assert streamed  # the payload-derived issues are present
    assert streamed == issues_for_site_report(inline_report)


def test_issues_for_payload_extracts_prioritized_evidence() -> None:
    url = "https://example.com/page"
    issues = issues_for_payload(url, _payload(url))
    by_id = {issue.issue_id: issue for issue in issues}

    assert by_id["indexability.canonicalized_elsewhere"].severity == IssueSeverity.WARNING
    assert by_id["meta.title_missing"].category == IssueCategory.META
    assert by_id["content.h1_missing"].recommendation
    assert by_id["images.diagnostic"].evidence[0].value.startswith("https://example.com/hero.jpg (")
    assert by_id["links.bad_status"].evidence == (IssueEvidence("HTTP 404", "https://example.com/missing"),)
    assert by_id["structured_data.error"].reason
    assert "structured_data.eligibility_incomplete" not in by_id  # the error above already says it
    assert by_id["performance.image_weight"].recommendation == "Compress the hero image."
    assert by_id["ai_geo.answerability_intro"].confidence == "medium"


def test_pseudo_link_issue_reports_counts_per_kind_in_reason() -> None:
    url = "https://example.com/page"
    payload = replace(
        _payload(url),
        pseudo_links={
            "counts": {"anchor_hash": 2, "onclick_element": 1},
            "samples": {"anchor_hash": ['a href="#" "Read more"']},
            "total": 3,
        },
    )

    issues = issues_for_payload(url, payload)
    by_id = {issue.issue_id: issue for issue in issues}

    assert "links.uncrawlable" in by_id
    issue = by_id["links.uncrawlable"]
    assert issue.category == IssueCategory.LINKS
    assert issue.severity == IssueSeverity.WARNING
    assert "anchor_hash: 2" in issue.reason
    assert "onclick_element: 1" in issue.reason


def test_pseudo_link_issue_absent_when_group_missing_or_total_zero() -> None:
    url = "https://example.com/page"
    # _payload() never sets pseudo_links (mirrors an old blob / absent group).
    absent_ids = {issue.issue_id for issue in issues_for_payload(url, _payload(url))}
    assert "links.uncrawlable" not in absent_ids

    zeroed = replace(_payload(url), pseudo_links={"counts": {}, "samples": {}, "total": 0})
    zero_ids = {issue.issue_id for issue in issues_for_payload(url, zeroed)}
    assert "links.uncrawlable" not in zero_ids


def test_text_glitch_issue_reports_counts_and_first_sample_at_threshold() -> None:
    url = "https://example.com/page"
    base = _payload(url)
    payload = replace(
        base,
        content_quality=replace(
            base.content_quality,
            text_glitches={
                "duplicate_words": 2,
                "doubled_punctuation": 1,
                "space_before_punct": 0,
                "total": 3,
                "samples": ['duplicate word: "the the" — "...the the cat sat..."'],
            },
        ),
    )

    issues = issues_for_payload(url, payload)
    by_id = {issue.issue_id: issue for issue in issues}

    assert "content.text_glitches" in by_id
    issue = by_id["content.text_glitches"]
    assert issue.severity == IssueSeverity.INFO
    assert issue.category == IssueCategory.CONTENT
    assert "2 duplicate word" in issue.reason
    assert "1 doubled punctuation" in issue.reason
    assert "the the" in issue.reason
    assert IssueEvidence("Total", "3") in issue.evidence


def test_text_glitch_issue_silent_below_threshold() -> None:
    url = "https://example.com/page"
    base = _payload(url)
    payload = replace(
        base,
        content_quality=replace(
            base.content_quality,
            text_glitches={
                "duplicate_words": 2,
                "doubled_punctuation": 0,
                "space_before_punct": 0,
                "total": 2,
                "samples": [],
            },
        ),
    )

    ids = {issue.issue_id for issue in issues_for_payload(url, payload)}
    assert "content.text_glitches" not in ids


def test_text_glitch_issue_absent_when_group_missing_or_old_blob() -> None:
    url = "https://example.com/page"
    # _payload() never sets text_glitches — this doubles as the "old blob"
    # case: a pre-G15 stored payload has no text_glitches key at all, and
    # ContentQuality.from_raw defaults it to {} rather than failing to load.
    payload = _payload(url)
    assert payload.content_quality.text_glitches == {}
    ids = {issue.issue_id for issue in issues_for_payload(url, payload)}
    assert "content.text_glitches" not in ids


def test_severity_order_and_color_roles_are_conservative() -> None:
    assert severity_rank(IssueSeverity.CRITICAL) < severity_rank(IssueSeverity.WARNING)
    assert severity_rank(IssueSeverity.WARNING) < severity_rank(IssueSeverity.INFO)
    assert severity_color_role(IssueSeverity.CRITICAL) == "bad"
    assert severity_color_role(IssueSeverity.WARNING) == "warn"
    assert severity_color_role(IssueSeverity.INFO) == "info"


def test_dedupe_issues_keeps_first_sorted_unique_issue() -> None:
    first = AuditIssue(
        issue_id="meta.title_missing",
        category=IssueCategory.META,
        severity=IssueSeverity.WARNING,
        source="Meta",
        reason="Missing title",
        recommendation="Add title",
        evidence=(IssueEvidence("Title", "Missing"),),
        url="https://example.com/page",
    )
    duplicate = AuditIssue(
        issue_id=first.issue_id,
        category=first.category,
        severity=IssueSeverity.CRITICAL,
        source=first.source,
        reason="Duplicate",
        recommendation="Different",
        evidence=first.evidence,
        url=first.url,
    )

    assert dedupe_issues([first, duplicate]) == [duplicate]


def test_issues_for_site_report_includes_failed_rows_and_payload_issues() -> None:
    ok = SiteCrawlResult.from_payload("https://example.com/page", _payload())
    failed = SiteCrawlResult.failed("https://example.com/fail", "boom")
    report = SiteCrawlReport.from_results([ok, failed], discovered_count=2)

    issues = issues_for_site_report(report)
    ids = {issue.issue_id for issue in issues}

    assert "crawl.fetch_error" in ids
    assert "meta.title_missing" in ids
    assert any(issue.url == "https://example.com/fail" for issue in issues)


def _link(target: str, status: str) -> list[str]:
    return [target, "anchor", "Internal", "follow", status, "", "Body", "", "com"]


def test_every_broken_link_on_a_page_is_listed_in_one_issue() -> None:
    url = "https://example.com/page"
    links = [
        _link("https://example.com/a", "404"),
        _link("https://example.com/a", "404"),  # the same link twice on the page
        _link("https://other.com/b", "0"),
        _link("https://example.com/moved", "301"),
        _link("https://other.com/moved", "301"),
        _link("https://example.com/ok", "200"),
    ]
    by_id = {issue.issue_id: issue for issue in issues_for_payload(url, replace(_payload(url), links=links))}

    assert by_id["links.bad_status"].evidence == (
        IssueEvidence("HTTP 404", "https://example.com/a"),
        IssueEvidence("No response", "https://other.com/b"),
    )
    assert by_id["links.internal_redirect"].evidence == (IssueEvidence("HTTP 301", "https://example.com/moved"),)
    assert by_id["links.internal_redirect"].severity == IssueSeverity.INFO


def test_long_evidence_says_how_much_it_leaves_out() -> None:
    url = "https://example.com/page"
    links = [_link(f"https://example.com/{n}", "404") for n in range(40)]
    by_id = {issue.issue_id: issue for issue in issues_for_payload(url, replace(_payload(url), links=links))}
    assert by_id["links.bad_status"].evidence[-1] == IssueEvidence("Not shown", "15 more")


@pytest.mark.parametrize(("status", "words"), [("404", "HTTP error"), ("429", "turned the audit away")])
def test_a_single_error_page_is_not_graded_as_if_it_were_the_real_page(status: str, words: str) -> None:
    url = "https://example.com/page"
    page = _payload(url)
    issues = issues_for_payload(url, replace(page, redirect=replace(page.redirect, final_status=status)))
    assert [issue.issue_id for issue in issues] == ["crawl.http_error"]
    assert words in issues[0].reason
    assert issues[0].evidence == (IssueEvidence("HTTP status", status),)


def test_menu_toggles_are_info_and_disguised_links_a_warning() -> None:
    url = "https://example.com/page"
    toggles = {"counts": {"anchor_hash": 2, "anchor_javascript": 1}, "samples": {}, "total": 3}
    found = issues_for_payload(url, replace(_payload(url), pseudo_links=toggles))
    assert next(issue.severity for issue in found if issue.issue_id == "links.uncrawlable") == IssueSeverity.INFO


def test_an_error_page_reports_the_error_and_where_it_is_linked_not_its_content() -> None:
    url = "https://example.com/gone"
    result = replace(SiteCrawlResult.from_payload(url, _payload(url)), status="404", discovered_from="https://e.com/")
    issues = issues_for_site_report(SiteCrawlReport.from_results([result], discovered_count=1))
    assert [issue.issue_id for issue in issues] == ["crawl.http_error"]
    assert IssueEvidence("Linked from", "https://e.com/") in issues[0].evidence


@pytest.mark.parametrize(
    ("broad", "specific", "dropped"),
    [
        ("ai_geo.citation_stability", "indexability.redirected", True),
        ("content.quality_weak", "ai_geo.topic_depth", True),
        ("content.quality_weak", "content.h1_missing", True),
        ("ai_geo.answer_chunking", "content.h1_missing", True),
        ("ai_geo.topic_alignment", "meta.title_missing", True),
        ("ai_geo.topic_alignment", "content.h1_multiple", False),
    ],
)
def test_a_broad_finding_is_not_repeated_next_to_its_cause(broad: str, specific: str, dropped: bool) -> None:
    template = issues_for_payload("https://example.com/page", _payload())[0]
    issues = [replace(template, issue_id=broad), replace(template, issue_id=specific)]
    kept = [issue.issue_id for issue in _without_restatements(issues)]
    assert kept == ([specific] if dropped else [broad, specific])


def test_a_redirected_page_says_what_to_do_about_the_redirect() -> None:
    url = "https://example.com/old"
    payload = _payload(url)
    chain = [url, "https://example.com/new"]
    moved = replace(
        payload, redirect=replace(payload.redirect, chain=chain, hops=1, final_status="200"), meta_robots="index"
    )
    issue = next(item for item in issues_for_payload(url, moved) if item.issue_id.startswith("indexability."))
    assert issue.issue_id == "indexability.redirected"
    assert "final URL" in issue.recommendation
