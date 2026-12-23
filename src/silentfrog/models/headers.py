from __future__ import annotations

from collections.abc import Sequence

from qtpy import QtCore
from qtpy.QtCore import Qt

from ..heading_outline import skipped_level_rows
from ..theme import StatusBrushPalette, status_brushes
from .base import _BaseModel


class HeaderModel(_BaseModel):
    HEADERS = ["Tag", "Text"]

    def __init__(self, rows: list[list[str]]) -> None:
        super().__init__(rows)
        self._brushes: StatusBrushPalette = status_brushes()
        self._h1_count = sum(1 for row in rows if row and str(row[0]).strip().lower() == "h1")
        skipped = skipped_level_rows(rows)
        self._skips_level = [index in skipped for index in range(len(rows))]

    def _reorder(self, order: Sequence[int]) -> None:
        super()._reorder(order)
        self._skips_level = [self._skips_level[index] for index in order]

    def data(  # type: ignore[override]
        self,
        index: QtCore.QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ):
        if role != Qt.ItemDataRole.BackgroundRole:
            return super().data(index, role)
        tag, text = self._rows[index.row()][:2]
        if not str(text).strip():
            return self._brushes.bad
        if self._skips_level[index.row()] and index.column() == 0:
            return self._brushes.warn
        if str(tag).strip().lower() == "h1":
            return self._brushes.good if self._h1_count == 1 else self._brushes.warn
        return None
