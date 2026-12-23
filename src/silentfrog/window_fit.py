"""Keep resizable windows on screen when their content grows.

Qt sets a top-level window's minimum size from its layout. When an analysis
result lands later (a long Performance list, an extra button in a row), that
minimum goes up, and on Windows the window grows past the screen edge, where it
can no longer be resized. This happened again and again, each time in a
different window. So every resizable window sizes itself through
``fit_window_to_screen`` and never through a bare ``resize(w, h)``.
``tests/test_window_fit.py`` enforces that rule.
"""

from __future__ import annotations

from qtpy import QtCore, QtWidgets

# Headroom for the title bar and the taskbar (same value the settings dialogs use).
SCREEN_MARGIN = 80


def fit_window_to_screen(window: QtWidgets.QWidget, width: int, height: int) -> None:
    """Resize ``window`` to ``width`` x ``height``, shrunk to fit its screen, and pin its minimum size.

    Call it after the window's layout is built. Qt keeps an explicit minimum
    instead of the layout's own, so content added later can squeeze the
    window's widgets but never makes the window itself bigger.
    """
    window.ensurePolished()
    minimum = window.minimumSizeHint().expandedTo(window.minimumSize()).expandedTo(QtCore.QSize(1, 1))
    target = QtCore.QSize(width, height)
    screen = window.screen() or QtWidgets.QApplication.primaryScreen()
    if screen is not None:
        available = screen.availableGeometry()
        room = QtCore.QSize(available.width() - SCREEN_MARGIN, available.height() - SCREEN_MARGIN)
        minimum = minimum.boundedTo(room)
        target = target.boundedTo(room)
    window.setMinimumSize(minimum)
    window.resize(target.expandedTo(minimum))
