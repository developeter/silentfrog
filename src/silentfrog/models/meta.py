from __future__ import annotations

from collections.abc import Sequence

from qtpy import QtCore
from qtpy.QtCore import Qt

from ..meta_table import META_HEADERS, meta_row_statuses, shown_rows, with_expected_rows
from ..theme import status_brushes
from .base import _BaseModel


class MetaModel(_BaseModel):
    HEADERS = META_HEADERS

    def __init__(self, rows: list[list[str]], add_placeholders: bool = True) -> None:
        super().__init__(with_expected_rows(rows) if add_placeholders else [list(row) for row in rows])
        palette = status_brushes()
        self._brushes = {"good": palette.good, "warn": palette.warn, "bad": palette.bad}
        statuses = meta_row_statuses(self._rows)
        self._rows = shown_rows(self._rows, statuses)
        self._statuses = [(status.name, status.content, status.length) for status in statuses]

    def _reorder(self, order: Sequence[int]) -> None:
        super()._reorder(order)
        self._statuses = [self._statuses[index] for index in order]

    def data(  # type: ignore[override]
        self,
        index: QtCore.QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ):
        if role == Qt.ItemDataRole.BackgroundRole:
            return self._brushes.get(self._statuses[index.row()][index.column()])
        return super().data(index, role)
