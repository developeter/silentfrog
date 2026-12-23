from __future__ import annotations

from collections.abc import Sequence

from qtpy import QtCore
from qtpy.QtCore import Qt

_SIZE_UNITS = {
    "b": 1,
    "kb": 1_024,
    "mb": 1_048_576,
    "gb": 1_073_741_824,
    "kib": 1_024,
    "mib": 1_048_576,
    "gib": 1_073_741_824,
}


def _number(text: str) -> float | None:
    try:
        return float(text.replace(",", "."))
    except ValueError:
        return None


def _sort_key(cell: object) -> tuple[int, float | str]:
    """Numbers and sizes ("1.5 MB") by value, before text in alphabetical order."""
    text = str(cell).strip().lower()
    amount, _, unit = text.partition(" ")
    number = _number(amount if unit in _SIZE_UNITS else text)
    if number is None:
        return (1, text)
    return (0, number * _SIZE_UNITS.get(unit, 1))


class _BaseModel(QtCore.QAbstractTableModel):
    HEADERS: list[str] = []

    def __init__(self, rows: list[list[str]]) -> None:
        super().__init__()
        self._rows = rows

    def rowCount(self, parent: QtCore.QModelIndex = QtCore.QModelIndex()) -> int:  # noqa: N802
        return len(self._rows)

    def columnCount(self, parent: QtCore.QModelIndex = QtCore.QModelIndex()) -> int:  # noqa: N802
        return len(self.HEADERS)

    def data(  # type: ignore[override]
        self,
        index: QtCore.QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ):
        if role == Qt.ItemDataRole.DisplayRole:
            row = self._rows[index.row()]
            return row[index.column()] if index.column() < len(row) else ""
        return None

    def headerData(  # noqa: N802
        self,
        section: int,
        orientation: QtCore.Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ):
        if role == Qt.ItemDataRole.DisplayRole and orientation == QtCore.Qt.Horizontal:
            return self.HEADERS[section]
        return None

    def _reorder(self, order: Sequence[int]) -> None:
        """Apply a row permutation. Models with data parallel to the rows extend this."""
        self._rows = [self._rows[index] for index in order]

    def sort(
        self,
        column: int,
        order: QtCore.Qt.SortOrder = QtCore.Qt.SortOrder.AscendingOrder,
    ) -> None:
        if column < 0:  # Qt's "no sort column": keep the order the rows were built in
            return
        try:
            self.layoutAboutToBeChanged.emit()
            self._reorder(
                sorted(
                    range(len(self._rows)),
                    key=lambda index: _sort_key(self._rows[index][column]),
                    reverse=(order == QtCore.Qt.SortOrder.DescendingOrder),
                )
            )
        finally:
            self.layoutChanged.emit()


class GenericModel(_BaseModel):
    def __init__(
        self,
        headers: list[str],
        rows: list[list[str]],
        header_tooltips: Sequence[str] | None = None,
    ) -> None:
        self.HEADERS = headers  # type: ignore[assignment]
        self._header_tooltips = list(header_tooltips or [])
        super().__init__(rows)

    def headerData(  # noqa: N802
        self,
        section: int,
        orientation: QtCore.Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ):
        if role == Qt.ItemDataRole.ToolTipRole and orientation == QtCore.Qt.Horizontal:
            return self._header_tooltips[section] if section < len(self._header_tooltips) else None
        return super().headerData(section, orientation, role)


__all__ = ["_BaseModel", "GenericModel"]
