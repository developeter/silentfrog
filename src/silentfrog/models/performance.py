from __future__ import annotations

from collections.abc import Sequence

from qtpy import QtCore
from qtpy.QtCore import Qt

from ..perf_metrics import performance_issue_tooltip
from ..theme import StatusBrushPalette, status_brushes
from .base import GenericModel


class PerformanceIssueModel(GenericModel):
    def __init__(self, headers: list[str], rows: list[list[str]], issue_keys: list[str]) -> None:
        super().__init__(headers, rows)
        self._issue_keys = issue_keys
        self._brushes: StatusBrushPalette = status_brushes()

    def data(  # type: ignore[override]
        self,
        index: QtCore.QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ):
        if role == Qt.ItemDataRole.DisplayRole:
            return super().data(index, role)
        if role == Qt.ItemDataRole.ToolTipRole:
            row = index.row()
            if 0 <= row < len(self._issue_keys):
                return performance_issue_tooltip(self._issue_keys[row])
            return None
        if role != Qt.ItemDataRole.BackgroundRole or index.column() != 1:
            return None
        severity = str(self._rows[index.row()][1] or "").strip().lower()
        if severity == "ok":
            return self._brushes.good
        if severity == "warning":
            return self._brushes.warn
        if severity == "critical":
            return self._brushes.bad
        return None

    def _reorder(self, order: Sequence[int]) -> None:
        super()._reorder(order)
        self._issue_keys = [self._issue_keys[index] for index in order]


__all__ = ["PerformanceIssueModel"]
