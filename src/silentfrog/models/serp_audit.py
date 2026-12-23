from __future__ import annotations

from collections.abc import Sequence

from qtpy import QtCore
from qtpy.QtCore import Qt

from ..serp_audit_view import SerpAuditRow
from ..theme import status_brushes
from .base import GenericModel


class SerpAuditModel(GenericModel):
    def __init__(self, rows: Sequence[SerpAuditRow]) -> None:
        super().__init__(["Check", "Result"], [[row.label, row.value] for row in rows])
        palette = status_brushes()
        brushes = {"good": palette.good, "warn": palette.warn, "bad": palette.bad}
        self._row_brushes = [brushes.get(row.status) for row in rows]

    def data(  # type: ignore[override]
        self,
        index: QtCore.QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ):
        if role == Qt.ItemDataRole.BackgroundRole and index.column() == 1:
            return self._row_brushes[index.row()]
        return super().data(index, role)
