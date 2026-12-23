"""Optional PyQtGraph charts with a pure-Qt text fallback (v2.0 V19 Stage A).

``pyqtgraph`` is an optional dependency (the ``charts`` extra). It is imported
once, guarded; when it is absent the factory returns a small text-summary widget
so the base install shows the same numbers without the dependency. This module is
the only place that imports pyqtgraph.
"""

from __future__ import annotations

from qtpy import QtCore, QtWidgets

try:
    import pyqtgraph as pg  # pragma: no cover - importable only with the [charts] extra
except Exception:  # the extra is absent in a base install
    pg = None


def charts_available() -> bool:
    """True when the optional pyqtgraph backend is importable."""
    return pg is not None


def bin_scores(scores: list[int], width: int = 20) -> dict[str, int]:
    """Bucket GEO scores (0-100) into fixed-width bands for a bar chart.

    Bands are lower-bound inclusive; the final band absorbs a perfect 100.
    """
    lows = list(range(0, 100, width))
    labels = [f"{low}-{low + width - 1 if low + width < 100 else 100}" for low in lows]
    counts = dict.fromkeys(labels, 0)
    for score in scores:
        clamped = max(0, min(100, score))
        counts[labels[min(len(lows) - 1, clamped // width)]] += 1
    return counts


def axis_ticks(labels: list[str], limit: int = 4) -> list[tuple[int, str]]:
    """``(position, label)`` pairs that fit under a narrow chart: a repeated label
    (several runs on one day) is shown once, then at most ``limit`` are kept,
    always including the first and the last."""
    changes = [(index, label) for index, label in enumerate(labels) if index == 0 or label != labels[index - 1]]
    if len(changes) <= limit:
        return changes
    last = len(changes) - 1
    return [changes[round(step * last / (limit - 1))] for step in range(limit)]


class DistributionChart(QtWidgets.QWidget):
    """A labelled bar chart of ``{category: count}``.

    Concrete subclasses render with pyqtgraph or as plain text; callers depend
    only on :meth:`set_distribution`.
    """

    def set_distribution(self, distribution: dict[str, int]) -> None:
        raise NotImplementedError


class _TextDistribution(DistributionChart):
    """Fallback when pyqtgraph is absent: a titled summary card, so the numbers
    read as an intentional panel rather than stray text."""

    def __init__(self, title: str, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("chartFallbackCard")
        # Translucent border reads on both the dark and light themes without
        # coupling charts.py to the theme palette.
        self.setStyleSheet("#chartFallbackCard { border: 1px solid rgba(127,127,127,0.45); border-radius: 6px; }")
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(4)
        heading = QtWidgets.QLabel(title)
        heading.setStyleSheet("font-weight: 600;")
        self._body = QtWidgets.QLabel("No data yet.")
        self._body.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(heading)
        layout.addWidget(self._body)
        layout.addStretch(1)

    def set_distribution(self, distribution: dict[str, int]) -> None:
        if not distribution:
            self._body.setText("No data yet.")
            return
        self._body.setText("\n".join(f"{label}: {count}" for label, count in distribution.items()))


class _PgDistribution(DistributionChart):  # pragma: no cover - needs the [charts] extra
    """Horizontal bars, so long category names never overlap."""

    def __init__(self, title: str, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._plot = pg.PlotWidget(title=title, background=None)
        self._plot.setMenuEnabled(False)
        self._plot.setMouseEnabled(x=False, y=False)
        self._plot.hideAxis("bottom")
        self._plot.invertY(True)
        layout.addWidget(self._plot)

    def set_distribution(self, distribution: dict[str, int]) -> None:
        self._plot.clear()
        rows = list(range(len(distribution)))
        counts = list(distribution.values())
        self._plot.addItem(pg.BarGraphItem(x0=0, y=rows, width=counts, height=0.6, brush="#2ecc71", pen=None))
        names = [(row, f"{label}: {count}") for row, (label, count) in enumerate(distribution.items())]
        self._plot.getAxis("left").setTicks([names])


def make_distribution_chart(title: str) -> DistributionChart:
    """A bar-chart widget — pyqtgraph when the ``charts`` extra is installed, else
    a plain-text fallback. Both honour :meth:`DistributionChart.set_distribution`."""
    if pg is None:
        return _TextDistribution(title)
    return _PgDistribution(title)  # pragma: no cover - needs the [charts] extra


class SeriesChart(QtWidgets.QWidget):
    """An oldest->newest line series of ``(label, value)`` pairs (e.g. health
    score across crawl runs).

    Concrete subclasses render with pyqtgraph or as plain text; callers depend
    only on :meth:`set_series`.
    """

    def set_series(self, labels: list[str], values: list[int]) -> None:
        raise NotImplementedError


class _TextSeries(SeriesChart):
    """Fallback when pyqtgraph is absent: a titled summary card, mirroring
    ``_TextDistribution`` so both chart kinds read the same without the
    optional backend."""

    def __init__(self, title: str, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("chartFallbackCard")
        self.setStyleSheet("#chartFallbackCard { border: 1px solid rgba(127,127,127,0.45); border-radius: 6px; }")
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(4)
        heading = QtWidgets.QLabel(title)
        heading.setStyleSheet("font-weight: 600;")
        self._body = QtWidgets.QLabel("No data yet.")
        self._body.setWordWrap(True)
        self._body.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(heading)
        layout.addWidget(self._body)
        layout.addStretch(1)

    def set_series(self, labels: list[str], values: list[int]) -> None:
        if not values:
            self._body.setText("No data yet.")
            return
        rows = zip(labels, values, strict=False) if labels else enumerate(values, start=1)
        self._body.setText("\n".join(f"{label}: {value}" for label, value in rows))


class _PgSeries(SeriesChart):  # pragma: no cover - needs the [charts] extra
    """pyqtgraph line chart used when the optional backend is installed."""

    def __init__(self, title: str, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._plot = pg.PlotWidget(title=title, background=None)
        self._plot.setMenuEnabled(False)
        self._plot.setMouseEnabled(x=False, y=False)
        self._plot.setYRange(0, 100)  # every series shown here is a 0-100 score
        layout.addWidget(self._plot)

    def set_series(self, labels: list[str], values: list[int]) -> None:
        self._plot.clear()
        xs = list(range(len(values)))
        self._plot.plot(xs, values, pen="#2ecc71", symbol="o", symbolBrush="#2ecc71")
        self._plot.setXRange(0, max(len(values) - 1, 1), padding=0.12)  # room for the outer labels
        self._plot.getAxis("bottom").setTicks([axis_ticks(labels)])


def make_series_chart(title: str) -> SeriesChart:
    """A line-series widget — pyqtgraph when the ``charts`` extra is installed,
    else a plain-text fallback. Both honour :meth:`SeriesChart.set_series`."""
    if pg is None:
        return _TextSeries(title)
    return _PgSeries(title)  # pragma: no cover - needs the [charts] extra


__all__ = [
    "DistributionChart",
    "SeriesChart",
    "axis_ticks",
    "bin_scores",
    "charts_available",
    "make_distribution_chart",
    "make_series_chart",
]
