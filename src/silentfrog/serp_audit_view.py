"""Readable rows for the title audit, shared by the SERP tab and every export."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from .serp_width import TITLE_SLOT

RowStatus = Literal["good", "warn", "bad", ""]


@dataclass(frozen=True)
class SerpAuditRow:
    label: str
    value: str
    status: RowStatus = ""


def _width_row(audit: Mapping[str, Any]) -> SerpAuditRow:
    width = f"{audit.get('px_len') or 0} px"
    if audit.get("px_over") == "Yes":
        return SerpAuditRow("Title width", f"{width}: too wide, results show about {TITLE_SLOT.max_px} px", "warn")
    if audit.get("px_under") == "Yes":
        return SerpAuditRow("Title width", f"{width}: short, there is room for up to {TITLE_SLOT.max_px} px", "warn")
    return SerpAuditRow("Title width", f"{width}: fits in results", "good")


def serp_audit_rows(audit: Mapping[str, Any]) -> list[SerpAuditRow]:
    """Empty when the page was never audited."""
    if not audit.get("char_len"):
        return []
    if audit.get("missing") == "Yes":
        return [SerpAuditRow("Title", "Missing", "bad")]
    return [
        _width_row(audit),
        SerpAuditRow("Title length", f"{audit['char_len']} characters"),
        SerpAuditRow("Same text as the H1", str(audit.get("equals_h1") or "-")),
    ]


__all__ = ["SerpAuditRow", "serp_audit_rows"]
