"""Prioritized hints engine (v3 G1).

Screaming Frog and Ahrefs list raw checks; Sitebulb leads with *hints* — one
row per issue type, ranked by how much it matters, saying what to fix first
and how many pages it touches. Silentfrog already produces rich per-URL
``AuditIssue`` records (severity + why + how-to-fix + evidence); this module
is the thin, pure aggregation that turns that stream into a ranked hint list.

A ``Hint`` groups every issue sharing an ``issue_id`` into a single finding
with a prevalence count and a priority score, so a site crawl surfaces
"Missing meta description — 142 pages — fix first" instead of 142 rows.

Pure + deterministic: no I/O, no Qt. The GUI recap and the LLM export both
render the same ranking.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .issue_model import AuditIssue, IssueCategory, IssueSeverity, severity_rank
from .issue_titles import issue_title

_SAMPLE_URL_CAP = 5


@dataclass(frozen=True, slots=True)
class Hint:
    issue_id: str
    category: IssueCategory
    severity: IssueSeverity
    title: str
    recommendation: str
    affected_urls: int
    sample_urls: tuple[str, ...]
    # What was found on the page, when only one is affected and the title does
    # not already say it. Empty for a group: the wording differs page by page.
    detail: str = ""

    def headline(self, total_items: int = 0) -> str:
        """One-line summary, e.g. 'Missing meta description — 142 pages'."""
        if self.affected_urls <= 1:
            return self.title
        scope = f"{self.affected_urls} pages"
        if total_items > 1:
            scope = f"{self.affected_urls} of {total_items} pages"
        return f"{self.title} — {scope}"


def build_hints(issues: Iterable[AuditIssue]) -> list[Hint]:
    """Aggregate issues by ``issue_id`` into priority-ranked hints.

    Ordering: highest severity first; within a severity, defects before AI/GEO
    heuristics (which fire on nearly every page and would bury a broken link);
    then most-affected, then issue_id for a stable tie-break. Within a group the strongest severity seen wins (a check
    that is critical on one page and warning on another ranks as critical)."""
    grouped: dict[str, list[AuditIssue]] = {}
    for issue in issues:
        grouped.setdefault(issue.issue_id, []).append(issue)
    hints = [_hint_from_group(issue_id, group) for issue_id, group in grouped.items()]
    hints.sort(key=_rank)
    return hints


def _rank(hint: Hint) -> tuple[int, bool, int, str]:
    is_heuristic = hint.category == IssueCategory.AI_GEO
    return severity_rank(hint.severity), is_heuristic, -hint.affected_urls, hint.issue_id


def _hint_from_group(issue_id: str, group: Sequence[AuditIssue]) -> Hint:
    severity = min((issue.severity for issue in group), key=severity_rank)
    representative = next(issue for issue in group if issue.severity == severity)
    urls = _ordered_unique(issue.url for issue in group if issue.url)
    # A page-scoped single audit has no url; treat it as one affected item.
    affected = len(urls) if urls else 1
    title = issue_title(issue_id, representative.reason)
    detail = representative.reason if affected == 1 else ""
    return Hint(
        issue_id=issue_id,
        category=representative.category,
        severity=severity,
        title=title,
        recommendation=representative.recommendation,
        affected_urls=affected,
        sample_urls=tuple(urls[:_SAMPLE_URL_CAP]),
        detail="" if detail.rstrip(".") == title else detail,
    )


def _ordered_unique(urls: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for url in urls:
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


__all__ = ["Hint", "build_hints"]
