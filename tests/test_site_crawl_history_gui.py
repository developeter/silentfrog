from __future__ import annotations

import json
from pathlib import Path

import pytest
from qtpy import QtCore, QtWidgets

from silentfrog import charts
from silentfrog.audit_issues import IssueCategory, IssueSeverity  # type: ignore[reportMissingImports]
from silentfrog.crawl_history import (  # type: ignore[reportMissingImports]
    CrawlHistoryIssue,
    CrawlHistoryRun,
    CrawlHistoryStore,
)
from silentfrog.crawl_trends import IssueTrend
from silentfrog.site_crawl_history_gui import (  # type: ignore[reportMissingImports]
    CrawlHistoryDialog,
    _issue_trend_line,
    _trend_labels,
)


def _issue(issue_id: str, severity: IssueSeverity, url: str) -> CrawlHistoryIssue:
    return CrawlHistoryIssue(
        issue_id=issue_id,
        severity=severity,
        category=IssueCategory.META,
        url=url,
        reason=f"{issue_id} reason",
        recommendation="Fix it.",
        source="Meta",
        confidence="high",
    )


def _run(run_id: str, created_at: str, issues: tuple[CrawlHistoryIssue, ...]) -> CrawlHistoryRun:
    return CrawlHistoryRun(
        run_id=run_id,
        created_at=created_at,
        scope_key="example.com",
        discovered_count=5,
        crawled_count=4,
        failed_count=1,
        skipped_count=0,
        issues=issues,
    )


def _store_with_runs(tmp_path: Path) -> CrawlHistoryStore:
    store = CrawlHistoryStore(tmp_path)
    store.save_run(
        _run(
            "run-1",
            "2026-01-01T00:00:00Z",
            (_issue("meta.title_missing", IssueSeverity.WARNING, "https://example.com/old"),),
        )
    )
    store.save_run(
        _run(
            "run-2",
            "2026-01-02T00:00:00Z",
            (_issue("meta.description_missing", IssueSeverity.CRITICAL, "https://example.com/new"),),
        )
    )
    return store


def test_trend_labels_use_the_hour_when_all_runs_share_a_day() -> None:
    assert _trend_labels(["2026-12-23 00:35", "2026-12-23 01:10"]) == ["00:35", "01:10"]
    assert _trend_labels(["2026-12-22 23:50", "2026-12-23 01:10"]) == ["2026-12-22", "2026-12-23"]


@pytest.mark.parametrize(
    ("counts", "expected"),
    [((1, 1, 1), "1, unchanged"), ((404, 404, 245), "404 → 245 (-159)"), ((3, 2, 2), "3 → 2")],
)
def test_issue_trend_line_skips_repeated_counts(counts: tuple[int, ...], expected: str) -> None:
    trend = IssueTrend("meta.x", "Title", IssueSeverity.WARNING, counts, counts[-1], counts[-1] - counts[-2])
    assert _issue_trend_line(trend) == f"Title (warning): {expected}"


def test_history_dialog_lists_runs_and_shows_previous_diff(qtbot, tmp_path: Path) -> None:
    dialog = CrawlHistoryDialog(_store_with_runs(tmp_path))
    qtbot.addWidget(dialog)

    assert dialog.model.rowCount() == 2
    assert dialog.model.index(0, 0).data() == "example.com"
    assert dialog.model.index(0, 7).data() == "run-2"
    assert "Diff from previous run" in dialog.details.toPlainText()
    assert "- 1 new issues" in dialog.details.toPlainText()
    assert "- 1 fixed issues" in dialog.details.toPlainText()


def test_history_dialog_shows_trends_for_two_runs_of_same_scope(qtbot, tmp_path: Path, monkeypatch) -> None:
    # Hermetic: force the plain-text chart fallback even when the charts extra
    # (pyqtgraph) is installed, since the assertions read QLabel text.
    monkeypatch.setattr(charts, "pg", None)
    dialog = CrawlHistoryDialog(_store_with_runs(tmp_path))
    qtbot.addWidget(dialog)

    dialog.table.selectRow(0)  # newest first -> run-2
    dialog._update_details()

    # The dialog is never shown (qtbot.addWidget does not call show()), so
    # isVisible() would report False regardless of these calls; isHidden()
    # reflects the explicit setVisible() state this behavior depends on.
    assert dialog._trend_placeholder.isHidden()
    assert not dialog._trend_content.isHidden()
    chart_text = " ".join(label.text() for label in dialog._trend_chart.findChildren(QtWidgets.QLabel))
    assert "98.8" in chart_text  # 4 pages, one warning
    assert "90.0" in chart_text  # 4 pages, one critical issue
    # Exact line: counts chain plus the signed delta suffix (0 -> 1 = +1).
    assert "meta.description_missing reason (critical): 0 → 1 (+1)" in dialog.trend_issues.toPlainText()


def test_history_dialog_shows_trend_placeholder_with_single_run(qtbot, tmp_path: Path) -> None:
    store = CrawlHistoryStore(tmp_path / "history")
    store.save_run(
        _run(
            "run-1",
            "2026-01-01T00:00:00Z",
            (_issue("meta.title_missing", IssueSeverity.WARNING, "https://example.com/old"),),
        )
    )
    dialog = CrawlHistoryDialog(store)
    qtbot.addWidget(dialog)

    dialog.table.selectRow(0)
    dialog._update_details()

    assert not dialog._trend_placeholder.isHidden()
    assert dialog._trend_content.isHidden()
    assert "Trends appear after two crawls" in dialog._trend_placeholder.text()


def test_history_dialog_exports_selected_run_json(monkeypatch, qtbot, tmp_path: Path) -> None:
    target = tmp_path / "selected-run.json"
    dialog = CrawlHistoryDialog(_store_with_runs(tmp_path / "history"))
    qtbot.addWidget(dialog)

    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *a, **k: (str(target), ""))
    qtbot.mouseClick(dialog.btn_export, QtCore.Qt.MouseButton.LeftButton)

    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["run_id"] == "run-2"
    assert data["scope_key"] == "example.com"


def test_history_dialog_deletes_selected_local_run(monkeypatch, qtbot, tmp_path: Path) -> None:
    store = _store_with_runs(tmp_path)
    dialog = CrawlHistoryDialog(store)
    qtbot.addWidget(dialog)

    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        lambda *a, **k: QtWidgets.QMessageBox.StandardButton.Yes,
    )
    qtbot.mouseClick(dialog.btn_delete, QtCore.Qt.MouseButton.LeftButton)

    assert [run.run_id for run in store.load_runs()] == ["run-1"]
    assert dialog.model.rowCount() == 1


def _stored_run(tmp_path: Path, run_id: str = "run-db") -> CrawlHistoryRun:
    db = tmp_path / "crawl_saved.db"
    db.write_bytes(b"sqlite-stand-in")
    base = _run(run_id, "2026-01-03T00:00:00Z", ())
    return CrawlHistoryRun(
        run_id=base.run_id,
        created_at=base.created_at,
        scope_key=base.scope_key,
        discovered_count=base.discovered_count,
        crawled_count=base.crawled_count,
        failed_count=base.failed_count,
        skipped_count=base.skipped_count,
        issues=base.issues,
        db_path=str(db),
        store_run_id="store-uuid",
        base_url="https://example.com",
    )


def test_open_button_enabled_only_when_store_db_exists(qtbot, tmp_path: Path) -> None:
    # v3: legacy runs (no db linkage) and pruned DBs grey the Open button out.
    store = CrawlHistoryStore(tmp_path / "history")
    store.save_run(_run("legacy", "2026-01-01T00:00:00Z", ()))
    stored = _stored_run(tmp_path)
    store.save_run(stored)
    dialog = CrawlHistoryDialog(store)
    qtbot.addWidget(dialog)

    dialog.table.selectRow(0)  # newest first -> the store-linked run
    dialog._update_details()
    assert dialog.btn_open.isEnabled()
    dialog.table.selectRow(1)  # legacy run without linkage
    dialog._update_details()
    assert not dialog.btn_open.isEnabled()

    Path(stored.db_path).unlink()  # pruned DB -> Open greys out again
    dialog.table.selectRow(0)
    dialog._update_details()
    assert not dialog.btn_open.isEnabled()


def test_open_emits_run_and_accepts(qtbot, tmp_path: Path) -> None:
    store = CrawlHistoryStore(tmp_path / "history")
    stored = _stored_run(tmp_path)
    store.save_run(stored)
    dialog = CrawlHistoryDialog(store)
    qtbot.addWidget(dialog)
    received: list[CrawlHistoryRun] = []
    dialog.openRunRequested.connect(received.append)

    qtbot.mouseClick(dialog.btn_open, QtCore.Qt.MouseButton.LeftButton)

    assert [run.run_id for run in received] == ["run-db"]
    assert received[0].store_run_id == "store-uuid"
    assert dialog.result() == QtWidgets.QDialog.DialogCode.Accepted


def test_delete_also_removes_the_linked_crawl_db(monkeypatch, qtbot, tmp_path: Path) -> None:
    store = CrawlHistoryStore(tmp_path / "history")
    stored = _stored_run(tmp_path)
    store.save_run(stored)
    dialog = CrawlHistoryDialog(store)
    qtbot.addWidget(dialog)
    monkeypatch.setattr(
        QtWidgets.QMessageBox,
        "question",
        lambda *a, **k: QtWidgets.QMessageBox.StandardButton.Yes,
    )

    qtbot.mouseClick(dialog.btn_delete, QtCore.Qt.MouseButton.LeftButton)

    assert store.load_runs() == []
    assert not Path(stored.db_path).exists()
