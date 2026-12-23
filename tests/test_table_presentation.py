"""Row order and colours of the per-page tables: what a reader sees before touching anything."""

from __future__ import annotations

import pytest
from qtpy import QtCore, QtWidgets

from silentfrog.image_diagnostics import DIAGNOSTIC_COL, TYPE_COL
from silentfrog.models.base import GenericModel
from silentfrog.tabs import (
    AiVisibilityTab,
    CanonicalTab,
    ImagesTab,
    IndexabilityTab,
    MetaTab,
    PerformanceTab,
    RobotsTab,
)
from silentfrog.theme import status_brushes

_BACKGROUND = QtCore.Qt.ItemDataRole.BackgroundRole


def _column(view: QtWidgets.QTableView, column: int = 0) -> list[str]:
    model = view.model()
    return [model.index(row, column).data() for row in range(model.rowCount())]


def _backgrounds(view: QtWidgets.QTableView) -> dict[str, object]:
    model = view.model()
    return {model.index(row, 0).data(): model.index(row, 1).data(_BACKGROUND) for row in range(model.rowCount())}


def test_tables_open_in_the_order_the_rows_were_built(qtbot) -> None:
    tab = PerformanceTab()
    qtbot.addWidget(tab)
    tab.update(
        {
            "heaviest_resources": [
                {"url": "https://a.test/heavy.js", "type": "js", "bytes": 900_000},
                {"url": "https://z.test/light.css", "type": "css", "bytes": 10},
            ]
        }
    )
    assert _column(tab._heaviest_view) == ["https://a.test/heavy.js", "https://z.test/light.css"]


def test_a_sort_the_user_chose_survives_new_data(qtbot) -> None:
    tab = MetaTab()
    qtbot.addWidget(tab)
    tab.update([["title", "Home", "4"], ["author", "Ann", "3"]])
    tab.view.sortByColumn(0, QtCore.Qt.SortOrder.AscendingOrder)
    tab.update([["title", "Home", "4"], ["author", "Bob", "3"]])
    assert _column(tab.view) == ["author", "charset", "description", "title", "viewport"]


@pytest.mark.parametrize(
    ("cells", "expected"),
    [
        (["1.5 MB", "900 KB", "12 B"], ["12 B", "900 KB", "1.5 MB"]),
        (["10", "9", "1,5"], ["1,5", "9", "10"]),
        (["beta", "2", "Alpha"], ["2", "Alpha", "beta"]),
    ],
)
def test_columns_sort_by_value(cells: list[str], expected: list[str]) -> None:
    model = GenericModel(["Value"], [[cell] for cell in cells])
    model.sort(0)
    assert [model.index(row, 0).data() for row in range(model.rowCount())] == expected


def test_robots_directives_stay_under_their_user_agent(qtbot) -> None:
    tab = RobotsTab()
    qtbot.addWidget(tab)
    tab.update("", {"*": [("Disallow", "/private")], "GPTBot": [("Disallow", "/")]})
    assert _column(tab.view) == ["Meta / X-Robots-Tag", "User-Agent: *", "Disallow", "User-Agent: GPTBot", "Disallow"]
    assert not tab.view.isSortingEnabled()
    model = tab.view.model()
    assert model.index(2, 1).data(_BACKGROUND) is None  # one blocked folder is normal
    assert model.index(4, 1).data(_BACKGROUND) == status_brushes().warn


def test_missing_canonical_is_neutral_not_red(qtbot) -> None:
    tab = CanonicalTab()
    qtbot.addWidget(tab)
    tab.update({})
    brushes = _backgrounds(tab.view)
    assert _column(tab.view, 1) == ["-", "-", "No", "-"]
    assert [brushes[key] for key in ("Canonical URL", "Self-referencing", "Canonical status")] == [None, None, None]


def test_broken_canonical_is_still_red(qtbot) -> None:
    tab = CanonicalTab()
    qtbot.addWidget(tab)
    tab.update({"target": "https://a.test/x", "self": False, "status": "404"})
    brushes = _backgrounds(tab.view)
    assert brushes["Canonical status"] == status_brushes().bad
    assert brushes["Self-referencing"] == status_brushes().warn


def test_indexability_without_optional_signals_shows_no_warning(qtbot) -> None:
    tab = IndexabilityTab()
    qtbot.addWidget(tab)
    tab.update({"chain": ["https://a.test/"], "hops": 0, "final_status": "200"}, {}, "", {})
    brushes = _backgrounds(tab.view)
    assert status_brushes().warn not in brushes.values()
    assert status_brushes().bad not in brushes.values()
    assert brushes["Meta / X-Robots-Tag"] is None


def test_missing_viewport_is_not_painted_green(qtbot) -> None:
    tab = MetaTab()
    qtbot.addWidget(tab)
    tab.update([["title", "Home", "4"]])
    model = tab.view.model()
    row = _column(tab.view).index("viewport")
    assert model.index(row, 0).data(_BACKGROUND) is None
    assert model.index(row, 1).data(_BACKGROUND) == status_brushes().bad


def test_ai_visibility_lists_problems_first(qtbot) -> None:
    def check(key: str, status: str) -> dict[str, str]:
        return {"key": key, "area": "Access", "check": key, "status": status, "details": "", "recommendation": ""}

    tab = AiVisibilityTab()
    qtbot.addWidget(tab)
    tab.update({"checks": [check("a", "good"), check("b", "warning"), check("c", "critical"), check("d", "warning")]})
    assert _column(tab.view, 1) == ["c", "b", "d", "a"]


def test_image_that_does_not_load_is_named_and_flagged(qtbot) -> None:
    tab = ImagesTab()
    qtbot.addWidget(tab)
    tab.update([["https://a.test/gone.png", "Alt", "", "", "", "", "", "", "", ""]])
    tab.update([["https://a.test/gone.png", "", "", "", "Failed: HTTP 404", ""]])
    model = tab.view.model()
    assert model.index(0, TYPE_COL).data() == "Failed: HTTP 404"
    assert model.index(0, DIAGNOSTIC_COL).data().startswith("Image does not load (HTTP 404)")
    assert model.index(0, DIAGNOSTIC_COL).data(_BACKGROUND) == status_brushes().bad
