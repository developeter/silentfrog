from __future__ import annotations

import csv
import logging
import threading
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from time import monotonic
from typing import Any
from urllib.parse import urlparse

from qtpy import QtCore, QtGui, QtWidgets

from .audit_issues import AuditIssue, issues_for_payload, issues_for_site_report
from .audit_recap import AuditRecapWidget
from .charts import bin_scores, make_distribution_chart
from .crawl_diff import diff_reports, diff_to_markdown
from .crawl_history import CrawlHistoryStore, format_history_status, save_report_and_diff
from .crawl_mode import CrawlMode
from .crawl_options import (
    AuditProfile,
    CrawlOptions,
    active_checks_tooltip,
    auto_suggest_profile,
    crawl_settings_summary,
)
from .crawl_prefs import load_opt_in_options, load_site_profile, save_opt_in_options, save_site_profile
from .crawl_run_repository import (
    CrawlRowQuery,
    CrawlRunRef,
    SqliteCrawlRunRepository,
    open_report_repository,
    read_graph_inputs,
    stream_report_results,
)
from .crawl_store import new_crawl_db_path
from .crawl_types import CrawlPayload
from .exporters import (
    export_crawl_for_llm,
    export_llms_txt,
    export_site_crawl_html,
    export_site_crawl_report,
    export_sitemap_xml,
    write_llm_export,
)
from .redirect_mapping import PageRef, RedirectMap, build_redirect_map, select_migration_candidates
from .settings_dialog import CrawlSettingsDialog
from .site_crawl_history_gui import CrawlHistoryDialog
from .site_crawl_types import (
    DEFAULT_SITE_CRAWL_LIMIT,
    SITE_CRAWL_TABLE_HEADERS,
    SITE_CRAWL_TABLE_TOOLTIPS,
    SiteCrawlConfig,
    SiteCrawlReport,
    SiteCrawlResult,
    SpiderConfig,
)
from .tab_buckets import RECAP_SOURCE_TABS, TabEntry, build_bucketed_tabs
from .tabs import (
    AccessibilityTab,
    AiVisibilityTab,
    BotMatrixTab,
    CanonicalTab,
    ContentQualityTab,
    HeadersTab,
    HreflangTab,
    ImagesTab,
    IndexabilityTab,
    KeywordsTab,
    LinksTab,
    MetaTab,
    PerformanceTab,
    RedirectTab,
    RobotsTab,
    SchemaTab,
    SerpTab,
    SocialTab,
    TechExtractionTab,
)
from .theme import current_theme, left_align_tab_bar, status_brushes, window_icon
from .window_fit import fit_window_to_screen
from .workers import run_image_analysis, run_site_crawl

logger = logging.getLogger(__name__)

_SETUP_PAGE = 0
_RESULTS_PAGE = 1


# v2.0 PR-10: when a crawl is store-backed the results table is driven straight
# from SQLite, one bounded page at a time, so the GUI never materialises all rows.
_PAGE_SIZE = 100
_MAX_CACHED_PAGES = 8  # ~800 rows resident at most, regardless of crawl size
# Live-streaming in-memory rows are capped to a rolling window so an in-progress
# store-backed crawl also stays flat; the full run is shown SQL-paged on finish.
_LIVE_ROW_WINDOW = 5000
# item 6: cap nodes fed to the O(n^2) force-directed layout so a large crawl's
# Link graph stays responsive (sampled to the most-central nodes).
_GRAPH_NODE_CAP = 500
# v3 G5: cap how many VECTORED pages the Topic map collects before it stops
# streaming, so a crawl with the flag on never decompresses every payload of
# a huge site looking for more.
_CLUSTER_MAX_VECTORS = 2000
# The zero-vector case (topic embeddings off — the default) must stay bounded
# too: whenever the crawl-wide flag was on, vectors appear from the first
# measured pages, so scanning a few thousand payloads is enough to prove there
# are none without decompressing a 100k-row store on the GUI thread.
_CLUSTER_MAX_SCANNED = 5000
# v3 G13: cap how many rows the redirect-mapping stream reads from EACH side
# (previous crawl, current crawl) before it stops. Same bounded-scan lesson as
# the Topic map above — this must never decompress every payload of a huge
# store on the GUI thread just to prove there is nothing left to map.
_REDIRECT_MAP_MAX_SCANNED = 5000
# v3: how many crawl databases the rolling prune keeps on disk for "View past
# scans" (newest first, the window's live/previous stores always excluded).
_STORED_CRAWL_RETENTION = 10
# Display column -> sortable SQL (lightweight) column. Columns absent here derive
# from the payload and keep crawl order (sorting them would load every payload).
_SORT_COLUMN_BY_INDEX = {
    0: "url",
    1: "http_status",
    2: "indexability",
    3: "geo_score",
    4: "title",
    13: "issue_summary",
}


_FULL_EXPORT_NOTE = (
    "Always exports the full crawl — the search/status/indexability filters above only "
    "narrow what's shown on screen, not what's exported."
)


_ANY_STATUS = "All statuses"
_ANY_VERDICT = "All indexability"


def _sql_filter_value(value: str) -> str:
    """SQL side of a combo choice: the "All ..." entries mean no filter."""
    return "" if value in (_ANY_STATUS, _ANY_VERDICT) else value


class _CrawlTableBase(QtCore.QAbstractTableModel):
    """Shared columns + status colouring for the two results models (PR-10): an
    in-memory model for store-less/live crawls and a SQL-paged model for
    store-backed runs. Subclasses provide ``rowCount`` and ``_result_for_row``."""

    def __init__(self, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        dark = current_theme() == "dark"
        brushes = status_brushes(dark)
        self._bad = brushes.bad
        self._warn = brushes.warn
        color = "#f8f9fa" if dark else "#202124"
        self._highlight_foreground = QtGui.QBrush(QtGui.QColor(color))

    def columnCount(self, parent: QtCore.QModelIndex = QtCore.QModelIndex()) -> int:
        return 0 if parent.isValid() else len(SITE_CRAWL_TABLE_HEADERS)

    def data(self, index: QtCore.QModelIndex, role: int = QtCore.Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        result = self._result_for_row(index.row())
        if result is None:
            return None
        if role in (QtCore.Qt.ItemDataRole.DisplayRole, QtCore.Qt.ItemDataRole.EditRole):
            return result.table_row()[index.column()]
        if role == QtCore.Qt.ItemDataRole.UserRole:
            return result
        if role == QtCore.Qt.ItemDataRole.BackgroundRole:
            return self._background(result)
        if role == QtCore.Qt.ItemDataRole.ForegroundRole:
            return self._foreground(result)
        return None

    def headerData(
        self, section: int, orientation: QtCore.Qt.Orientation, role: int = QtCore.Qt.ItemDataRole.DisplayRole
    ):
        if orientation != QtCore.Qt.Orientation.Horizontal:
            return None
        if role == QtCore.Qt.ItemDataRole.DisplayRole:
            return SITE_CRAWL_TABLE_HEADERS[section]
        if role == QtCore.Qt.ItemDataRole.ToolTipRole:
            return SITE_CRAWL_TABLE_TOOLTIPS[section]
        return None

    def _result_for_row(self, row: int) -> SiteCrawlResult | None:
        raise NotImplementedError

    def _background(self, result: SiteCrawlResult):
        if _is_error_status(result.status):
            return self._bad
        if _is_warning_result(result):
            return self._warn
        return None

    def _foreground(self, result: SiteCrawlResult):
        if self._background(result) is not None:
            return self._highlight_foreground
        return None


class SiteCrawlTableModel(_CrawlTableBase):
    """In-memory model for store-less crawls (tests + bounded small programmatic
    runs) and for the live row stream. ``max_rows`` caps the live stream to a
    rolling window so an in-progress crawl never materialises all rows."""

    def __init__(self, parent: QtCore.QObject | None = None, max_rows: int = 0) -> None:
        super().__init__(parent)
        self._rows: list[SiteCrawlResult] = []
        self._max_rows = max_rows

    def rowCount(self, parent: QtCore.QModelIndex = QtCore.QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def _result_for_row(self, row: int) -> SiteCrawlResult | None:
        return self._rows[row] if 0 <= row < len(self._rows) else None

    def clear(self) -> None:
        self.beginResetModel()
        self._rows = []
        self.endResetModel()

    def add_result(self, result: SiteCrawlResult) -> None:
        if self._max_rows and len(self._rows) >= self._max_rows:
            self.beginRemoveRows(QtCore.QModelIndex(), 0, 0)
            self._rows.pop(0)  # drop the oldest row so the window stays bounded
            self.endRemoveRows()
        row = len(self._rows)
        self.beginInsertRows(QtCore.QModelIndex(), row, row)
        self._rows.append(result)
        self.endInsertRows()

    def set_results(self, results: list[SiteCrawlResult]) -> None:
        self.beginResetModel()
        self._rows = list(results)
        self.endResetModel()

    def result_at(self, row: int) -> SiteCrawlResult | None:
        return self._result_for_row(row)

    def update_payload(self, row: int, payload: CrawlPayload) -> None:
        if not 0 <= row < len(self._rows):
            return
        self._rows[row] = replace(self._rows[row], payload=payload)
        left = self.index(row, 0)
        right = self.index(row, self.columnCount() - 1)
        self.dataChanged.emit(left, right, [QtCore.Qt.ItemDataRole.UserRole])

    def results(self) -> list[SiteCrawlResult]:
        return list(self._rows)


class StoredCrawlTableModel(_CrawlTableBase):
    """SQL-paged model for store-backed runs (PR-10, H2). Rows are read from the
    run's SQLite store one bounded page at a time and sorted/filtered in SQL, so
    the GUI holds at most a few pages no matter how large the crawl is. Its own
    read connection is owned by the thread that builds it (the GUI thread)."""

    def __init__(self, run_ref: CrawlRunRef, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._repo = SqliteCrawlRunRepository(run_ref.db_path, run_ref.run_id)
        self._query = CrawlRowQuery()
        self._pages: OrderedDict[int, list[SiteCrawlResult]] = OrderedDict()
        self._row_count = self._repo.filtered_count(self._query)

    def rowCount(self, parent: QtCore.QModelIndex = QtCore.QModelIndex()) -> int:
        return 0 if parent.isValid() else self._row_count

    def _result_for_row(self, row: int) -> SiteCrawlResult | None:
        if not 0 <= row < self._row_count:
            return None
        page_index = row // _PAGE_SIZE
        page = self._pages.get(page_index) or self._load_page(page_index)
        offset = row - page_index * _PAGE_SIZE
        return page[offset] if offset < len(page) else None

    def _load_page(self, page_index: int) -> list[SiteCrawlResult]:
        page = self._repo.page_results(self._query, page_index * _PAGE_SIZE, _PAGE_SIZE)
        self._pages[page_index] = page
        self._pages.move_to_end(page_index)
        while len(self._pages) > _MAX_CACHED_PAGES:
            self._pages.popitem(last=False)  # evict the least-recently-used page
        return page

    def result_at(self, row: int) -> SiteCrawlResult | None:
        return self._result_for_row(row)

    def update_payload(self, row: int, payload: CrawlPayload) -> None:
        result = self._result_for_row(row)
        if result is None:
            return
        page = self._pages.get(row // _PAGE_SIZE)
        if page is None:
            return
        page[row - (row // _PAGE_SIZE) * _PAGE_SIZE] = replace(result, payload=payload)
        left = self.index(row, 0)
        right = self.index(row, self.columnCount() - 1)
        self.dataChanged.emit(left, right, [QtCore.Qt.ItemDataRole.UserRole])

    def set_search(self, text: str) -> None:
        self._apply_query(replace(self._query, search=text.strip()))

    def set_status(self, value: str) -> None:
        self._apply_query(replace(self._query, status=_sql_filter_value(value)))

    def set_indexability(self, value: str) -> None:
        self._apply_query(replace(self._query, indexability=_sql_filter_value(value)))

    def sort(self, column: int, order: QtCore.Qt.SortOrder = QtCore.Qt.SortOrder.AscendingOrder) -> None:
        descending = order == QtCore.Qt.SortOrder.DescendingOrder
        self._apply_query(replace(self._query, sort=_SORT_COLUMN_BY_INDEX.get(column, ""), descending=descending))

    def refresh(self) -> None:
        """Re-read the count and drop the page cache — used after the crawl's
        final flush so newly persisted rows become visible."""
        self._apply_query(self._query)

    def _apply_query(self, query: CrawlRowQuery) -> None:
        self.beginResetModel()
        self._query = query
        self._pages.clear()
        self._row_count = self._repo.filtered_count(query)
        self.endResetModel()

    def close(self) -> None:
        self._repo.close()


class SiteCrawlFilterProxy(QtCore.QSortFilterProxyModel):
    def __init__(self, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._search = ""
        self._status = _ANY_STATUS
        self._indexability = _ANY_VERDICT
        self._filter_revision = 0

    def set_search(self, text: str) -> None:
        self._set_filter_value("_search", text.strip().lower())

    def set_status(self, value: str) -> None:
        self._set_filter_value("_status", value)

    def set_indexability(self, value: str) -> None:
        self._set_filter_value("_indexability", value)

    def filterAcceptsRow(self, source_row: int, source_parent: QtCore.QModelIndex) -> bool:
        source = self.sourceModel()
        index = source.index(source_row, 0, source_parent)
        result = index.data(QtCore.Qt.ItemDataRole.UserRole)
        if not isinstance(result, SiteCrawlResult):
            return False
        return self._matches_search(result) and self._matches_status(result) and self._matches_indexability(result)

    def _matches_search(self, result: SiteCrawlResult) -> bool:
        if not self._search:
            return True
        haystack = f"{result.url} {result.title}".lower()
        return self._search in haystack

    def _matches_status(self, result: SiteCrawlResult) -> bool:
        return self._status == _ANY_STATUS or result.status == self._status

    def _matches_indexability(self, result: SiteCrawlResult) -> bool:
        return self._indexability == _ANY_VERDICT or result.indexability == self._indexability

    def _set_filter_value(self, attribute: str, value: str) -> None:
        if getattr(self, attribute) == value:
            return
        setattr(self, attribute, value)
        self._refresh_filter()

    def _refresh_filter(self) -> None:
        self._filter_revision += 1
        self.setFilterFixedString(str(self._filter_revision))


class _CrawlSignalBridge(QtCore.QObject):
    """Carries workers.run_site_crawl's three callbacks back to the GUI thread.

    A crawl runs on a plain daemon thread whose callbacks used to emit
    SiteCrawlWindow's *own* signals. Once the window is really destroyed
    (WA_DeleteOnClose, gui.py:_spawn_child) that emit fails on the signal's
    source object no matter who is connected, so a late callback raised in the
    worker thread. One of these is created per crawl instead, parentless -- so
    destroying the window cannot cascade into it -- and kept alive by the
    worker's own closures. The window connects its slots to it and drops them
    on close, leaving a late emit to land on a signal with no receivers.
    """

    progress = QtCore.Signal(dict)
    report = QtCore.Signal(object)
    error = QtCore.Signal(str)


class SiteCrawlWindow(QtWidgets.QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Silentfrog - Site Crawl")
        self.setWindowIcon(window_icon())
        # H4: site crawls default to STANDARD (gated). Single-page audits stay DEEP.
        self._crawl_options = self._initial_crawl_options()
        # What the current/last-opened run was configured with (results page label,
        # stored in history). "" until a run starts or a saved scan is opened.
        self._run_settings_summary = ""
        self._active_cancel: threading.Event | None = None
        # Tracks "a background crawl thread is genuinely in flight", independent
        # of the UI-only _set_running toggle that _open_stored_run also calls
        # (history race: opening a saved scan must not hide Stop / re-enable
        # Start while a real crawl thread is still running and uncancelled).
        self._crawl_active: bool = False
        self._latest_report: SiteCrawlReport | None = None
        # v2.0 V8: previous crawl kept so "Compare with previous" can diff the
        # current run against it. PR-10: the previous run's on-disk store is
        # retained (only the run before it is discarded) so the diff can stream
        # both runs' rows through their CrawlRunRefs.
        self._previous_report: SiteCrawlReport | None = None
        # v2.0 V3.2: streaming store for the live crawl (payloads on disk,
        # loaded on demand for the detail dialog so RAM stays flat at ~1M).
        self._crawl_store_path: str = ""
        self._previous_store_path: str = ""
        self._crawl_run_id: str = ""
        # v2.0 PR-10: when the displayed run is store-backed, the table is driven
        # by this SQL-paged model instead of the in-memory model + proxy.
        self._stored_model: StoredCrawlTableModel | None = None
        self._discovered_total = 0
        self._completed_count = 0
        self._crawl_started_at: float | None = None
        self._eta_timer = QtCore.QTimer(self)
        self._eta_timer.setInterval(1000)
        self._detail_windows: list[QtWidgets.QDialog] = []
        # Per-crawl carrier for the worker thread's callbacks (see
        # _CrawlSignalBridge); None whenever no crawl's signals are attached.
        self._crawl_bridge: _CrawlSignalBridge | None = None
        self._history_store = CrawlHistoryStore()
        self._build_ui()
        self._apply_tooltips()
        self._connect_signals()
        self._apply_initial_state()

    def _build_ui(self) -> None:
        layout = QtWidgets.QVBoxLayout(self)
        self.stack = QtWidgets.QStackedWidget()
        self.setup_page = self._build_setup_page()
        self.results_page = self._build_results_page()
        self.stack.addWidget(self.setup_page)
        self.stack.addWidget(self.results_page)
        layout.addWidget(self.stack)
        fit_window_to_screen(self, 1100, 700)

    def _build_setup_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.addLayout(self._build_source_form())
        layout.addLayout(self._build_setup_actions())
        layout.addStretch()
        return page

    def _build_results_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        layout.addLayout(self._build_status_row())
        # Separate tabs: stacked in one column, recap and charts left the page
        # table no visible rows on a laptop screen.
        self._overview_tab = self._build_overview_tab()
        self._pages_tab = self._build_pages_tab()
        self.results_tabs = QtWidgets.QTabWidget()
        self.results_tabs.addTab(self._overview_tab, "Overview")
        self.results_tabs.addTab(self._pages_tab, "Pages")
        layout.addWidget(self.results_tabs, 1)
        layout.addLayout(self._build_result_actions())
        layout.addWidget(self._build_progress())
        return page

    def _build_overview_tab(self) -> QtWidgets.QWidget:
        tab = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tab)
        self.recap_widget = AuditRecapWidget("Site Crawl recap")
        self.recap_widget.issueActivated.connect(self._focus_recap_issue)
        layout.addWidget(self.recap_widget, 1)
        layout.addWidget(self._build_charts_strip())
        layout.addWidget(self._build_history_label())
        return tab

    def _build_pages_tab(self) -> QtWidgets.QWidget:
        tab = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tab)
        layout.addLayout(self._build_filter_row())
        layout.addWidget(self._build_table(), 1)
        return tab

    def _build_status_row(self) -> QtWidgets.QHBoxLayout:
        row = QtWidgets.QHBoxLayout()
        self.lbl_discovery = QtWidgets.QLabel("Ready")
        self.lbl_discovery.setWordWrap(True)
        self.lbl_eta = QtWidgets.QLabel("ETA: -")
        self.lbl_eta.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.lbl_discovery, 1)
        row.addWidget(self.lbl_eta)
        return row

    @staticmethod
    def _initial_crawl_options() -> CrawlOptions:
        """Defaults overlaid with the persisted opt-in ticks and profile; nothing
        stored (or a corrupt store) is exactly the STANDARD, gentle default."""
        base = CrawlOptions.from_ui(gentle_mode=True, max_parallel=2, profile=AuditProfile.STANDARD)
        loaded = load_opt_in_options(base)
        return replace(loaded, profile=load_site_profile(base.profile))

    def _build_history_label(self) -> QtWidgets.QWidget:
        box = QtWidgets.QWidget()
        column = QtWidgets.QVBoxLayout(box)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(2)
        column.addWidget(self._build_run_settings_label())
        column.addWidget(self._build_history_text_label())
        return box

    def _build_run_settings_label(self) -> QtWidgets.QLabel:
        self.lbl_run_settings = QtWidgets.QLabel("Settings: -")
        self.lbl_run_settings.setWordWrap(True)
        self.lbl_run_settings.setToolTip("The crawl settings (profile and ticked checks) this run used.")
        return self.lbl_run_settings

    def _build_history_text_label(self) -> QtWidgets.QLabel:
        self.lbl_history = QtWidgets.QLabel("History: no completed crawl yet.")
        self.lbl_history.setWordWrap(True)
        self.lbl_history.setToolTip("Local crawl history diff against the previous run for the same host.")
        return self.lbl_history

    def _build_charts_strip(self) -> QtWidgets.QWidget:
        # V19-A3: crawl-level distribution charts fed by read-only repository
        # aggregates (no payloads). pyqtgraph is optional; absent, charts.py
        # renders the same numbers as text.
        strip = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(strip)
        row.setContentsMargins(0, 0, 0, 0)
        self._status_chart = make_distribution_chart("HTTP status")
        self._indexability_chart = make_distribution_chart("Indexability")
        self._score_chart = make_distribution_chart("GEO score")
        for chart in (self._status_chart, self._indexability_chart, self._score_chart):
            row.addWidget(chart)
        strip.setFixedHeight(170)
        # V19-A3 (6a): stay hidden until a completed crawl populates the charts, so
        # the empty "No data yet." boxes never sit on screen during discovery.
        strip.setVisible(False)
        self._charts_strip = strip
        return strip

    def _update_charts(self, report: SiteCrawlReport) -> None:
        if not report.has_rows:
            # No audited rows means no distribution to chart, but the status
            # dropdown must still stop offering the previous run's statuses,
            # so sync it with an empty distribution ("All" only).
            self._sync_status_filter_items({})
            return
        with open_report_repository(report) as repo:
            distribution = repo.status_distribution()
            self._status_chart.set_distribution(distribution)
            self._indexability_chart.set_distribution(repo.indexability_distribution())
            self._score_chart.set_distribution(bin_scores(repo.score_values()))
        self._sync_status_filter_items(distribution)
        self._charts_strip.setVisible(True)

    def _sync_status_filter_items(self, distribution: dict[str, int]) -> None:
        """The dropdown used to offer a fixed curated list of statuses that
        was never exhaustive of what the crawler can emit, with no other way
        to isolate an unlisted one. Rebuild it from what this run's data
        actually contains instead -- both a live crawl (_handle_report) and a
        history reopen (_open_stored_run) reach here via _update_charts,
        including a run that produced no rows at all (empty ``distribution``,
        so "All" is the only choice left) -- keeping "All" first and the
        current selection if it is still one of the choices."""
        current = self.status_filter.currentText()
        choices = [_ANY_STATUS, *sorted(distribution)]
        resolved = current if current in choices else _ANY_STATUS
        self.status_filter.blockSignals(True)
        self.status_filter.clear()
        self.status_filter.addItems(choices)
        self.status_filter.setCurrentText(resolved)
        self.status_filter.blockSignals(False)
        self._status_filter_choices = set(choices)
        # blockSignals suppressed currentTextChanged, so the already-bound
        # model/proxy (bound before this runs) never heard the resolved
        # value -- apply it explicitly to keep the visible selection and the
        # actual filter in sync.
        self._on_status_changed(resolved)

    def _build_source_form(self) -> QtWidgets.QFormLayout:
        form = QtWidgets.QFormLayout()
        # macOS Qt 6.11 defaults a QFormLayout's FieldGrowthPolicy to
        # `FieldsStayAtSizeHint`, which renders our QLineEdit / QPlainTextEdit
        # rows at their preferred (small) width centred in the window. Force
        # the fields to fill the available row width across all platforms.
        form.setFieldGrowthPolicy(QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QtWidgets.QFormLayout.RowWrapPolicy.DontWrapRows)
        self.base_url = QtWidgets.QLineEdit()
        self.base_url.setPlaceholderText("https://www.example.com")
        self.sitemap_url = QtWidgets.QLineEdit()
        self.sitemap_url.setPlaceholderText("Optional: auto-detected from robots.txt and common sitemap paths")
        self.include_text = QtWidgets.QPlainTextEdit()
        self.exclude_text = QtWidgets.QPlainTextEdit()
        self.url_list = QtWidgets.QPlainTextEdit()
        for field in (self.include_text, self.exclude_text):
            field.setMaximumHeight(58)
        self.url_list.setMaximumHeight(90)
        self.limit_spin = QtWidgets.QSpinBox()
        # v2.0 V3: store-backed, so the cap is far higher than the old 10k.
        self.limit_spin.setRange(1, 1_000_000)
        self.limit_spin.setValue(DEFAULT_SITE_CRAWL_LIMIT)
        self._build_spider_controls()
        form.addRow("Base URL", self.base_url)
        form.addRow("Sitemap URL", self.sitemap_url)
        form.addRow("Include prefixes", self.include_text)
        form.addRow("Exclude patterns", self.exclude_text)
        form.addRow("URL list", self.url_list)
        form.addRow("Crawl mode", self.crawl_mode_combo)
        form.addRow("Max depth", self.depth_spin)
        form.addRow("Max URLs", self.limit_spin)
        form.addRow("Delay between pages (ms)", self.politeness_spin)
        form.addRow("", self.respect_robots_check)
        form.addRow("", self.follow_subdomains_check)
        return form

    def _build_spider_controls(self) -> None:
        # v2.0 V3 — drive the hybrid spider from the GUI.
        self.crawl_mode_combo = QtWidgets.QComboBox()
        # Store the mode's string value (or None for Auto) — Qt coerces a
        # str-subclass enum on retrieval, so we round-trip via CrawlMode.
        modes: list[tuple[str, str | None]] = [
            ("Auto (recommended)", None),
            ("Hybrid: sitemap + spider", CrawlMode.HYBRID.value),
            ("Spider: follow links", CrawlMode.SPIDER.value),
            ("Sitemap only", CrawlMode.SITEMAP.value),
            ("URL list only", CrawlMode.LIST.value),
        ]
        for label, mode in modes:
            self.crawl_mode_combo.addItem(label, mode)
        self.crawl_mode_combo.setToolTip(
            "Auto picks Hybrid when you give only a base URL (crawl the whole site by "
            "following links), LIST for an explicit URL list, SITEMAP for a sitemap."
        )
        self.depth_spin = QtWidgets.QSpinBox()
        self.depth_spin.setRange(0, 50)
        self.depth_spin.setValue(10)
        self.politeness_spin = QtWidgets.QSpinBox()
        self.politeness_spin.setRange(0, 5000)
        self.politeness_spin.setSingleStep(50)
        self.politeness_spin.setValue(200)
        self.respect_robots_check = QtWidgets.QCheckBox("Respect robots.txt disallow rules")
        self.respect_robots_check.setChecked(True)
        self.follow_subdomains_check = QtWidgets.QCheckBox("Follow subdomains")
        self.follow_subdomains_check.setChecked(False)

    def _build_filter_row(self) -> QtWidgets.QHBoxLayout:
        row = QtWidgets.QHBoxLayout()
        self.search_edit = QtWidgets.QLineEdit()
        self.search_edit.setPlaceholderText("Filter URL or title")
        self.status_filter = QtWidgets.QComboBox()
        statuses = [_ANY_STATUS, "200", "301", "302", "403", "404", "429", "error", "skipped"]
        self.status_filter.addItems(statuses)
        # Mirrors the combo's items so _offer_status_filter_item can reject an
        # already-listed status in O(1) per crawled row (see below).
        self._status_filter_choices: set[str] = set(statuses)
        self.indexability_filter = QtWidgets.QComboBox()
        self.indexability_filter.addItems(
            [
                _ANY_VERDICT,
                "Indexable",
                "Indexable with warnings",
                "Not indexable",
                "Noindex",
                "Blocked by robots.txt",
                "Redirected",
                "Canonicalized elsewhere",
                "Failed",
                "Skipped",
            ]
        )
        row.addWidget(self.search_edit, 1)
        row.addWidget(self.status_filter)
        row.addWidget(self.indexability_filter)
        return row

    def _build_table(self) -> QtWidgets.QTableView:
        self.model = SiteCrawlTableModel(self, max_rows=_LIVE_ROW_WINDOW)
        self.proxy = SiteCrawlFilterProxy(self)
        self.proxy.setSourceModel(self.model)
        self.proxy.setSortCaseSensitivity(QtCore.Qt.CaseSensitivity.CaseInsensitive)
        self.table = QtWidgets.QTableView()
        self.table.setModel(self.proxy)
        self.table.horizontalHeader().setSortIndicator(-1, QtCore.Qt.SortOrder.AscendingOrder)  # crawl order
        self.table.setSortingEnabled(True)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self._configure_table_header()
        self.table.doubleClicked.connect(self._open_result_detail)
        self.table.setToolTip(
            "Double-click a row for the full per-page audit (AI/GEO, accessibility, tech stack, extraction...)."
        )
        return self.table

    def _configure_table_header(self) -> None:
        header = self.table.horizontalHeader()
        header.setStretchLastSection(True)
        for name, width in _TABLE_COLUMN_WIDTHS.items():
            self.table.setColumnWidth(SITE_CRAWL_TABLE_HEADERS.index(name), width)

    def _build_setup_actions(self) -> QtWidgets.QHBoxLayout:
        row = QtWidgets.QHBoxLayout()
        self.btn_start = QtWidgets.QPushButton("Start crawl")
        self.btn_settings = QtWidgets.QPushButton("Crawl settings...")
        self.btn_history_setup = QtWidgets.QPushButton("View past scans")
        self.lbl_speed = QtWidgets.QLabel()
        # The active-checks line can be long; clip it (full list in the tooltip)
        # instead of forcing the window wider.
        self.lbl_speed.setMinimumWidth(0)
        row.addWidget(self.btn_start)
        row.addWidget(self.btn_settings)
        row.addWidget(self.btn_history_setup)
        row.addWidget(self.lbl_speed)
        row.addStretch()
        return row

    def _build_result_actions(self) -> QtWidgets.QHBoxLayout:
        row = QtWidgets.QHBoxLayout()
        self.btn_stop = QtWidgets.QPushButton("Stop")
        self.btn_history = QtWidgets.QPushButton("View past scans")
        self.btn_new_crawl = QtWidgets.QPushButton("New crawl")
        row.addWidget(self.btn_stop)
        row.addWidget(_menu_button("Export", self._build_export_menu()))
        row.addWidget(_menu_button("Explore", self._build_explore_menu()))
        row.addWidget(self.btn_history)
        row.addWidget(self.btn_new_crawl)
        row.addStretch()
        return row

    def _build_export_menu(self) -> QtWidgets.QMenu:
        menu = QtWidgets.QMenu(self)
        self.act_export = _add_action(
            menu,
            "Export Excel",
            f"Export the current Site Crawl results to an Excel workbook. {_FULL_EXPORT_NOTE}",
        )
        self.act_html_report = _add_action(
            menu,
            "Export HTML report",
            "Write a single self-contained HTML file — executive summary, prioritised "
            "actions, GEO Score distribution, worst pages, and health trend — ready to "
            f"email a client or print to PDF. {_FULL_EXPORT_NOTE}",
        )
        self.act_export_ai = _add_action(
            menu,
            "Export for AI analysis",
            "Write a Markdown + JSON bundle you can paste into a Claude chat for a "
            f"prioritised fix list. {_FULL_EXPORT_NOTE}",
        )
        menu.addSeparator()
        self.act_sitemap = _add_action(
            menu,
            "Generate sitemap.xml",
            "Write an XML sitemap of the indexable pages this crawl found, leaving out "
            f"redirects, errors, noindex and canonicalised URLs. {_FULL_EXPORT_NOTE}",
        )
        self.act_llms_txt = _add_action(
            menu,
            "Generate llms.txt",
            "Propose an llms.txt (llmstxt.org shape) from this crawl: a title, a summary, and "
            "H2 sections of links to the indexable pages that were actually crawled. Review "
            f"before publishing — this is a starting draft, not a validated policy file. {_FULL_EXPORT_NOTE}",
        )
        return menu

    def _build_explore_menu(self) -> QtWidgets.QMenu:
        menu = QtWidgets.QMenu(self)
        self.act_diff = _add_action(
            menu,
            "Compare with previous",
            "Diff this crawl against the previous one in this session: new / removed URLs, "
            "status changes, and GEO Score regressions / improvements.",
        )
        self.act_redirect_map = _add_action(
            menu,
            "Map redirects",
            "Site migration helper: suggest old→new URL redirects by matching pages that vanished "
            "or went 404/410 since the previous crawl against this crawl's indexable pages (topic-"
            "embedding similarity when both sides have one, text match otherwise). Feeds the "
            "Redirect checker via a CSV export.",
        )
        menu.addSeparator()
        self.act_graph = _add_action(
            menu,
            "Link graph",
            "Visualise the crawl tree: nodes coloured by GEO Score, edges from the page that "
            "first linked to each URL. Orphan pages (reached via sitemap, not internal links) "
            "are listed.",
        )
        self.act_cluster_map = _add_action(
            menu,
            "Topic map",
            "Visualise pages as a content-cluster scatter: dots are pages, colour is topic cluster, "
            'position comes from their stored topic-embedding vectors. Needs the opt-in "Topic '
            'embeddings (local model)" crawl setting (silentfrog[embeddings]).',
        )
        return menu

    def _build_progress(self) -> QtWidgets.QProgressBar:
        self.progress = QtWidgets.QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFormat("Ready")
        self.progress.setMinimumHeight(32)
        self.progress.setStyleSheet(_progress_stylesheet())
        return self.progress

    def _connect_signals(self) -> None:
        self.btn_start.clicked.connect(self._start_crawl)
        self.btn_stop.clicked.connect(self._stop_crawl)
        self.act_export.triggered.connect(self._export_excel)
        self.act_html_report.triggered.connect(self._export_html_report)
        self.act_export_ai.triggered.connect(self._export_ai)
        self.act_llms_txt.triggered.connect(self._export_llms_txt)
        self.act_sitemap.triggered.connect(self._export_sitemap)
        self.act_diff.triggered.connect(self._show_diff)
        self.act_redirect_map.triggered.connect(self._show_redirect_map)
        self.act_graph.triggered.connect(self._show_graph)
        self.act_cluster_map.triggered.connect(self._show_cluster_map)
        self.btn_new_crawl.clicked.connect(self._show_setup)
        self.btn_history.clicked.connect(self._open_history_browser)
        self.btn_history_setup.clicked.connect(self._open_history_browser)
        self.btn_settings.clicked.connect(self._open_crawl_settings)
        self.limit_spin.valueChanged.connect(self._update_speed_label)  # reflect H4 auto-suggest live
        self.search_edit.textChanged.connect(self._on_search_changed)
        self.status_filter.currentTextChanged.connect(self._on_status_changed)
        self.indexability_filter.currentTextChanged.connect(self._on_indexability_changed)
        self._eta_timer.timeout.connect(self._update_eta_label)

    def _apply_initial_state(self) -> None:
        self.stack.setCurrentIndex(_SETUP_PAGE)
        self.btn_stop.setEnabled(False)
        self.btn_stop.setVisible(False)
        self.act_export.setEnabled(False)
        self.act_html_report.setEnabled(False)
        self.act_export_ai.setEnabled(False)
        self.act_llms_txt.setEnabled(False)
        self.act_sitemap.setEnabled(False)
        self.act_diff.setEnabled(False)
        self.act_redirect_map.setEnabled(False)
        self.act_graph.setEnabled(False)
        self.act_cluster_map.setEnabled(False)
        self.btn_new_crawl.setEnabled(False)
        self.recap_widget.reset("Start a crawl to build the site action recap.")
        self.lbl_history.setText("History: no completed crawl yet.")
        self._reset_eta_tracking()
        self._update_speed_label()

    def _apply_tooltips(self) -> None:
        self.base_url.setToolTip("Site root or branch URL used as the crawl scope.")
        self.sitemap_url.setToolTip(
            "Optional. Leave empty to detect sitemaps from robots.txt and common sitemap paths."
        )
        self.include_text.setPlaceholderText("Optional, one per line: /blog/")
        self.exclude_text.setPlaceholderText("Optional, one per line: /cart/ or ?sort=")
        self.url_list.setPlaceholderText("Optional: crawl exactly these URLs, one per line")
        self.include_text.setToolTip("Optional path prefixes to include, one per line. Example: /design/")
        self.exclude_text.setToolTip("Optional URL fragments or path prefixes to exclude, one per line.")
        self.url_list.setToolTip("Optional explicit URLs to crawl, one per line. This bypasses sitemap discovery.")
        self.limit_spin.setToolTip("Maximum number of URLs Silentfrog will crawl in this run.")
        self.btn_start.setToolTip("Start crawling with the current setup and switch to the results screen.")
        self.btn_settings.setToolTip("Open crawl speed, headers, cookies, and robots settings.")
        self.btn_history_setup.setToolTip("Open saved local Site Crawl runs and compare past scans.")
        self.btn_stop.setToolTip("Request cancellation. Active requests finish before the crawl fully stops.")
        self.btn_history.setToolTip("Open saved local Site Crawl runs and compare past scans.")
        self.btn_new_crawl.setToolTip("Return to setup for another Site Crawl run.")

    def _active_filter_target(self):
        """Filtering/search drives the SQL model when store-backed, else the
        in-memory proxy. Both expose ``set_search``/``set_status``/
        ``set_indexability``."""
        return self._stored_model if self._stored_model is not None else self.proxy

    def _on_search_changed(self, text: str) -> None:
        self._active_filter_target().set_search(text)

    def _on_status_changed(self, value: str) -> None:
        self._active_filter_target().set_status(value)

    def _on_indexability_changed(self, value: str) -> None:
        self._active_filter_target().set_indexability(value)

    def _bind_stored_model(self, run_ref: CrawlRunRef) -> None:
        """Swap the table to a SQL-paged model bound to ``run_ref`` and free the
        live in-memory rows (PR-10). Current filter selections carry over."""
        self._teardown_stored_model()
        self.model.clear()
        self._stored_model = StoredCrawlTableModel(run_ref, self)
        self.table.setModel(self._stored_model)
        self._stored_model.set_status(self.status_filter.currentText())
        self._stored_model.set_indexability(self.indexability_filter.currentText())
        self._stored_model.set_search(self.search_edit.text())

    def _teardown_stored_model(self) -> None:
        if self._stored_model is None:
            return
        self.table.setModel(self.proxy)  # back to the in-memory live model
        self._stored_model.close()
        self._stored_model = None

    def _roll_store_generation(self) -> None:
        """v3 retention: stores are KEPT on disk so 'View past scans' can reopen
        them with full per-page data; a rolling prune caps total disk use.
        (Pre-v3 this unlinked everything but the previous run — that made the
        SQLite store invisible value the moment the window closed.)"""
        self._previous_store_path = self._crawl_store_path
        self._crawl_store_path = str(new_crawl_db_path())
        self._prune_stored_crawls()

    def _prune_stored_crawls(self, keep: int = _STORED_CRAWL_RETENTION) -> None:
        """Keep the ``keep`` newest crawl databases; unlink the rest (best
        effort). The window's own live/previous stores are never pruned. A
        history entry whose DB was pruned simply greys out its Open button."""
        live = {self._crawl_store_path, self._previous_store_path}
        try:
            candidates = sorted(
                (p for p in Path(self._crawl_store_path).parent.glob("crawl_*.db") if str(p) not in live),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
        except OSError:
            return
        for stale in candidates[max(0, keep) :]:
            self._discard_store(str(stale))

    def _discard_store(self, path: str) -> None:
        """Best-effort unlink of a crawl store and its WAL/SHM siblings."""
        if not path:
            return
        for suffix in ("", "-wal", "-shm"):
            try:
                Path(path + suffix).unlink(missing_ok=True)
            except OSError:
                pass

    def _start_crawl(self) -> None:
        if self._crawl_active:
            return
        config = self._config_from_ui()
        if not self._valid_config(config):
            return
        self.model.clear()
        if self._latest_report is not None:
            self._previous_report = self._latest_report
        self._latest_report = None
        self.recap_widget.reset("Crawl in progress. The recap updates when results are complete.")
        self._charts_strip.setVisible(False)  # re-hide until this run's charts populate
        self.btn_stop.setToolTip("Request cancellation. Active requests finish before the crawl fully stops.")
        self.lbl_history.setText("History: waiting for completed crawl...")
        self._run_settings_summary = crawl_settings_summary(config.crawl_options)
        self.lbl_run_settings.setText(f"Settings: {self._run_settings_summary}")
        self._reset_eta_tracking()
        self._show_results()
        self.results_tabs.setCurrentWidget(self._pages_tab)  # rows arrive live; the recap comes at the end
        self.lbl_discovery.setText("Discovering URLs from sitemap sources...")
        self.lbl_eta.setText("ETA: waiting for URL discovery")
        self.progress.setValue(0)
        self.progress.setFormat("Discovering URLs...")
        self._set_running(True)
        self._crawl_active = True
        self._teardown_stored_model()
        self._roll_store_generation()
        self._crawl_run_id = ""
        bridge = self._attach_crawl_bridge()
        _, self._active_cancel = run_site_crawl(
            config,
            timeout=15,
            on_progress=lambda event: bridge.progress.emit(event),
            on_success=lambda report: bridge.report.emit(report),
            on_error=lambda error: bridge.error.emit(error),
            store_path=self._crawl_store_path,
        )

    def _attach_crawl_bridge(self) -> _CrawlSignalBridge:
        """Fresh bridge for one crawl, wired to this window's slots.

        Detaching first means a finished run's bridge can never deliver a
        stray late callback into the run that replaced it."""
        self._detach_crawl_signals()
        bridge = _CrawlSignalBridge()
        bridge.progress.connect(self._handle_progress)
        bridge.report.connect(self._handle_report)
        bridge.error.connect(self._show_error)
        self._crawl_bridge = bridge
        return bridge

    def _config_from_ui(self) -> SiteCrawlConfig:
        return SiteCrawlConfig.from_text(
            base_url=self.base_url.text(),
            sitemap_url=self.sitemap_url.text(),
            include_text=self.include_text.toPlainText(),
            exclude_text=self.exclude_text.toPlainText(),
            url_list_text=self.url_list.toPlainText(),
            limit=self.limit_spin.value(),
            crawl_options=self._effective_options(),
            spider=self._spider_from_ui(),
        )

    def _effective_options(self) -> CrawlOptions:
        """Apply the H4 auto-suggestion: a large crawl left on the STANDARD
        default downgrades to LIGHTWEIGHT; an explicit choice is honoured."""
        profile = auto_suggest_profile(self.limit_spin.value(), self._crawl_options.profile)
        if profile is self._crawl_options.profile:
            return self._crawl_options
        return replace(self._crawl_options, profile=profile)

    def _spider_from_ui(self) -> SpiderConfig:
        raw = self.crawl_mode_combo.currentData()
        mode = self._auto_mode_from_ui() if raw is None else CrawlMode.from_value(raw)
        return SpiderConfig(
            mode=mode,
            max_depth=self.depth_spin.value(),
            max_urls=self.limit_spin.value(),
            respect_robots=self.respect_robots_check.isChecked(),
            politeness_delay_ms=self.politeness_spin.value(),
            follow_subdomains=self.follow_subdomains_check.isChecked(),
        )

    def _auto_mode_from_ui(self) -> CrawlMode:
        if self.url_list.toPlainText().strip():
            return CrawlMode.LIST
        if self.sitemap_url.text().strip():
            return CrawlMode.SITEMAP
        return CrawlMode.HYBRID

    def _valid_config(self, config: SiteCrawlConfig) -> bool:
        parsed = urlparse(config.base_url)
        if parsed.scheme in {"http", "https"} and parsed.netloc:
            return True
        QtWidgets.QMessageBox.warning(self, "Missing URL", "Enter a valid base URL.")
        return False

    def _stop_crawl(self) -> None:
        if self._active_cancel:
            self._active_cancel.set()
        self.lbl_discovery.setText("Stopping after active requests finish...")
        self.lbl_eta.setText("ETA: stopping...")
        self.progress.setFormat("Stopping after active requests finish...")
        self.btn_stop.setEnabled(False)

    def _handle_progress(self, event: dict[str, Any]) -> None:
        if event.get("event") == "discovered":
            total = int(event.get("total", 0))
            self._discovered_total = total
            self._crawl_started_at = monotonic()
            self.lbl_discovery.setText(f"Found {total} URLs to crawl.")
            self.progress.setFormat(f"Found {total} URLs")
            self.progress.setValue(0)
            self._update_eta_label()
            return
        if event.get("event") == "finalizing":
            self._enter_finalizing()
            return
        if event.get("event") == "row":
            self._append_progress_row(event)

    def _append_progress_row(self, event: dict[str, Any]) -> None:
        result = event.get("result")
        if isinstance(result, SiteCrawlResult):
            self.model.add_result(result)
            self._offer_status_filter_item(result.status)
        total = max(1, self._discovered_total or self.limit_spin.value())
        completed = min(total, int(event.get("completed", self.model.rowCount())))
        self._completed_count = completed
        if self._crawl_started_at is None:
            self._crawl_started_at = monotonic()
        self.progress.setValue(int((completed / total) * 100))
        # item 5: do NOT enter finalizing from completed>=total — for a spider/hybrid
        # crawl `total` is only the seed count (never bumped as links are discovered),
        # so `completed` reaches it mid-crawl and would finalize + disable Stop early.
        # The worker's explicit 'finalizing' event drives that state instead.
        self.progress.setFormat(f"Crawled {completed} of {total} URLs")
        self._update_eta_label()

    def _offer_status_filter_item(self, status: str) -> None:
        """Keep the status dropdown usable *during* a crawl.

        _sync_status_filter_items only runs once the report lands (or a stored
        run is reopened), and _start_crawl clears the table, so until then the
        dropdown could not isolate a status already visible in the live rows.
        Append each unseen status as its row arrives: one set lookup per row,
        never a rebuild, so a 1M-row crawl pays nothing measurable. "All" stays
        at index 0 and the current selection is untouched (appending to a
        non-empty combo leaves currentIndex alone, so no currentTextChanged
        fires and the proxy filter stays in sync). The completion-time
        _sync_status_filter_items remains the authoritative rebuild -- it
        replaces this best-effort list with exactly what the run contains."""
        if not status or status in self._status_filter_choices:
            return
        self._status_filter_choices.add(status)
        self.status_filter.addItem(status)

    def _enter_finalizing(self) -> None:
        """item 5: between the last fetched page and the final report the worker
        flushes the store and builds summaries. Show that phase clearly instead of
        a stale 'finishing...' ETA, and stop offering a Stop that cannot apply."""
        message = "Finalizing crawl: writing results and computing summaries…"
        self.progress.setFormat(message)
        self.lbl_discovery.setText(message)
        self.lbl_eta.setText("ETA: finalizing…")
        self.btn_stop.setEnabled(False)
        self.btn_stop.setToolTip("Finalizing — the crawl has finished fetching and cannot be stopped now.")

    def _handle_report(self, report: SiteCrawlReport) -> None:
        self._latest_report = report
        self._crawl_run_id = report.run_ref.run_id if report.run_ref is not None else ""
        self._discovered_total = report.discovered_count
        self._completed_count = report.crawled_count + report.skipped_count
        # PR-10: a store-backed run drives the table from SQLite, one bounded page
        # at a time (the live in-memory rows are dropped). A store-less report
        # (small crawls + tests set the report directly) syncs its inline results
        # into the in-memory model.
        if report.run_ref is not None:
            self._bind_stored_model(report.run_ref)
        elif report.results:
            self.model.set_results(list(report.results))
        self._set_running(False)
        self._crawl_active = False
        self._update_recap_from_report(report)
        self._update_charts(report)
        self._update_history_from_report(report)
        self.results_tabs.setCurrentWidget(self._overview_tab)
        summary = self._report_summary(report)
        self.lbl_discovery.setText(summary if not report.warning else f"{summary}. {report.warning}")
        self.lbl_eta.setText("ETA: complete")
        self.progress.setFormat("Done")
        self.progress.setValue(100)

    def _report_summary(self, report: SiteCrawlReport) -> str:
        return (
            f"Found {report.discovered_count} URLs. "
            f"Done: {report.crawled_count} crawled, "
            f"{report.failed_count} failed, {report.skipped_count} skipped"
        )

    def _set_running(self, running: bool) -> None:
        self.btn_start.setEnabled(not running)
        self.btn_settings.setEnabled(not running)
        self.btn_stop.setVisible(running)
        self.btn_stop.setEnabled(running)
        # "Are there results" comes from the report's summary counts (H2), so it
        # holds whether the report is store-backed or carries inline results.
        has_results = bool(self._latest_report and self._latest_report.has_rows)
        self.act_export.setEnabled(False if running else has_results)
        self.act_html_report.setEnabled(False if running else has_results)
        self.act_export_ai.setEnabled(False if running else has_results)
        self.act_llms_txt.setEnabled(False if running else has_results)
        self.act_sitemap.setEnabled(False if running else has_results)
        self.act_diff.setEnabled(False if running else (has_results and self._previous_report is not None))
        self.act_redirect_map.setEnabled(False if running else (has_results and self._previous_report is not None))
        self.act_graph.setEnabled(False if running else (has_results and bool(self._crawl_store_path)))
        self.act_cluster_map.setEnabled(False if running else (has_results and bool(self._crawl_store_path)))
        self.btn_new_crawl.setEnabled(not running)
        if running:
            self._eta_timer.start()
        else:
            self._eta_timer.stop()

    def _show_error(self, message: str) -> None:
        self._set_running(False)
        self._crawl_active = False
        self.lbl_discovery.setText("Site crawl failed.")
        self.lbl_eta.setText("ETA: failed")
        QtWidgets.QMessageBox.warning(self, "Site crawl failed", message)

    def _show_results(self) -> None:
        self.stack.setCurrentIndex(_RESULTS_PAGE)

    def _show_setup(self) -> None:
        self.stack.setCurrentIndex(_SETUP_PAGE)

    def _update_recap_from_report(self, report: SiteCrawlReport) -> None:
        try:
            issues = issues_for_site_report(report)
        except Exception as exc:  # recap must never abort crawl completion (_handle_report)
            logger.warning("recap build failed for run %s: %s", self._crawl_run_id, exc)
            issues = []
        self.recap_widget.update_issues(
            issues,
            item_count=max(1, report.discovered_count),
            item_label="crawl",
        )

    def _update_history_from_report(self, report: SiteCrawlReport) -> None:
        try:
            run, diff = save_report_and_diff(self._history_store, report, settings_summary=self._run_settings_summary)
        except Exception as exc:  # noqa: BLE001
            self.lbl_history.setText(f"History: unavailable ({exc})")
            return
        self.lbl_history.setText(format_history_status(run, diff))

    def _focus_recap_issue(self, issue: AuditIssue) -> None:
        if not issue.url:
            return
        if self.status_filter.currentText() != _ANY_STATUS:
            self.status_filter.setCurrentText(_ANY_STATUS)
        if self.indexability_filter.currentText() != _ANY_VERDICT:
            self.indexability_filter.setCurrentText(_ANY_VERDICT)
        self.search_edit.setText(issue.url)
        self.results_tabs.setCurrentWidget(self._pages_tab)
        self._select_result_url(issue.url)

    def _select_result_url(self, url: str) -> None:
        view_model = self.table.model()
        for row in range(view_model.rowCount()):
            index = view_model.index(row, 0)
            if index.data() == url:
                self.table.selectRow(row)
                self.table.scrollTo(index)
                return

    def _open_crawl_settings(self) -> None:
        dialog = CrawlSettingsDialog(self._crawl_options, self, show_profile=True)
        if dialog.exec() == QtWidgets.QDialog.Accepted:
            self._crawl_options = dialog.options()
            save_opt_in_options(self._crawl_options)
            save_site_profile(self._crawl_options.profile)
            self._update_speed_label()

    def _open_history_browser(self) -> None:
        dialog = CrawlHistoryDialog(self._history_store, self)
        dialog.openRunRequested.connect(self._open_stored_run)
        dialog.exec()

    def _open_stored_run(self, history_run: Any) -> None:
        """v3: reopen a saved scan from history — SQL-paged results table plus
        full per-page detail dialogs, all read from the stored SQLite run."""
        if self._crawl_active:
            QtWidgets.QMessageBox.warning(self, "Crawl running", "Stop the current crawl before opening a saved scan.")
            return
        run_ref = CrawlRunRef(db_path=history_run.db_path, run_id=history_run.store_run_id)
        report = SiteCrawlReport.from_run(
            run_ref,
            discovered_count=history_run.discovered_count,
            crawled_count=history_run.crawled_count,
            skipped_count=history_run.skipped_count,
            failed_count=history_run.failed_count,
            base_url=history_run.base_url,
        )
        self._previous_report = self._latest_report
        self._latest_report = report
        # Adopt the opened run as the window's current store so the link graph
        # and detail loaders read it; retention (not unlinking) makes this safe.
        self._crawl_store_path = history_run.db_path
        self._crawl_run_id = history_run.store_run_id
        self._bind_stored_model(run_ref)
        self._show_results()
        self._set_running(False)
        issues = [issue.to_audit_issue() for issue in history_run.issues]
        self.recap_widget.update_issues(issues, item_count=max(1, history_run.discovered_count), item_label="crawl")
        self._update_charts(report)
        summary = self._report_summary(report)
        self.lbl_discovery.setText(f"{summary} (opened from history: {history_run.created_at})")
        self.lbl_history.setText(f"History: viewing saved scan {history_run.run_id}")
        self._run_settings_summary = history_run.settings_summary
        shown = history_run.settings_summary or "not recorded for this saved scan"
        self.lbl_run_settings.setText(f"Settings: {shown}")
        self.lbl_eta.setText("ETA: -")
        self.progress.setFormat("Loaded from history")
        self.progress.setValue(100)

    def _update_speed_label(self) -> None:
        effective = self._effective_options()
        self.lbl_speed.setText(crawl_settings_summary(effective))
        self.lbl_speed.setToolTip(active_checks_tooltip(effective))

    def _reset_eta_tracking(self) -> None:
        self._discovered_total = 0
        self._completed_count = 0
        self._crawl_started_at = None
        if hasattr(self, "lbl_eta"):
            self.lbl_eta.setText("ETA: -")

    def _update_eta_label(self) -> None:
        if self._completed_count <= 0:
            self.lbl_eta.setText(_eta_waiting_text(self._discovered_total))
            return
        total = max(self._discovered_total, self._completed_count)
        remaining = max(0, total - self._completed_count)
        if remaining <= 0:
            self.lbl_eta.setText("ETA: finishing...")
            return
        elapsed = max(0.1, monotonic() - (self._crawl_started_at or monotonic()))
        seconds = int(round((elapsed / self._completed_count) * remaining))
        self.lbl_eta.setText(f"ETA: {_format_duration(seconds)} remaining")

    def _open_result_detail(self, index: QtCore.QModelIndex) -> None:
        # The store-backed model is shown directly (its index is the source row);
        # the in-memory model is shown behind a filter proxy that must be mapped.
        model = self._stored_model if self._stored_model is not None else self.model
        source_row = index.row() if self._stored_model is not None else self.proxy.mapToSource(index).row()
        result = model.result_at(source_row)
        if result is None:
            return
        payload = result.payload or self._load_payload_for_detail(result.url)
        if payload is None:
            return
        base_url = result.final_url or result.url
        dialog = SiteCrawlDetailDialog(
            payload,
            base_url,
            on_payload_updated=lambda updated, row=source_row: model.update_payload(row, updated),
            parent=self,
            options=self._effective_options(),
        )
        self._detail_windows.append(dialog)
        dialog.show()

    def _open_node_detail(self, url: str) -> None:
        """item 1: open the page-detail dialog for a clicked link-graph node, reusing
        the run-bound payload loader the results-table double-click uses. A graph node
        has no backing model row, so payload edits (image analysis) are read-through
        only. Mirrors _open_result_detail's silent return when the payload cannot load."""
        payload = self._load_payload_for_detail(url)
        if payload is None:
            return
        dialog = SiteCrawlDetailDialog(payload, url, parent=self, options=self._effective_options())
        self._detail_windows.append(dialog)
        dialog.show()

    def _show_graph(self) -> None:
        from .link_graph import GraphInput, build_link_graph
        from .link_graph.graph_view import LinkGraphView

        rows = self._graph_inputs_from_store()
        if not rows:
            QtWidgets.QMessageBox.information(self, "No graph data", "No crawl data to graph yet.")
            return
        root = self._latest_report.base_url if self._latest_report else ""
        # item 6: cap nodes + show a wait cursor — the force-directed layout is
        # O(n^2), so a large crawl is sampled to the most-central nodes and the
        # build runs behind a busy cursor instead of silently freezing the UI.
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
        try:
            graph = build_link_graph([GraphInput(*r) for r in rows], root_url=root, max_nodes=_GRAPH_NODE_CAP)
            view = LinkGraphView()
            view.set_graph(graph)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        dialog = self._build_graph_dialog(graph, view, len(rows))
        self._detail_windows.append(dialog)
        dialog.show()

    def _build_graph_dialog(self, graph: Any, view: Any, total: int) -> QtWidgets.QDialog:
        view.node_clicked.connect(self._open_node_detail)  # item 1: clicking a node opens its page detail
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Link graph — crawl tree")
        layout = QtWidgets.QVBoxLayout(dialog)
        layout.addWidget(_graph_caption(graph, total))
        banner = _graph_orphan_banner(graph, total)
        if banner is not None:
            layout.addWidget(banner)
        layout.addWidget(view, 1)
        layout.addWidget(_graph_legend())
        layout.addLayout(_graph_controls(view, dialog))
        fit_window_to_screen(dialog, 900, 680)
        return dialog

    def _graph_inputs_from_store(self) -> list[tuple[str, str, int]]:
        if not self._crawl_store_path or not self._crawl_run_id:
            return []
        return read_graph_inputs(self._crawl_store_path, self._crawl_run_id)

    def _show_cluster_map(self) -> None:
        from .content_clusters import build_cluster_map
        from .link_graph.cluster_view import ClusterMapView

        items = self._cluster_inputs_from_report()
        if not items:
            QtWidgets.QMessageBox.information(self, "No topic vectors", _NO_VECTORS_MESSAGE)
            return
        # Clustering (KMeans/PCA) runs synchronously on the GUI thread; a busy
        # cursor covers it the same way the Link graph's O(n^2) layout does.
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
        try:
            cluster_map = build_cluster_map(items)
            view = ClusterMapView()
            view.set_cluster_map(cluster_map)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        if not cluster_map.measured:
            QtWidgets.QMessageBox.information(self, "Topic map unavailable", cluster_map.reason)
            return
        dialog = self._build_cluster_dialog(cluster_map, view)
        self._detail_windows.append(dialog)
        dialog.show()

    def _build_cluster_dialog(self, cluster_map: Any, view: Any) -> QtWidgets.QDialog:
        view.node_clicked.connect(self._open_node_detail)  # clicking a dot opens its page, like the link graph
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Topic map — content clusters")
        layout = QtWidgets.QVBoxLayout(dialog)
        layout.addWidget(_cluster_caption(cluster_map))
        layout.addWidget(view, 1)
        layout.addWidget(_cluster_legend())
        layout.addLayout(_graph_controls(view, dialog))  # Fit all / Reset zoom / Close — view-agnostic
        fit_window_to_screen(dialog, 900, 680)
        return dialog

    def _cluster_inputs_from_report(self) -> list[tuple[str, str, tuple[float, ...]]]:
        """(url, title, vector) for every page with a stored topic-embedding
        vector, read through the same run-bound repository the charts use."""
        if self._latest_report is None:
            return []
        try:
            return self._stream_cluster_inputs()
        except Exception:
            return []

    def _stream_cluster_inputs(self) -> list[tuple[str, str, tuple[float, ...]]]:
        collected: list[tuple[str, str, tuple[float, ...]]] = []
        scanned = 0
        with open_report_repository(self._latest_report) as repo:
            for result in repo.stream_results():
                scanned += 1
                vector = _topic_vector(result.payload)
                if vector:
                    collected.append((result.url, result.title, vector))
                if len(collected) >= _CLUSTER_MAX_VECTORS or scanned >= _CLUSTER_MAX_SCANNED:
                    break
        return collected

    def _show_diff(self) -> None:
        if self._latest_report is None or self._previous_report is None:
            return
        diff = diff_reports(self._previous_report, self._latest_report)
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Crawl comparison — previous vs current")
        layout = QtWidgets.QVBoxLayout(dialog)
        view = QtWidgets.QPlainTextEdit()
        view.setReadOnly(True)
        view.setPlainText(diff_to_markdown(diff))
        layout.addWidget(view)
        close = QtWidgets.QPushButton("Close")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        fit_window_to_screen(dialog, 720, 560)
        self._detail_windows.append(dialog)
        dialog.show()

    def _show_redirect_map(self) -> None:
        """v3 G13: suggest old→new redirects for a site migration by matching
        pages that vanished or went 404/410 since the previous crawl against
        this crawl's live, indexable pages."""
        if self._latest_report is None or self._previous_report is None:
            return
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
        try:
            previous_pages = self._redirect_map_pages_from_report(self._previous_report)
            current_pages = self._redirect_map_pages_from_report(self._latest_report)
            old_candidates, new_candidates = select_migration_candidates(previous_pages, current_pages)
            redirect_map = build_redirect_map(old_candidates, new_candidates)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        if not redirect_map.measured:
            QtWidgets.QMessageBox.information(self, "Redirect map unavailable", redirect_map.reason)
            return
        dialog = self._build_redirect_map_dialog(redirect_map)
        self._detail_windows.append(dialog)
        dialog.show()

    def _redirect_map_pages_from_report(self, report: SiteCrawlReport | None) -> list[PageRef]:
        """(url, title, vector, status, indexability) for one crawl report,
        read through the same run-bound repository the Topic map streams —
        called once per side (previous crawl, current crawl)."""
        if report is None:
            return []
        try:
            return self._stream_redirect_page_refs(report)
        except Exception:
            return []

    def _stream_redirect_page_refs(self, report: SiteCrawlReport) -> list[PageRef]:
        collected: list[PageRef] = []
        with open_report_repository(report) as repo:
            for result in repo.stream_results():
                collected.append(_page_ref_from_result(result))
                if len(collected) >= _REDIRECT_MAP_MAX_SCANNED:
                    break
        return collected

    def _build_redirect_map_dialog(self, redirect_map: RedirectMap) -> QtWidgets.QDialog:
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Redirect map — migration suggestions")
        layout = QtWidgets.QVBoxLayout(dialog)
        layout.addWidget(_redirect_map_caption(redirect_map))
        view = QtWidgets.QPlainTextEdit()
        view.setReadOnly(True)
        view.setPlainText(_redirect_map_to_text(redirect_map))
        layout.addWidget(view, 1)
        layout.addWidget(_redirect_map_legend())
        layout.addLayout(self._redirect_map_controls(redirect_map, dialog))
        fit_window_to_screen(dialog, 760, 560)
        return dialog

    def _redirect_map_controls(self, redirect_map: RedirectMap, dialog: QtWidgets.QDialog) -> QtWidgets.QHBoxLayout:
        row = QtWidgets.QHBoxLayout()
        save = QtWidgets.QPushButton("Save CSV…")
        save.clicked.connect(lambda: self._save_redirect_map_csv(redirect_map))
        close = QtWidgets.QPushButton("Close")
        close.clicked.connect(dialog.accept)
        row.addWidget(save)
        row.addStretch(1)
        row.addWidget(close)
        return row

    def _save_redirect_map_csv(self, redirect_map: RedirectMap) -> None:
        file_path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self,
            "Save redirect map",
            str(Path.home() / "silentfrog_redirect_map.csv"),
            "CSV files (*.csv)",
        )
        if not file_path:
            return
        target = Path(file_path if file_path.lower().endswith(".csv") else f"{file_path}.csv")
        _write_redirect_map_csv(redirect_map, target)
        QtWidgets.QMessageBox.information(self, "Export completed", f"Redirect map saved to:\n{target}")

    def _load_payload_for_detail(self, url: str) -> CrawlPayload | None:
        """Reload a stripped payload on demand for the detail dialog, via the
        displayed report's run-bound repository (its own read connection on the
        GUI thread). Returns None when no run is bound or the read fails (H1)."""
        report = self._latest_report
        if report is None:
            return None
        try:
            with open_report_repository(report) as repo:
                return repo.load_payload(url)
        except Exception as exc:  # on-demand GUI load must not crash the app
            logger.warning("payload reload failed for %s: %s", url, exc)
            return None

    def _export_excel(self) -> None:
        target = self._ask_export_path("Export site crawl", "silentfrog_site_crawl.xlsx", "Excel files (*.xlsx)")
        if target is None:
            return
        with _busy_cursor():
            export_site_crawl_report(self._latest_report, target)
        self._export_done("Site crawl report exported successfully.")

    def _export_html_report(self) -> None:
        target = self._ask_export_path("Export HTML report", "silentfrog_report.html", "HTML files (*.html)")
        if target is None:
            return
        with _busy_cursor():
            export_site_crawl_html(self._latest_report, target)
        self._export_done("HTML report exported successfully.")

    def _export_llms_txt(self) -> None:
        target = self._ask_export_path("Generate llms.txt", "llms.txt", "Text files (*.txt)")
        if target is None:
            return
        with _busy_cursor():
            export_llms_txt(self._latest_report, target)
        self._export_done("llms.txt generated successfully.")

    def _export_sitemap(self) -> None:
        target = self._ask_export_path("Generate sitemap.xml", "sitemap.xml", "XML files (*.xml)")
        if target is None:
            return
        with _busy_cursor():
            written = export_sitemap_xml(self._latest_report, target)
        if not written:
            self._export_done("No file written: this crawl found no indexable page.")
            return
        names = ", ".join(path.name for path in written)
        self._export_done(f"Wrote {names}. It lists only pages reached by this crawl. {self._latest_report.warning}")

    def _export_ai(self) -> None:
        target = self._ask_export_path("Export for AI analysis", "silentfrog_audit_for_ai.md", "Markdown (*.md)")
        if target is None:
            return
        with _busy_cursor():
            export = export_crawl_for_llm(list(stream_report_results(self._latest_report)), mode="full")
            written = write_llm_export(export, target.with_suffix(""), fmt="both")
        names = ", ".join(path.name for path in written)
        self._export_done(f"Wrote {names}. Paste the .md into Claude / ChatGPT / Gemini for a prioritised fix list.")

    def _ask_export_path(self, title: str, default_name: str, file_filter: str) -> Path | None:
        if not self._latest_report or not self._latest_report.has_rows:
            return None
        chosen, _ = QtWidgets.QFileDialog.getSaveFileName(self, title, str(Path.home() / default_name), file_filter)
        if not chosen:
            return None
        suffix = Path(default_name).suffix
        return Path(chosen if chosen.lower().endswith(suffix) else f"{chosen}{suffix}")

    def _export_done(self, message: str) -> None:
        QtWidgets.QMessageBox.information(self, "Export completed", message.strip())

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        if self._active_cancel:
            self._active_cancel.set()
        self._eta_timer.stop()
        self._detach_crawl_signals()
        for dialog in list(self._detail_windows):
            dialog.close()
            # SiteCrawlDetailDialog (opened with parent=self) can still have
            # an in-flight run_image_analysis daemon thread whose on_success/
            # on_error callbacks hold a direct reference to the dialog and
            # call dialog.imageSig.emit(...)/errorSig.emit(...) from that
            # thread. close() only hides it; as long as it stays a Qt child of
            # this window, this window's own WA_DeleteOnClose destruction
            # cascades into the dialog and that emit raises instead of landing
            # harmlessly. setParent(None) hands ownership back to Python, so
            # from here the dialog lives exactly as long as some Python
            # reference to it does -- measured both ways: a dialog an analysis
            # worker's closure still holds survives this close with parent
            # None and its later imageSig.emit lands normally, while a dialog
            # nothing but _detail_windows held is destroyed right here, inside
            # closeEvent (the clear() below drops the last reference), rather
            # than later together with this window.
            dialog.setParent(None)
        self._detail_windows.clear()
        self._teardown_stored_model()
        # v3 retention: stores survive the window so saved scans stay openable
        # from history; disk use is bounded by _prune_stored_crawls instead.
        super().closeEvent(event)

    def _detach_crawl_signals(self) -> None:
        """A running crawl is a plain daemon thread (workers.run_site_crawl),
        not a QThread, and its progress/report/error callbacks reach this
        window through the per-crawl ``_CrawlSignalBridge``. Disconnect this
        window's slots from it the way robots_sim_dialog.py's and
        log_gui.py's ``_detach_worker`` do, so a callback that lands after
        this point finds no slot to invoke instead of touching this window's
        state. The bridge itself is left alive by the worker's closures, so
        that late emit has a valid source object and cannot raise.

        Each disconnect names this window's own slot (the one connected in
        _attach_crawl_bridge) rather than dropping every receiver, so it only
        ever removes this window's own subscription -- verified against this
        PySide6 build: ``signal.disconnect(self._handle_progress)`` does
        match the connection made with the same bound method and returns
        True. PySide6 does not raise when a disconnect has nothing left to
        remove (closeEvent could in principle run twice) -- it emits a
        RuntimeWarning ("Failed to disconnect ... from signal ...") and
        returns False -- so the try/except below is belt-and-braces, not
        load-bearing for that case."""
        bridge = self._crawl_bridge
        if bridge is None:
            return
        self._crawl_bridge = None
        for signal, slot in (
            (bridge.progress, self._handle_progress),
            (bridge.report, self._handle_report),
            (bridge.error, self._show_error),
        ):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass


class SiteCrawlDetailDialog(QtWidgets.QDialog):
    imageSig = QtCore.Signal(list)
    errorSig = QtCore.Signal(str)

    def __init__(
        self,
        payload: CrawlPayload,
        base_url: str,
        on_payload_updated: Any | None = None,
        parent: QtWidgets.QWidget | None = None,
        options: CrawlOptions | None = None,
    ) -> None:
        super().__init__(parent)
        self._payload = payload
        self._base_url = base_url
        self._options = options
        self._on_payload_updated = on_payload_updated
        self.setWindowTitle("Site Crawl Page Detail")
        layout = QtWidgets.QVBoxLayout(self)
        layout.addLayout(self._build_actions())
        self.tabs = QtWidgets.QTabWidget()
        left_align_tab_bar(self.tabs)
        layout.addWidget(self.tabs)
        self._populate_tabs(payload)
        self.imageSig.connect(self._handle_image_update)
        self.errorSig.connect(self._show_image_error)
        fit_window_to_screen(self, 1000, 650)

    def _build_actions(self) -> QtWidgets.QHBoxLayout:
        row = QtWidgets.QHBoxLayout()
        self.btn_img_dl = QtWidgets.QPushButton("Analyze images")
        self.btn_img_dl.setToolTip(
            "Fetch image dimensions, file size, content type, and cache headers for this cached page detail."
        )
        self.btn_img_dl.clicked.connect(self._start_image_analysis)
        row.addWidget(self.btn_img_dl)
        row.addStretch()
        return row

    def _populate_tabs(self, payload: CrawlPayload) -> None:
        # V19-A2: reuse the shared bucket builder so the per-page detail dialog
        # groups the same tab classes under the same 5 buckets as the Single
        # Page window. Tab construction and .update() wiring are unchanged.
        data = payload.to_mapping()
        entries = (
            self._recap_entry(payload),
            *self._table_entries(data),
            *self._special_entries(payload, data),
        )
        self._bucketed = build_bucketed_tabs(self.tabs, entries)
        self.recap_tab.issueActivated.connect(self._focus_recap_issue)

    def _recap_entry(self, payload: CrawlPayload) -> TabEntry:
        self.recap_tab = AuditRecapWidget("Page recap")
        self.recap_tab.update_issues(
            issues_for_payload(self._base_url, payload),
            item_count=1,
            item_label="page",
        )
        return TabEntry("Recap", self.recap_tab)

    def _table_entries(self, data: dict[str, Any]) -> tuple[TabEntry, ...]:
        self.images_tab = ImagesTab()
        single_value_specs = [
            ("Meta tag", MetaTab(), data.get("meta", [])),
            ("Images", self.images_tab, data.get("images", [])),
            ("Social", SocialTab(), data.get("social", {})),
            ("Link", LinksTab(), data.get("links", [])),
            ("Hreflang", HreflangTab(), data.get("hreflang", [])),
            ("Content quality", ContentQualityTab(), data.get("content_quality", {})),
            ("Keywords", KeywordsTab(), data.get("keywords", [])),
            ("Bot Matrix", BotMatrixTab(), data),
            ("AI Visibility", AiVisibilityTab(), data.get("ai_visibility", {})),
            ("Performance", PerformanceTab(), data.get("performance", {})),
            ("Structured data", SchemaTab(), data.get("schema", {})),
            ("Accessibility", AccessibilityTab(), data.get("accessibility", {})),
            ("Tech & extraction", TechExtractionTab(), data),
        ]
        entries: list[TabEntry] = []
        for label, tab, value in single_value_specs:
            tab.update(value)
            entries.append(TabEntry(label, tab))
        headers_tab = HeadersTab()
        headers_tab.update(data.get("headers", []))
        entries.append(TabEntry("Header H1-H6", headers_tab))
        return tuple(entries)

    def _special_entries(self, payload: CrawlPayload, data: dict[str, Any]) -> tuple[TabEntry, ...]:
        redirect_tab = RedirectTab()
        redirect_tab.update(data.get("redirect", {}))
        canonical_tab = CanonicalTab()
        canonical_tab.update(data.get("canonical", {}))
        indexability_tab = IndexabilityTab()
        indexability_tab.update(
            payload.redirect.to_dict(), payload.canonical.to_dict(), payload.meta_robots, payload.robots
        )
        robots_tab = RobotsTab()
        robots_tab.update(payload.meta_robots, payload.robots)
        serp_tab = SerpTab()
        serp_tab.update(data.get("serp", {}), data.get("serp_audit", {}))
        return (
            TabEntry("Redirect", redirect_tab),
            TabEntry("Canonical", canonical_tab),
            TabEntry("Indexability", indexability_tab),
            TabEntry("Robots", robots_tab),
            TabEntry("SERP", serp_tab),
        )

    def _focus_recap_issue(self, issue: AuditIssue) -> None:
        label = RECAP_SOURCE_TABS.get(issue.source)
        if label:
            self._bucketed.focus(label)

    def _start_image_analysis(self) -> None:
        rows = self.images_tab.rows()
        if not rows:
            QtWidgets.QMessageBox.information(self, "Nothing to do", "Image table is empty.")
            return
        self.btn_img_dl.setEnabled(False)
        self.btn_img_dl.setText("Analyzing images...")
        run_image_analysis(
            self._base_url,
            rows,
            timeout=15,
            on_success=lambda result: self.imageSig.emit(result),
            on_error=lambda error: self.errorSig.emit(error),
            options=self._options,
        )

    def _handle_image_update(self, rows: list[list[str]]) -> None:
        self.images_tab.update(rows)
        self._payload = replace(self._payload, images=self.images_tab.rows())
        if self._on_payload_updated:
            self._on_payload_updated(self._payload)
        self.btn_img_dl.setText("Analyze images")
        self.btn_img_dl.setEnabled(True)

    def _show_image_error(self, message: str) -> None:
        self.btn_img_dl.setText("Analyze images")
        self.btn_img_dl.setEnabled(True)
        QtWidgets.QMessageBox.warning(self, "Image analysis failed", message)


__all__ = ["SiteCrawlWindow", "SiteCrawlTableModel", "SiteCrawlFilterProxy"]


def _menu_button(label: str, menu: QtWidgets.QMenu) -> QtWidgets.QPushButton:
    button = QtWidgets.QPushButton(label)
    button.setMenu(menu)
    return button


def _add_action(menu: QtWidgets.QMenu, label: str, tooltip: str) -> QtGui.QAction:
    menu.setToolTipsVisible(True)
    action = menu.addAction(label)
    action.setToolTip(tooltip)
    return action


@contextmanager
def _busy_cursor() -> Iterator[None]:
    """Exports stream the whole crawl from disk on the UI thread."""
    QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.CursorShape.WaitCursor)
    try:
        yield
    finally:
        QtWidgets.QApplication.restoreOverrideCursor()


def _graph_caption(graph: Any, total: int) -> QtWidgets.QLabel:
    extra = f" (showing the top {graph.node_count} of {total} by links)" if graph.sampled else ""
    return QtWidgets.QLabel(f"{graph.node_count} nodes{extra} · {len(graph.orphans)} orphan page(s)")


def _graph_orphan_banner(graph: Any, total: int) -> QtWidgets.QLabel | None:
    """Warn when most pages have no parent so the user does not read a ring of
    unconnected dots as a meaningful link graph."""
    if total <= 0 or len(graph.orphans) < total * 0.6:
        return None
    connected = max(0, total - len(graph.orphans))
    banner = QtWidgets.QLabel(
        f"⚠ {len(graph.orphans)} of {total} pages were reached via the sitemap/seed, not via an internal "
        f"link, so they have no parent in the tree. Only ~{connected} page(s) form a real link graph; the "
        "rest render as unconnected dots."
    )
    banner.setWordWrap(True)
    banner.setStyleSheet("color:#f0c040; background:rgba(243,156,18,0.12); padding:8px; border-radius:6px;")
    return banner


def _graph_legend() -> QtWidgets.QLabel:
    legend = QtWidgets.QLabel(
        "Node colour = GEO Score: green ≥80 · yellow 60–79 · red <60 · grey unknown.  "
        "Edge = the first internal link found to a page.  Hover a node for its URL + score, click to open it.  "
        "Scroll to zoom, drag to pan."
    )
    legend.setWordWrap(True)
    legend.setStyleSheet("font-size:11px; color:#9aa0a6;")
    return legend


def _graph_controls(view: Any, dialog: QtWidgets.QDialog) -> QtWidgets.QHBoxLayout:
    row = QtWidgets.QHBoxLayout()
    fit = QtWidgets.QPushButton("Fit all")
    fit.clicked.connect(view.fit)
    reset = QtWidgets.QPushButton("Reset zoom")
    reset.clicked.connect(view.reset_zoom)
    close = QtWidgets.QPushButton("Close")
    close.clicked.connect(dialog.accept)
    row.addWidget(fit)
    row.addWidget(reset)
    row.addStretch(1)
    row.addWidget(close)
    return row


_NO_VECTORS_MESSAGE = (
    'No pages have a stored topic-embedding vector yet. Enable "Topic embeddings (local model)" '
    "in Crawl settings (needs silentfrog[embeddings]) and re-crawl."
)


def _topic_vector(payload: CrawlPayload | None) -> tuple[float, ...]:
    if payload is None:
        return ()
    raw = payload.topic_embeddings.get("vector")
    if not isinstance(raw, list) or not raw:
        return ()
    return tuple(float(component) for component in raw)


def _cluster_caption(cluster_map: Any) -> QtWidgets.QLabel:
    sample_note = f" (sampled to the first {len(cluster_map.points)} vectored pages)" if cluster_map.sampled else ""
    text = f"{len(cluster_map.points)} pages in {cluster_map.cluster_count} topic clusters{sample_note}"
    return QtWidgets.QLabel(text)


def _cluster_legend() -> QtWidgets.QLabel:
    legend = QtWidgets.QLabel("Dot color = topic cluster · click a dot to open the page · wheel to zoom.")
    legend.setWordWrap(True)
    legend.setStyleSheet("font-size:11px; color:#9aa0a6;")
    return legend


def _page_ref_from_result(result: SiteCrawlResult) -> PageRef:
    return PageRef(
        url=result.url,
        title=result.title,
        vector=_topic_vector(result.payload),
        status=result.status,
        indexability=result.indexability,
    )


def _redirect_map_caption(redirect_map: RedirectMap) -> QtWidgets.QLabel:
    text = f"{len(redirect_map.suggestions)} suggestions · {len(redirect_map.unmatched)} unmatched old URLs"
    return QtWidgets.QLabel(text)


def _redirect_map_legend() -> QtWidgets.QLabel:
    legend = QtWidgets.QLabel(
        "Best-guess old→new mapping from topic-embedding similarity (or path + title text match when "
        'vectors are unavailable). "Save CSV…" writes old_url,new_url rows — open it in Excel with '
        '"Old URL"/"New URL" headers and run it through the existing Redirect checker to confirm each '
        "redirect actually resolves before publishing."
    )
    legend.setWordWrap(True)
    legend.setStyleSheet("font-size:11px; color:#9aa0a6;")
    return legend


def _redirect_map_to_text(redirect_map: RedirectMap) -> str:
    lines = [f"{s.old_url} → {s.new_url}  ({s.score:.2f}, {s.method})" for s in redirect_map.suggestions]
    if redirect_map.unmatched:
        lines.append("")
        lines.append("Unmatched old URLs (no candidate above threshold):")
        lines.extend(redirect_map.unmatched)
    return "\n".join(lines)


def _write_redirect_map_csv(redirect_map: RedirectMap, target: Path) -> None:
    with target.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["old_url", "new_url"])
        for suggestion in redirect_map.suggestions:
            writer.writerow([suggestion.old_url, suggestion.new_url])


def _is_error_status(status: str) -> bool:
    if status == "error":
        return True
    return _status_code(status) >= 400


def _is_warning_result(result: SiteCrawlResult) -> bool:
    if result.status == "skipped":
        return False
    if result.indexability in {"", "-", "Indexable"}:
        return False
    return True


def _status_code(value: object) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


def _progress_stylesheet() -> str:
    return """
    QProgressBar {
        min-height: 32px;
        border: 1px solid #1f8f4d;
        border-radius: 8px;
        background-color: #202124;
        color: #f8f9fa;
        text-align: center;
        padding: 2px;
    }
    QProgressBar::chunk {
        background-color: #2ecc71;
        border-radius: 6px;
    }
    """


def _eta_waiting_text(total: int) -> str:
    if total > 0:
        return "ETA: calculating after first page"
    return "ETA: waiting for URL discovery"


def _format_duration(seconds: int) -> str:
    normalized = max(0, int(seconds))
    if normalized < 60:
        return f"{normalized}s"
    minutes, remaining_seconds = divmod(normalized, 60)
    if minutes < 60:
        return f"{minutes}m {remaining_seconds:02d}s"
    hours, remaining_minutes = divmod(minutes, 60)
    return f"{hours}h {remaining_minutes:02d}m"


_TABLE_COLUMN_WIDTHS = {
    "URL": 360,
    "Status": 80,
    "Indexability": 150,
    "GEO": 65,
    "Title": 260,
    "Meta desc": 105,
    "Canonical": 105,
    "H1": 95,
    "Words": 80,
    "Img issues": 110,
    "Link issues": 110,
    "Schema": 85,
    "Hreflang": 90,
    "Issues": 300,
}
