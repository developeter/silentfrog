from __future__ import annotations

from collections.abc import Sequence

from qtpy import QtCore
from qtpy.QtCore import Qt

from ..ai_visibility import ai_visibility_check_tooltip
from ..theme import StatusBrushPalette, status_brushes
from .base import GenericModel


class AiVisibilityModel(GenericModel):
    def __init__(
        self,
        headers: list[str],
        rows: list[list[str]],
        check_keys: Sequence[str],
        header_tooltips: Sequence[str] | None = None,
    ) -> None:
        super().__init__(headers, rows, header_tooltips)
        self._check_keys = list(check_keys)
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
            if 0 <= row < len(self._check_keys):
                return ai_visibility_check_tooltip(self._check_keys[row])
            return None
        if role != Qt.ItemDataRole.BackgroundRole or index.column() != 2:
            return None
        status = str(self._rows[index.row()][2] or "").strip().lower()
        if status == "good":
            return self._brushes.good
        if status == "warning":
            return self._brushes.warn
        if status == "critical":
            return self._brushes.bad
        return None

    def _reorder(self, order: Sequence[int]) -> None:
        super()._reorder(order)
        self._check_keys = [self._check_keys[index] for index in order]


__all__ = ["AiVisibilityModel"]
