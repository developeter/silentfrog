"""Findings that only exist when pages are compared with each other.

A single-page audit cannot see a duplicate title, a canonical aimed at a
redirect, or a page nothing links to. ``SiteIssueCollector`` is fed one result
at a time while a crawl streams from disk and keeps only short strings, never
payloads, so it stays usable on very large crawls.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from urllib.parse import urlparse

from .crawl_types import CrawlPayload
from .issue_model import AuditIssue, IssueCategory, IssueSeverity, evidence_rows
from .pagination import first_of_each_sequence
from .site_crawl_types import (
    SITEMAP_SOURCE,
    SiteCrawlResult,
    normalize_site_url,
    payload_meta_value,
)
from .web_hosts import is_same_site_host

_INDEXABLE = {"Indexable", "Indexable with warnings"}
# Not audited: nothing is known about whether search engines can index them.
_UNKNOWN = {"", "-", "Skipped", "Failed"}
_SAMPLE_URLS = 5
# With more linked pages than this left uncrawled (URL limit, partial sitemap),
# "nothing links here" would mostly mean "the linking page was not crawled".
_MAX_UNCRAWLED_SHARE = 0.1
_SOURCE = "Site Crawl"
_LINK_URL_COL = 0
_HREFLANG_URL_COL = 1


@dataclass(frozen=True, slots=True)
class _DuplicateRule:
    issue_id: str
    category: IssueCategory
    severity: IssueSeverity
    label: str
    recommendation: str
    paginated_may_share: bool = False


_DUPLICATE_TITLE = _DuplicateRule(
    "meta.title_duplicate",
    IssueCategory.META,
    IssueSeverity.WARNING,
    "title",
    "Give each page a title that says what sets it apart, or merge pages that serve the same purpose.",
    paginated_may_share=True,
)
_DUPLICATE_DESCRIPTION = _DuplicateRule(
    "meta.description_duplicate",
    IssueCategory.META,
    IssueSeverity.INFO,
    "meta description",
    "Write a description specific to each page, or leave it out so the search engine picks a relevant excerpt.",
    paginated_may_share=True,
)
_DUPLICATE_TEXT = _DuplicateRule(
    "content.duplicate_text",
    IssueCategory.CONTENT,
    IssueSeverity.WARNING,
    "body text",
    "Keep one version and point the others to it with a canonical or a 301 redirect.",
)


@dataclass
class SiteIssueCollector:
    """Accumulates the few facts per page that cross-page checks compare."""

    _verdicts: dict[str, str] = field(default_factory=dict)
    _pages_by_title: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    _pages_by_description: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    _pages_by_text: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    _canonicals: list[tuple[str, str]] = field(default_factory=list)
    _alternates: dict[str, set[str]] = field(default_factory=dict)
    _in_sitemap: list[str] = field(default_factory=list)
    _seen_hrefs: set[str] = field(default_factory=set)
    _linked: set[str] = field(default_factory=set)

    def observe(self, result: SiteCrawlResult) -> None:
        url = normalize_site_url(result.url)
        self._verdicts[url] = f"HTTP {result.status}" if result.is_http_error else result.indexability
        if result.discovered_from == SITEMAP_SOURCE:
            self._in_sitemap.append(url)
        if result.payload is None:
            return
        self._observe_links(url, result.payload)
        if not result.is_http_error:
            self._observe_page(url, result.payload)

    def _observe_links(self, url: str, payload: CrawlPayload) -> None:
        # The same menu links repeat on every page, so each address is parsed once.
        host = urlparse(url).netloc
        for href in {str(row[_LINK_URL_COL]) for row in payload.links if row} - self._seen_hrefs:
            target = normalize_site_url(href)
            if target == url:
                continue
            self._seen_hrefs.add(href)
            if is_same_site_host(urlparse(target).netloc, host):
                self._linked.add(target)

    def _observe_page(self, url: str, payload: CrawlPayload) -> None:
        if payload.canonical.target and not payload.canonical.is_self:
            self._canonicals.append((url, normalize_site_url(payload.canonical.target)))
        if self._verdicts[url] not in _INDEXABLE:
            return
        if payload.hreflang:
            hrefs = (row[_HREFLANG_URL_COL] for row in payload.hreflang if len(row) > _HREFLANG_URL_COL)
            self._alternates[url] = {normalize_site_url(str(href)) for href in hrefs}
        for groups, value in (
            (self._pages_by_title, payload_meta_value(payload, "title")),
            (self._pages_by_description, payload_meta_value(payload, "description")),
            (self._pages_by_text, payload.content_quality.text_fingerprint),
        ):
            if value:
                groups[" ".join(value.split()).casefold()].append(url)

    def issues(self) -> list[AuditIssue]:
        return [
            *_duplicate_issues(_DUPLICATE_TITLE, self._pages_by_title),
            *_duplicate_issues(_DUPLICATE_DESCRIPTION, self._pages_by_description),
            *_duplicate_issues(_DUPLICATE_TEXT, self._pages_by_text),
            *self._canonical_issues(),
            *self._hreflang_issues(),
            *self._sitemap_issues(),
            *self._orphan_issues(),
        ]

    def _canonical_issues(self) -> Iterable[AuditIssue]:
        for url, target in self._canonicals:
            verdict = self._verdicts.get(target, "")
            if verdict in _INDEXABLE | _UNKNOWN:
                continue
            yield _issue(
                "canonical.target_not_indexable",
                IssueCategory.CANONICAL,
                IssueSeverity.WARNING,
                url,
                f"The canonical points to a page that is not indexable ({verdict}).",
                "Point the canonical to the final, indexable version of the page.",
                [("Canonical", target), ("Its status", verdict)],
            )

    def _hreflang_issues(self) -> Iterable[AuditIssue]:
        """Google ignores an hreflang pair unless both pages reference each other.
        Only alternates that were audited are judged; the others are unknown."""
        for url, alternates in self._alternates.items():
            missing = [target for target in sorted(alternates - {url}) if self._lacks_return_tag(target, url)]
            if not missing:
                continue
            yield _issue(
                "hreflang.return_tag_missing",
                IssueCategory.CANONICAL,
                IssueSeverity.WARNING,
                url,
                f"{len(missing)} hreflang alternate(s) do not link back to this page.",
                "List the same full set of hreflang links on every language version.",
                [("No return link", target) for target in missing],
            )

    def _lacks_return_tag(self, target: str, url: str) -> bool:
        if self._verdicts.get(target, "") in _UNKNOWN:
            return False
        return url not in self._alternates.get(target, set())

    def _sitemap_issues(self) -> Iterable[AuditIssue]:
        for url in self._in_sitemap:
            verdict = self._verdicts[url]
            if verdict in _INDEXABLE | _UNKNOWN:
                continue
            yield _issue(
                "indexability.in_sitemap",
                IssueCategory.INDEXABILITY,
                IssueSeverity.WARNING,
                url,
                f"The sitemap lists this URL, but it is not indexable ({verdict}).",
                "List only final, indexable URLs in the sitemap.",
                [("Status", verdict)],
            )

    def _orphan_issues(self) -> Iterable[AuditIssue]:
        uncrawled = len(self._linked - self._verdicts.keys())
        if uncrawled > len(self._verdicts) * _MAX_UNCRAWLED_SHARE:
            return
        for url in self._in_sitemap:
            if url in self._linked or self._verdicts[url] not in _INDEXABLE:
                continue
            yield _issue(
                "links.orphan_page",
                IssueCategory.LINKS,
                IssueSeverity.INFO,
                url,
                "The page is in the sitemap, but no crawled page links to it.",
                "Link to it from a related page, or remove it if it is obsolete.",
                [("Links from crawled pages", 0)],
            )


def _duplicate_issues(rule: _DuplicateRule, groups: dict[str, list[str]]) -> Iterable[AuditIssue]:
    for pages in groups.values():
        urls = first_of_each_sequence(pages) if rule.paginated_may_share else pages
        if len(urls) < 2:
            continue
        for url in urls:
            others = [other for other in urls[: _SAMPLE_URLS + 1] if other != url][:_SAMPLE_URLS]
            yield _issue(
                rule.issue_id,
                rule.category,
                rule.severity,
                url,
                f"{len(urls) - 1} other page(s) have the same {rule.label}.",
                rule.recommendation,
                [("Same as", other) for other in others],
            )


def _issue(
    issue_id: str,
    category: IssueCategory,
    severity: IssueSeverity,
    url: str,
    reason: str,
    recommendation: str,
    evidence: Iterable[tuple[str, object]],
) -> AuditIssue:
    return AuditIssue(
        issue_id=issue_id,
        category=category,
        severity=severity,
        source=_SOURCE,
        reason=reason,
        recommendation=recommendation,
        evidence=evidence_rows(evidence),
        url=url,
    )


__all__ = ["SiteIssueCollector"]
