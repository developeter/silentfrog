from __future__ import annotations

from collections.abc import Sequence

from qtpy import QtCore
from qtpy.QtCore import Qt

from ..image_diagnostics import (
    ACTUAL_HEIGHT_COL,
    ACTUAL_WIDTH_COL,
    ALT_COL,
    CACHE_COL,
    DECLARED_HEIGHT_COL,
    DECLARED_WIDTH_COL,
    DIAGNOSTIC_COL,
    FETCH_PRIORITY_COL,
    FORMAT_HINT_COL,
    IMAGE_HEADERS,
    LOAD_FAILURE_PREFIX,
    LOADING_COL,
    MISSING_ALT_NOTE,
    NEXT_GEN_FORMAT,
    SIZE_COL,
    TYPE_COL,
    normalize_image_row,
    size_in_bytes,
)
from ..theme import StatusBrushPalette, status_brushes
from .base import GenericModel


class ImagesModel(GenericModel):
    def __init__(self, rows: list[list[str]]) -> None:
        normalized: list[list[str]] = []
        for row in rows:
            padded = normalize_image_row(row)
            padded[LOADING_COL] = str(padded[LOADING_COL]).strip().title()
            padded[FETCH_PRIORITY_COL] = str(padded[FETCH_PRIORITY_COL]).strip()
            normalized.append(padded)

        super().__init__(
            IMAGE_HEADERS,
            normalized,
        )
        self._brushes: StatusBrushPalette = status_brushes()
        self._refresh_state()
        self._background_handlers = {
            ALT_COL: self._alt_background,
            SIZE_COL: self._size_background,
            DECLARED_WIDTH_COL: self._declared_dimension_background,
            DECLARED_HEIGHT_COL: self._declared_dimension_background,
            ACTUAL_WIDTH_COL: self._actual_dimension_background,
            ACTUAL_HEIGHT_COL: self._actual_dimension_background,
            CACHE_COL: self._cache_background,
            FETCH_PRIORITY_COL: self._fetch_priority_background,
            FORMAT_HINT_COL: self._format_hint_background,
            DIAGNOSTIC_COL: self._diagnostic_background,
        }

    def _refresh_state(self) -> None:
        self._declared_dimension_rows = {
            idx
            for idx, row in enumerate(self._rows)
            if self._filled(row[DECLARED_WIDTH_COL]) and self._filled(row[DECLARED_HEIGHT_COL])
        }
        self._actual_dimension_rows = {
            idx
            for idx, row in enumerate(self._rows)
            if self._filled(row[ACTUAL_WIDTH_COL]) and self._filled(row[ACTUAL_HEIGHT_COL])
        }

    def _reorder(self, order: Sequence[int]) -> None:
        super()._reorder(order)
        self._refresh_state()

    @staticmethod
    def _filled(value: object) -> bool:
        return bool(str(value).strip())

    def _color_size(self, value: object):
        size = size_in_bytes(value)
        if size < 0:
            return None
        if size > 500 * 1024:
            return self._brushes.bad
        if size > 100 * 1024:
            return self._brushes.warn
        return self._brushes.good

    @staticmethod
    def _priority_status(value: object) -> str:
        text = str(value).strip().lower()
        if not text:
            return "missing"
        if text in {"high", "true"}:
            return "high"
        if text in {"low", "auto", "false", "0", "no"}:
            return "low"
        return "custom"

    def _alt_background(self, row: int, column: int):
        if MISSING_ALT_NOTE in self._rows[row][DIAGNOSTIC_COL]:
            return self._brushes.warn
        return self._brushes.good if self._filled(self._rows[row][column]) else None  # alt="" is decorative

    def _size_background(self, row: int, column: int):
        return self._color_size(self._rows[row][column])

    def _declared_dimension_background(self, row: int, column: int):
        return None if row in self._declared_dimension_rows else self._brushes.warn

    def _actual_dimension_background(self, row: int, column: int):
        return None if row in self._actual_dimension_rows else self._brushes.warn

    def _cache_background(self, row: int, column: int):
        return None if self._filled(self._rows[row][column]) else self._brushes.warn

    def _fetch_priority_background(self, row: int, column: int):
        status = ImagesModel._priority_status(self._rows[row][column])
        return self._brushes.warn if status == "missing" else None

    def _format_hint_background(self, row: int, column: int):
        value = str(self._rows[row][column]).strip()
        if not value:
            return None
        return self._brushes.good if value == NEXT_GEN_FORMAT else self._brushes.warn

    def _diagnostic_background(self, row: int, column: int):
        if self._rows[row][TYPE_COL].startswith(LOAD_FAILURE_PREFIX):
            return self._brushes.bad
        value = str(self._rows[row][column]).strip()
        return self._brushes.good if value == "OK" else self._brushes.warn

    def _background_for(self, row: int, column: int):
        handler = self._background_handlers.get(column)
        return handler(row, column) if handler else None

    def data(  # type: ignore[override]
        self,
        index: QtCore.QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ):
        if role == Qt.ItemDataRole.DisplayRole:
            return super().data(index, role)
        if role == Qt.ItemDataRole.BackgroundRole:
            return self._background_for(index.row(), index.column())
        return None
