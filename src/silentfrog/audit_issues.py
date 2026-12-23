from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from .crawl_run_repository import open_report_repository
from .crawl_types import CrawlPayload, StructuredDataEligibility
from .image_diagnostics import DIAGNOSTIC_COL, LOAD_FAILURE_NOTE, MISSING_ALT_NOTE, NOTE_SEPARATOR, SRC_COL
from .indexability import build_indexability_rows
from .issue_model import (
    AuditIssue,
    IssueCategory,
    IssueEvidence,
    IssueSeverity,
    evidence_rows,
    severity_color_role,
    severity_rank,
)
from .link_status import is_broken_link_status, is_refused_link_status, status_code
from .serp_width import DESCRIPTION_SLOT, TITLE_SLOT, snippet_fit, snippet_width
from .site_crawl_types import (
    SITEMAP_SOURCE,
    SiteCrawlReport,
    SiteCrawlResult,
    payload_meta_value,
)
from .site_issues import SiteIssueCollector
from .web_hosts import is_same_site_host


def issues_for_payload(url: str, payload: CrawlPayload) -> list[AuditIssue]:
    # An error page's missing title or thin text is a symptom, not a finding.
    if status_code(payload.redirect.final_status) >= 400:
        return [_http_error_issue(url, payload.redirect.final_status, "Indexability")]
    issues: list[AuditIssue] = []
    issues.extend(_indexability_issues(url, payload))
    issues.extend(_meta_issues(url, payload))
    issues.extend(_content_issues(url, payload))
    issues.extend(_image_issues(url, payload.images))
    issues.extend(_link_issues(url, payload.links))
    issues.extend(_pseudo_link_issues(url, payload))
    issues.extend(_structured_data_issues(url, payload))
    issues.extend(_performance_issues(url, payload))
    issues.extend(_ai_visibility_issues(url, payload))
    issues.extend(_accessibility_issues(url, payload))
    return dedupe_issues(_without_restatements(issues))


# Broad check -> prefixes of the specific findings that already say the same thing.
_RESTATED_BY = {
    "ai_geo.citation_stability": ("indexability.",),
    "ai_geo.citation_images_alt": ("images.missing_alt",),
    "ai_geo.topic_alignment": ("meta.title_missing", "content.h1_missing"),
    "ai_geo.answer_chunking": ("content.h1_missing",),
    "content.quality_weak": ("ai_geo.topic_depth", "content.h1_missing", "meta.title_missing"),
}


def _without_restatements(issues: Sequence[AuditIssue]) -> list[AuditIssue]:
    """Drop a broad finding when its specific cause is already on the list, so
    one defect does not read as two."""
    ids = tuple(issue.issue_id for issue in issues)
    return [
        issue
        for issue in issues
        if issue.issue_id not in _RESTATED_BY or not any(item.startswith(_RESTATED_BY[issue.issue_id]) for item in ids)
    ]


def issues_for_site_report(report: SiteCrawlReport) -> list[AuditIssue]:
    """Aggregate issues across a crawl by streaming every audited URL through the
    report's run-bound repository (H1/H2), so large store-backed crawls are never
    silently truncated to the first in-memory window. Successful rows carry their
    full payload (losslessly rebuilt, H0); failed/skipped rows contribute only
    their crawl-level issue."""
    with open_report_repository(report) as repo:
        return issues_for_results(repo.stream_results())


def issues_for_results(results: Iterable[SiteCrawlResult]) -> list[AuditIssue]:
    """Aggregate issues from an already-streamed ``results`` sequence (v3 G8).

    Shares the per-result issue logic with :func:`issues_for_site_report` — a
    consumer that also needs the raw results (e.g. the HTML report) streams the
    crawl once via ``stream_report_results`` and reuses that list here instead
    of triggering a second full payload stream."""
    issues: list[AuditIssue] = []
    site = SiteIssueCollector()
    for result in results:
        site.observe(result)
        issues.extend(_site_result_issues(result))
        if result.payload and not result.is_http_error:
            issues.extend(issues_for_payload(result.url, result.payload))
    return dedupe_issues([*issues, *site.issues()])


def dedupe_issues(issues: Iterable[AuditIssue]) -> list[AuditIssue]:
    output: list[AuditIssue] = []
    seen: set[tuple[str, str, str]] = set()
    for issue in sorted(issues, key=_issue_sort_key):
        key = issue.key()
        if key in seen:
            continue
        output.append(issue)
        seen.add(key)
    return output


def _issue_sort_key(issue: AuditIssue) -> tuple[int, str, str]:
    return severity_rank(issue.severity), issue.category.value, issue.url


def _site_result_issues(result: SiteCrawlResult) -> list[AuditIssue]:
    if result.status == "skipped":
        return []
    if result.status == "error":
        return [
            _issue(
                "crawl.fetch_error",
                IssueCategory.CRAWL,
                IssueSeverity.CRITICAL,
                result.url,
                "The URL could not be crawled.",
                "Review the error, retry with gentle crawl settings, or check whether the URL is reachable.",
                "Site Crawl",
                [("Error", result.error or "Unknown error"), *_discovery_evidence(result)],
            )
        ]
    if result.is_http_error:
        return [_http_error_issue(result.url, result.status, "Site Crawl", _discovery_evidence(result))]
    return []


def _http_error_issue(
    url: str, status: str, source: str, found_through: Sequence[tuple[str, object]] = ()
) -> AuditIssue:
    reason, recommendation = (
        (
            "The server turned the audit away, so the page itself could not be checked.",
            "Retry later or with gentle crawl settings. If it keeps happening, allow the audit through the "
            "site's login, firewall or bot protection.",
        )
        if is_refused_link_status(status)
        else (
            "The page fetch returned an HTTP error.",
            "Fix the URL response or remove it from the crawl target set.",
        )
    )
    return _issue(
        "crawl.http_error",
        IssueCategory.CRAWL,
        IssueSeverity.CRITICAL,
        url,
        reason,
        recommendation,
        source,
        [("HTTP status", status), *found_through],
    )


def _discovery_evidence(result: SiteCrawlResult) -> list[tuple[str, object]]:
    if not result.discovered_from:
        return []
    if result.discovered_from == SITEMAP_SOURCE:
        return [("Listed in", "sitemap")]
    return [("Linked from", result.discovered_from)]


# Verdict -> severity, what it means, what to do. A redirect or a canonical to
# another URL is often deliberate, and the target still gets indexed, so neither
# ranks with a page nobody can index.
_INDEXABILITY_ISSUES = {
    "Not indexable": (
        IssueSeverity.CRITICAL,
        "The page does not answer with a success status, so it cannot be indexed.",
        "Fix the server response, or remove the links that point here.",
    ),
    "Blocked by robots.txt": (
        IssueSeverity.CRITICAL,
        "robots.txt stops crawlers from reading the page.",
        "Remove the matching Disallow rule if the page belongs in search. To keep it out, allow crawling and use "
        "noindex: a blocked URL can still be indexed from links alone.",
    ),
    "Noindex": (
        IssueSeverity.CRITICAL,
        "A noindex directive keeps the page out of search results.",
        "If that is not intended, remove noindex from the robots meta tag or the X-Robots-Tag header.",
    ),
    "Redirected": (
        IssueSeverity.WARNING,
        "The URL redirects, and search engines index its target instead.",
        "If the move is deliberate, point internal links and the sitemap at the final URL.",
    ),
    "Canonicalized elsewhere": (
        IssueSeverity.WARNING,
        "The canonical asks search engines to index another URL instead of this one.",
        "Check that the canonical target is the version you want in results; otherwise point it at this page.",
    ),
    "Indexable with warnings": (
        IssueSeverity.WARNING,
        "The page is indexable, but it has several canonicals or one that does not respond correctly.",
        "Keep a single canonical per page, pointing to a URL that answers 200.",
    ),
}


def _indexability_issues(url: str, payload: CrawlPayload) -> list[AuditIssue]:
    rows = build_indexability_rows(
        payload.redirect.to_dict(),
        payload.canonical.to_dict(),
        payload.meta_robots,
        payload.robots,
    )
    verdict = _row_value(rows, "Overall verdict")
    if verdict not in _INDEXABILITY_ISSUES:
        return []
    severity, reason, recommendation = _INDEXABILITY_ISSUES[verdict]
    return [
        _issue(
            f"indexability.{_slug(verdict)}",
            IssueCategory.INDEXABILITY,
            severity,
            url,
            reason,
            recommendation,
            "Indexability",
            _row_evidence(rows),
        )
    ]


def _meta_issues(url: str, payload: CrawlPayload) -> list[AuditIssue]:
    title = payload_meta_value(payload, "title")
    description = payload_meta_value(payload, "description")
    issues: list[AuditIssue] = []
    if not title:
        issues.append(
            _issue(
                "meta.title_missing",
                IssueCategory.META,
                IssueSeverity.WARNING,
                url,
                "The page has no title tag.",
                "Add a unique, descriptive title.",
                "Meta",
                [("Title", "Missing")],
            )
        )
    if not description:
        issues.append(
            _issue(
                "meta.description_missing",
                IssueCategory.META,
                IssueSeverity.WARNING,
                url,
                "The page has no meta description.",
                "Add a concise meta description for search snippets and sharing context.",
                "Meta",
                [("Meta description", "Missing")],
            )
        )
    if not payload_meta_value(payload, "viewport"):
        issues.append(
            _issue(
                "meta.viewport_missing",
                IssueCategory.META,
                IssueSeverity.WARNING,
                url,
                "The page has no viewport tag, so phones show the desktop layout zoomed out.",
                'Add <meta name="viewport" content="width=device-width, initial-scale=1">.',
                "Meta",
                [("Viewport", "Missing")],
            )
        )
    issues.extend(_snippet_issues(url, title, description))
    return issues


# Google shows what fits, so a cut or thin snippet costs clicks, not rankings.
_SNIPPET_ISSUES = (
    (
        "title",
        "long",
        "The title is wider than a search result shows.",
        "Put the words that matter first and shorten the rest.",
    ),
    (
        "title",
        "short",
        "The title uses little of the space a search result gives it.",
        "Say what the page offers and for whom.",
    ),
    (
        "description",
        "long",
        "The meta description is wider than a search result shows.",
        "Keep the key message in the part that is visible.",
    ),
)


def _snippet_issues(url: str, title: str, description: str) -> list[AuditIssue]:
    fits = {
        "title": (title, TITLE_SLOT, snippet_fit(title, TITLE_SLOT)),
        "description": (description, DESCRIPTION_SLOT, snippet_fit(description, DESCRIPTION_SLOT)),
    }
    return [
        _issue(
            f"meta.{field}_{fit}",
            IssueCategory.META,
            IssueSeverity.INFO,
            url,
            reason,
            recommendation,
            "Meta",
            [
                (field.capitalize(), fits[field][0]),
                ("Width", f"{snippet_width(fits[field][0], fits[field][1])} px"),
                ("Visible in results", f"about {fits[field][1].max_px} px"),
            ],
        )
        for field, fit, reason, recommendation in _SNIPPET_ISSUES
        if fits[field][2] == fit
    ]


def _content_issues(url: str, payload: CrawlPayload) -> list[AuditIssue]:
    issues: list[AuditIssue] = []
    h1_count = sum(1 for row in payload.headers if row and str(row[0]).strip().lower() == "h1")
    if h1_count == 0:
        issues.append(
            _issue(
                "content.h1_missing",
                IssueCategory.CONTENT,
                IssueSeverity.WARNING,
                url,
                "The page has no H1 heading.",
                "Add one clear H1 that describes the primary page topic.",
                "Headers",
                [("H1 count", "0")],
            )
        )
    if h1_count > 1:
        issues.append(
            _issue(
                "content.h1_multiple",
                IssueCategory.CONTENT,
                IssueSeverity.INFO,
                url,
                "The page has multiple H1 headings.",
                "Review heading structure and keep one primary H1 where practical.",
                "Headers",
                [("H1 count", str(h1_count))],
            )
        )
    if payload.content_quality.verdict == "Weak":
        issues.append(
            _issue(
                "content.quality_weak",
                IssueCategory.CONTENT,
                IssueSeverity.WARNING,
                url,
                "The content quality verdict is weak.",
                "Review word count, intro clarity, heading structure, and title/H1 alignment.",
                "Content quality",
                _content_evidence(payload),
            )
        )
    issues.extend(_text_glitch_issues(url, payload))
    return issues


# v3 G15: 3+ total glitches before surfacing an issue — one stray "the the"
# or "!!" is common enough in real copy that a threshold of 1 would be noisy
# (§1.5: measured-but-bad may warn, but the bar should still be meaningful).
_TEXT_GLITCH_MIN_TOTAL = 3


def _text_glitch_issues(url: str, payload: CrawlPayload) -> list[AuditIssue]:
    glitches = payload.content_quality.text_glitches
    total = glitches.get("total", 0)
    if not isinstance(total, int) or total < _TEXT_GLITCH_MIN_TOTAL:
        return []
    return [
        _issue(
            "content.text_glitches",
            IssueCategory.CONTENT,
            IssueSeverity.INFO,
            url,
            _text_glitch_reason(glitches),
            "Proofread the page copy; repeated words and stray punctuation look careless to readers.",
            "Content quality",
            _text_glitch_evidence(glitches),
        )
    ]


def _text_glitch_reason(glitches: dict[str, Any]) -> str:
    reason = (
        f"Detected {glitches.get('duplicate_words', 0)} duplicate word(s), "
        f"{glitches.get('doubled_punctuation', 0)} doubled punctuation mark(s), and "
        f"{glitches.get('space_before_punct', 0)} space-before-punctuation instance(s)."
    )
    samples = glitches.get("samples") or []
    if samples:
        reason += f" First sample: {samples[0]}"
    return reason


def _text_glitch_evidence(glitches: dict[str, Any]) -> list[tuple[str, object]]:
    return [
        ("Duplicate words", glitches.get("duplicate_words", 0)),
        ("Doubled punctuation", glitches.get("doubled_punctuation", 0)),
        ("Space before punctuation", glitches.get("space_before_punct", 0)),
        ("Total", glitches.get("total", 0)),
    ]


@dataclass(frozen=True, slots=True)
class _ImageRule:
    issue_id: str
    severity: IssueSeverity
    reason: str
    recommendation: str


_BROKEN_IMAGE = _ImageRule(
    "images.broken",
    IssueSeverity.WARNING,
    "image(s) do not load.",
    "Fix or remove the image address.",
)
_MISSING_ALT = _ImageRule(
    "images.missing_alt",
    IssueSeverity.WARNING,
    "image(s) have no alt attribute.",
    'Describe the image in its alt attribute; use alt="" when it is only decorative.',
)
_UNOPTIMIZED_IMAGE = _ImageRule(
    "images.diagnostic",
    IssueSeverity.INFO,
    "image(s) could be lighter or better declared.",
    "Review dimensions, caching, responsive sizes, and format recommendations.",
)


def _image_rule(note: str) -> _ImageRule:
    if note.startswith(LOAD_FAILURE_NOTE):
        return _BROKEN_IMAGE
    return _MISSING_ALT if note == MISSING_ALT_NOTE else _UNOPTIMIZED_IMAGE


def _image_issues(url: str, rows: Iterable[Sequence[object]]) -> list[AuditIssue]:
    notes_by_rule: dict[_ImageRule, dict[str, list[str]]] = {
        _BROKEN_IMAGE: {},
        _MISSING_ALT: {},
        _UNOPTIMIZED_IMAGE: {},
    }
    for row in rows:
        src = _row_cell(row, SRC_COL) or "-"
        diagnostic = _row_cell(row, DIAGNOSTIC_COL)
        notes = [note for note in diagnostic.split(NOTE_SEPARATOR) if note not in {"", "OK"}]
        for note in notes:
            seen = notes_by_rule[_image_rule(note)].setdefault(src, [])
            seen.extend([note] if note not in seen else [])
    return [
        _issue(
            rule.issue_id,
            IssueCategory.IMAGES,
            rule.severity,
            url,
            f"{len(images)} {rule.reason}",
            rule.recommendation,
            "Images",
            [("Image", f"{src} ({NOTE_SEPARATOR.join(notes)})") for src, notes in images.items()],
        )
        for rule, images in notes_by_rule.items()
        if images
    ]


def _link_issues(url: str, rows: Iterable[Sequence[object]]) -> list[AuditIssue]:
    links = list(dict.fromkeys((_row_cell(row, 0) or "-", _row_cell(row, 4)) for row in rows))
    broken = [(target, status) for target, status in links if is_broken_link_status(status)]
    refused = [(target, status) for target, status in links if is_refused_link_status(status)]
    redirected = [
        (target, status)
        for target, status in links
        if status in _PERMANENT_REDIRECTS and is_same_site_host(urlparse(target).netloc, urlparse(url).netloc)
    ]
    issues: list[AuditIssue] = []
    if broken:
        issues.append(
            _issue(
                "links.bad_status",
                IssueCategory.LINKS,
                IssueSeverity.WARNING,
                url,
                f"{len(broken)} link(s) on the page are broken.",
                "Update, remove, or fix the linked target.",
                "Links",
                [(_link_status_label(status), target) for target, status in broken],
            )
        )
    if refused:
        issues.append(
            _issue(
                "links.unverified",
                IssueCategory.LINKS,
                IssueSeverity.INFO,
                url,
                f"{len(refused)} link(s) refused the automated check, so they may still work for visitors.",
                "Open them in a browser to confirm; many sites answer crawlers with 401, 403, 429 or 503.",
                "Links",
                [(_link_status_label(status), target) for target, status in refused],
            )
        )
    if redirected:
        issues.append(
            _issue(
                "links.internal_redirect",
                IssueCategory.LINKS,
                IssueSeverity.INFO,
                url,
                f"{len(redirected)} internal link(s) go through a permanent redirect.",
                "Link straight to the final URL to save visitors and crawlers a request.",
                "Links",
                [(_link_status_label(status), target) for target, status in redirected],
            )
        )
    return issues


_PERMANENT_REDIRECTS = {"301", "308"}


def _link_status_label(status: str) -> str:
    return f"HTTP {status}" if _to_int(status) else "No response"


# v3 G14: uncrawlable pseudo-links (anchors without a working href, or
# non-anchor elements acting as links) never surface as `_link_issues` rows —
# `_extract_links` never sees them in the first place. One rollup issue per
# page keeps the recap high-signal instead of one row per pseudo-link.
# An <a> with "#" or "javascript:" is usually a menu or dialog toggle; other
# elements dressed up as links are more likely to hide a destination.
_LINK_LOOKALIKES = {"onclick_element", "role_link"}


def _pseudo_link_issues(url: str, payload: CrawlPayload) -> list[AuditIssue]:
    total = payload.pseudo_links.get("total")
    if not isinstance(total, int) or total <= 0:
        return []
    counts_raw = payload.pseudo_links.get("counts")
    counts = counts_raw if isinstance(counts_raw, dict) else {}
    breakdown = ", ".join(f"{kind}: {count}" for kind, count in sorted(counts.items()))
    reason = f"Page has {total} pseudo-link(s) crawlers cannot follow"
    reason += f" ({breakdown})." if breakdown else "."
    evidence = [(kind, count) for kind, count in sorted(counts.items())] or [("Total", total)]
    return [
        _issue(
            "links.uncrawlable",
            IssueCategory.LINKS,
            IssueSeverity.WARNING if _LINK_LOOKALIKES & counts.keys() else IssueSeverity.INFO,
            url,
            reason,
            "Use real <a href> links for crawlable navigation; keep JS handlers as an enhancement only.",
            "Links",
            evidence,
        )
    ]


def _structured_data_issues(url: str, payload: CrawlPayload) -> list[AuditIssue]:
    errors = payload.schema.summary.errors
    incomplete = [
        item for item in payload.schema.eligibility if item.eligibility.lower() not in {"eligible", "not detected"}
    ]
    issues: list[AuditIssue] = []
    if errors:
        issues.append(
            _issue(
                "structured_data.error",
                IssueCategory.STRUCTURED_DATA,
                IssueSeverity.WARNING,
                url,
                f"Structured data has {len(errors)} error(s) that keep it out of rich results.",
                "Review the structured data block and fix the reported error.",
                "Structured data",
                [("Error", error) for error in errors],
            )
        )
    if incomplete and not errors:
        issues.append(
            _issue(
                "structured_data.eligibility_incomplete",
                IssueCategory.STRUCTURED_DATA,
                IssueSeverity.WARNING,
                url,
                "Detected structured data is incomplete for a rich result opportunity.",
                "Add the missing required fields.",
                "Structured eligibility",
                [(item.schema_type or "-", _eligibility_evidence(item)) for item in incomplete],
            )
        )
    return issues


def _eligibility_evidence(item: StructuredDataEligibility) -> str:
    missing = ", ".join(item.missing_fields)
    return f"{item.eligibility}; missing {missing}" if missing else item.eligibility


def _performance_issues(url: str, payload: CrawlPayload) -> list[AuditIssue]:
    output: list[AuditIssue] = []
    for item in payload.performance.issues:
        output.append(
            _issue(
                f"performance.{item.key or 'issue'}",
                IssueCategory.PERFORMANCE,
                _severity_from_text(item.severity),
                url,
                item.message or "A performance issue was detected.",
                item.recommendation or "Review the performance evidence and optimize the affected resource.",
                "Performance",
                [("Evidence", item.evidence or "-")],
            )
        )
    return output


def _ai_visibility_issues(url: str, payload: CrawlPayload) -> list[AuditIssue]:
    output: list[AuditIssue] = []
    for check in payload.ai_visibility.checks:
        severity = _severity_from_text(check.status)
        if severity == IssueSeverity.INFO:
            continue
        output.append(
            _issue(
                f"ai_geo.{check.key or _slug(check.check)}",
                IssueCategory.AI_GEO,
                severity,
                url,
                check.details or check.check,
                check.recommendation or "Review the AI/GEO visibility recommendation.",
                "AI Visibility",
                [("Area", check.area), ("Check", check.check), ("Status", check.status)],
                confidence="medium",
            )
        )
    return output


# v3 G4 Stage 1: axe-core "impact" tiers -> issue severity. §1.5 — a
# measured-but-bad signal may warn/critical, but moderate/minor axe findings
# are numerous and often low real-world impact (e.g. redundant ARIA), so they
# stay info-level to keep the hints view high-signal; only critical/serious
# (broken keyboard access, missing labels, failed contrast, etc.) surface as
# actionable issues.
_IMPACT_SEVERITY = {
    "critical": IssueSeverity.CRITICAL,
    "serious": IssueSeverity.WARNING,
    "moderate": IssueSeverity.INFO,
    "minor": IssueSeverity.INFO,
}


def _accessibility_issues(url: str, payload: CrawlPayload) -> list[AuditIssue]:
    violations = payload.accessibility.get("violations")
    if not isinstance(violations, list):
        return []
    return [_accessibility_issue(url, item) for item in violations if isinstance(item, dict)]


def _accessibility_issue(url: str, violation: dict[str, object]) -> AuditIssue:
    rule_id = str(violation.get("id") or "unknown")
    impact = str(violation.get("impact") or "")
    help_text = str(violation.get("help") or "An accessibility rule failed.")
    help_url = str(violation.get("help_url") or "")
    node_count = violation.get("nodes", 0)
    recommendation = (
        f"Fix per {help_url}" if help_url else "Review the axe-core violation and fix the affected elements."
    )
    return _issue(
        f"accessibility.{rule_id}",
        IssueCategory.ACCESSIBILITY,
        _IMPACT_SEVERITY.get(impact, IssueSeverity.INFO),
        url,
        f"{help_text} ({node_count} element(s) affected).",
        recommendation,
        "Accessibility",
        [("Rule", rule_id), ("Impact", impact or "-"), ("Elements affected", node_count)],
    )


def _issue(
    issue_id: str,
    category: IssueCategory,
    severity: IssueSeverity,
    url: str,
    reason: str,
    recommendation: str,
    source: str,
    evidence: Iterable[tuple[str, object]],
    *,
    scope: str = "page",
    confidence: str = "high",
) -> AuditIssue:
    return AuditIssue(
        issue_id=issue_id,
        category=category,
        severity=severity,
        source=source,
        reason=reason,
        recommendation=recommendation,
        evidence=evidence_rows(evidence),
        url=url,
        scope=scope,
        confidence=confidence,
    )


def _severity_from_text(value: str) -> IssueSeverity:
    normalized = value.strip().lower()
    if normalized in {"critical", "bad", "high", "weak"}:
        return IssueSeverity.CRITICAL
    if normalized in {"warning", "warn", "needs work", "medium"}:
        return IssueSeverity.WARNING
    return IssueSeverity.INFO


def _row_value(rows: Iterable[Sequence[object]], key: str) -> str:
    expected = key.lower()
    for row in rows:
        if len(row) > 1 and str(row[0]).strip().lower() == expected:
            return str(row[1]).strip()
    return ""


def _row_evidence(rows: Iterable[Sequence[object]]) -> tuple[tuple[str, str], ...]:
    return tuple((str(row[0]), str(row[1])) for row in rows if len(row) > 1)


def _content_evidence(payload: CrawlPayload) -> list[tuple[str, object]]:
    quality = payload.content_quality
    return [
        ("Word count", quality.word_count),
        ("Thin content risk", quality.thin_content_risk or "-"),
        ("Heading structure", quality.heading_structure or "-"),
        ("Title/H1 alignment", quality.title_h1_alignment or "-"),
    ]


def _row_cell(row: Sequence[object], index: int) -> str:
    if len(row) <= index:
        return ""
    return str(row[index]).strip()


def _to_int(value: object) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


def _slug(value: str) -> str:
    return "_".join(part for part in value.strip().lower().replace("/", " ").split() if part)


__all__ = [
    "AuditIssue",
    "IssueCategory",
    "IssueEvidence",
    "IssueSeverity",
    "dedupe_issues",
    "issues_for_payload",
    "issues_for_results",
    "issues_for_site_report",
    "severity_color_role",
    "severity_rank",
]
