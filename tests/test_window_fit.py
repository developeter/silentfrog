"""Windows must stay on screen, however much an analysis fills them."""

from __future__ import annotations

import re
from pathlib import Path

from qtpy import QtWidgets

from silentfrog.window_fit import SCREEN_MARGIN, fit_window_to_screen  # type: ignore[reportMissingImports]

_SRC = Path(__file__).resolve().parents[1] / "src" / "silentfrog"


def test_content_added_after_fitting_never_grows_the_window(qtbot) -> None:
    window = QtWidgets.QWidget()
    qtbot.addWidget(window)
    layout = QtWidgets.QVBoxLayout(window)
    layout.addWidget(QtWidgets.QLabel("Before the analysis"))
    fit_window_to_screen(window, 100_000, 100_000)
    window.show()
    qtbot.waitExposed(window)
    available = window.screen().availableGeometry()
    fitted = window.size()

    results = QtWidgets.QWidget()
    results.setMinimumSize(available.width() * 2, available.height() * 2)
    layout.addWidget(results)
    QtWidgets.QApplication.processEvents()

    assert window.size() == fitted
    assert fitted.width() <= available.width() - SCREEN_MARGIN
    assert fitted.height() <= available.height() - SCREEN_MARGIN


def test_no_window_is_sized_with_a_bare_resize() -> None:
    """A literal ``resize(w, h)`` skips both the screen cap and the pinned
    minimum, which is how this bug kept coming back in one window after
    another. Size windows with ``fit_window_to_screen`` instead."""
    literal_resize = re.compile(r"\.resize\(\s*\d+\s*,\s*\d+\s*\)")
    offenders = [
        f"{path.relative_to(_SRC)}:{lineno}"
        for path in sorted(_SRC.rglob("*.py"))
        if path.name != "window_fit.py"
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if literal_resize.search(line)
    ]
    assert offenders == []
