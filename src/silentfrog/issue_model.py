"""The finding every audit surface shares: ``AuditIssue`` and its vocabulary."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

# Evidence lands in one spreadsheet cell; past this many rows it is unreadable.
_MAX_EVIDENCE = 25


class IssueSeverity(str, Enum):
    CRITICAL = "critical"
    WARNING = "warning"
    INFO = "info"


class IssueCategory(str, Enum):
    INDEXABILITY = "indexability"
    META = "meta"
    CONTENT = "content"
    CANONICAL = "canonical"
    LINKS = "links"
    IMAGES = "images"
    STRUCTURED_DATA = "structured_data"
    PERFORMANCE = "performance"
    AI_GEO = "ai_geo"
    LOGS = "logs"
    CRAWL = "crawl"
    ACCESSIBILITY = "accessibility"


@dataclass(frozen=True, slots=True)
class IssueEvidence:
    label: str
    value: str

    def to_dict(self) -> dict[str, str]:
        return {"label": self.label, "value": self.value}


@dataclass(frozen=True, slots=True)
class AuditIssue:
    issue_id: str
    category: IssueCategory
    severity: IssueSeverity
    source: str
    reason: str
    recommendation: str
    evidence: tuple[IssueEvidence, ...]
    url: str = ""
    scope: str = "page"
    confidence: str = "high"

    def key(self) -> tuple[str, str, str]:
        return self.issue_id, self.url, self.scope

    def to_dict(self) -> dict[str, object]:
        """JSON-native serialization for CLI/export surfaces (M6 log issues)."""
        return {
            "issue_id": self.issue_id,
            "category": self.category.value,
            "severity": self.severity.value,
            "source": self.source,
            "reason": self.reason,
            "recommendation": self.recommendation,
            "evidence": [item.to_dict() for item in self.evidence],
            "url": self.url,
            "scope": self.scope,
            "confidence": self.confidence,
        }


def severity_rank(severity: IssueSeverity) -> int:
    return {
        IssueSeverity.CRITICAL: 0,
        IssueSeverity.WARNING: 1,
        IssueSeverity.INFO: 2,
    }[severity]


def severity_color_role(severity: IssueSeverity) -> str:
    return {
        IssueSeverity.CRITICAL: "bad",
        IssueSeverity.WARNING: "warn",
        IssueSeverity.INFO: "info",
    }[severity]


class ScorableIssue(Protocol):
    @property
    def url(self) -> str: ...
    @property
    def severity(self) -> IssueSeverity: ...
    @property
    def category(self) -> IssueCategory: ...


_HEALTH_PENALTY = {
    IssueSeverity.CRITICAL: 40,
    IssueSeverity.WARNING: 5,
    IssueSeverity.INFO: 1,
}


def points_lost_by_url(issues: Iterable[ScorableIssue]) -> dict[str, int]:
    """What each page's issues cost: 40 per critical, 5 per warning, 1 per notice.

    AI/GEO findings are heuristics and always cost 1, or they would flatten
    every site's score."""
    lost: dict[str, int] = defaultdict(int)
    for issue in issues:
        lost[issue.url] += 1 if issue.category == IssueCategory.AI_GEO else _HEALTH_PENALTY[issue.severity]
    return dict(lost)


def health_score(issues: Iterable[ScorableIssue], page_count: int) -> float:
    """0-100, higher is better: the average over all pages, where a page starts
    at 100 and loses the points of its issues. An average, so crawls of
    different sizes compare."""
    lost = points_lost_by_url(issues)
    pages = max(page_count, len(lost))
    if not pages:
        return 0.0
    return round(100 - sum(min(points, 100) for points in lost.values()) / pages, 1)


def evidence_rows(rows: Iterable[tuple[str, object]]) -> tuple[IssueEvidence, ...]:
    evidence = [IssueEvidence(str(label), str(value)) for label, value in rows]
    hidden = len(evidence) - _MAX_EVIDENCE
    if hidden <= 0:
        return tuple(evidence)
    return (*evidence[:_MAX_EVIDENCE], IssueEvidence("Not shown", f"{hidden} more"))


__all__ = [
    "AuditIssue",
    "IssueCategory",
    "IssueEvidence",
    "IssueSeverity",
    "evidence_rows",
    "health_score",
    "points_lost_by_url",
    "severity_color_role",
    "severity_rank",
]
