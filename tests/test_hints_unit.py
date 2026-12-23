"""Unit tests for the v3 G1 prioritized hints engine."""

from __future__ import annotations

from silentfrog.ai_visibility import _AI_VISIBILITY_CHECK_TOOLTIPS
from silentfrog.audit_issues import AuditIssue, IssueCategory, IssueSeverity
from silentfrog.hints import build_hints
from silentfrog.issue_model import health_score
from silentfrog.issue_titles import issue_title
from silentfrog.perf_metrics import _PERFORMANCE_ISSUE_TOOLTIPS


def _issue(issue_id: str, severity: IssueSeverity, url: str, category=IssueCategory.META) -> AuditIssue:
    return AuditIssue(
        issue_id=issue_id,
        category=category,
        severity=severity,
        source="Test",
        reason=f"{issue_id} reason",
        recommendation=f"Fix {issue_id}.",
        evidence=(),
        url=url,
    )


def test_hints_group_by_issue_id_and_count_distinct_urls() -> None:
    issues = [
        _issue("meta.description_missing", IssueSeverity.WARNING, "https://e.com/a"),
        _issue("meta.description_missing", IssueSeverity.WARNING, "https://e.com/b"),
        _issue("meta.description_missing", IssueSeverity.WARNING, "https://e.com/b"),  # dup url
    ]
    hints = build_hints(issues)
    assert len(hints) == 1
    assert hints[0].affected_urls == 2  # distinct urls only
    assert hints[0].sample_urls == ("https://e.com/a", "https://e.com/b")


def test_severity_dominates_prevalence_in_ranking() -> None:
    issues = [_issue("crit.one", IssueSeverity.CRITICAL, "https://e.com/x")]
    # 50 warning-affected pages must NOT outrank a single critical.
    issues += [_issue("warn.many", IssueSeverity.WARNING, f"https://e.com/p{i}") for i in range(50)]
    hints = build_hints(issues)
    assert hints[0].issue_id == "crit.one"
    assert hints[0].severity == IssueSeverity.CRITICAL
    assert hints[1].issue_id == "warn.many"
    assert hints[1].affected_urls == 50


def test_prevalence_breaks_ties_within_a_severity_band() -> None:
    issues = [_issue("warn.rare", IssueSeverity.WARNING, "https://e.com/a")]
    issues += [_issue("warn.common", IssueSeverity.WARNING, f"https://e.com/c{i}") for i in range(10)]
    ordered = [h.issue_id for h in build_hints(issues)]
    assert ordered == ["warn.common", "warn.rare"]  # more-affected first


def test_strongest_severity_in_a_group_wins() -> None:
    issues = [
        _issue("mixed", IssueSeverity.WARNING, "https://e.com/a"),
        _issue("mixed", IssueSeverity.CRITICAL, "https://e.com/b"),
    ]
    hint = build_hints(issues)[0]
    assert hint.severity == IssueSeverity.CRITICAL
    assert "mixed" in hint.title


def test_headline_scales_with_page_count() -> None:
    issues = [_issue("meta.title_missing", IssueSeverity.WARNING, f"https://e.com/p{i}") for i in range(3)]
    hint = build_hints(issues)[0]
    assert "3 pages" in hint.headline()
    assert "3 of 100 pages" in hint.headline(total_items=100)
    # A single-page audit (no url) reads as the bare title, no page count.
    single = build_hints([_issue("meta.title_missing", IssueSeverity.WARNING, "")])[0]
    assert single.affected_urls == 1
    assert single.headline() == single.title


def test_a_group_is_titled_by_the_problem_not_by_one_page() -> None:
    def weak(url: str, words: int) -> AuditIssue:
        reason = f"Word count: {words}; Intro: missing"
        return AuditIssue(
            "ai_geo.topic_depth", IssueCategory.AI_GEO, IssueSeverity.WARNING, "AI", reason, "Fix.", (), url
        )

    single = build_hints([weak("https://e.com/a", 12)])[0]
    group = build_hints([weak("https://e.com/a", 12), weak("https://e.com/b", 90)])[0]

    assert group.headline() == "Content is too short to answer a question — 2 pages"
    assert group.detail == ""
    assert single.title == group.title
    assert single.detail == "Word count: 12; Intro: missing"


def test_every_ai_check_has_a_title_of_its_own() -> None:
    untitled = [key for key in _AI_VISIBILITY_CHECK_TOOLTIPS if issue_title(f"ai_geo.{key}", "?") == "?"]
    assert untitled == []


def test_unregistered_titles_drop_the_per_page_count() -> None:
    assert issue_title("accessibility.label", "Inputs need labels (4 element(s) affected).") == "Inputs need labels"


def test_defects_rank_above_heuristics_of_the_same_severity() -> None:
    def on_pages(issue_id: str, severity: IssueSeverity, category: IssueCategory, count: int) -> list[AuditIssue]:
        return [_issue(issue_id, severity, f"https://e.com/{n}", category) for n in range(count)]

    issues = [
        *on_pages("ai_geo.eeat_author_bio", IssueSeverity.WARNING, IssueCategory.AI_GEO, 50),
        *on_pages("links.bad_status", IssueSeverity.WARNING, IssueCategory.LINKS, 1),
        *on_pages("ai_geo.access_agents", IssueSeverity.CRITICAL, IssueCategory.AI_GEO, 1),
        *on_pages("links.orphan_page", IssueSeverity.INFO, IssueCategory.LINKS, 50),
    ]
    assert [hint.issue_id for hint in build_hints(issues)] == [
        "ai_geo.access_agents",
        "links.bad_status",
        "ai_geo.eeat_author_bio",
        "links.orphan_page",
    ]


def test_health_score_is_an_average_so_crawl_size_does_not_move_it() -> None:
    def broken(count: int) -> list[AuditIssue]:
        return [_issue("x", IssueSeverity.CRITICAL, f"https://e.com/{n}") for n in range(count)]

    assert health_score([], 10) == 100
    assert health_score(broken(1), 10) == health_score(broken(100), 1000) == 96
    assert health_score([], 0) == 0
    many_on_one_page = [_issue(f"i{n}", IssueSeverity.CRITICAL, "https://e.com/") for n in range(9)]
    assert health_score(many_on_one_page, 2) == 50  # a page cannot lose more than its 100 points
    heuristic = _issue("ai_geo.x", IssueSeverity.CRITICAL, "https://e.com/", IssueCategory.AI_GEO)
    assert health_score([heuristic], 1) == 99


def test_performance_titles_do_not_depend_on_the_severity_of_one_page() -> None:
    untitled = [key for key in _PERFORMANCE_ISSUE_TOOLTIPS if issue_title(f"performance.{key}", "?") == "?"]
    assert untitled == []
