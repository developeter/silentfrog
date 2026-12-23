"""PixelFrog busy indicator: themed shadow, rightward travel, visibility-gated timer."""

from __future__ import annotations

import itertools

import pytest
from qtpy import QtGui

from silentfrog import pixel_frog
from silentfrog.pixel_frog import PixelFrog
from silentfrog.theme import apply_theme

_SPRITE_RGB = {QtGui.QColor(hex_).rgb() for hex_ in pixel_frog._COLOURS.values()}


def _frog_left_edge(image: QtGui.QImage) -> int | None:
    """Leftmost column holding a sprite colour (the shadow is translucent, so
    never matches); None while the frog is fully off-screen mid-wrap."""
    columns = (x for x in range(image.width()) if any(image.pixel(x, y) in _SPRITE_RGB for y in range(image.height())))
    return next(columns, None)


def test_sprites_share_one_grid_use_known_colours_and_poses() -> None:
    rows = [row for sprite in pixel_frog._SPRITES.values() for row in sprite]
    assert len({len(sprite) for sprite in pixel_frog._SPRITES.values()}) == 1
    assert len({len(row) for row in rows}) == 1
    assert set("".join(rows)) <= set(pixel_frog._COLOURS) | {"."}
    assert {pose for pose, _, _ in pixel_frog._CYCLE} <= set(pixel_frog._SPRITES)


@pytest.fixture
def _restore_app_theme(qapp):
    style, palette, theme = qapp.styleSheet(), QtGui.QPalette(qapp.palette()), qapp.property("silentfrog_theme")
    yield qapp
    qapp.setStyleSheet(style)
    qapp.setPalette(palette)
    qapp.setProperty("silentfrog_theme", theme)


@pytest.mark.parametrize("dark", [True, False])
def test_ground_shadow_follows_the_live_theme(qtbot, _restore_app_theme, dark) -> None:
    """The sprite is fixed-colour; the shadow is the theme's text colour at low
    alpha, so it stays visible on either background after a live switch."""
    frog = PixelFrog(pixel_size=3)
    qtbot.addWidget(frog)
    frog.resize(frog.sizeHint())
    apply_theme(_restore_app_theme, dark=not dark)
    apply_theme(_restore_app_theme, dark=dark)

    image = frog.grab().toImage()
    background = image.pixel(image.width() - 1, 0)
    bottom = image.height() - 1
    shadow = [QtGui.QColor(rgb) for rgb in {image.pixel(x, bottom) for x in range(image.width())} - {background}]
    floor = QtGui.QColor(background).lightness()
    assert shadow
    if dark:
        assert all(colour.lightness() > floor for colour in shadow)
    else:
        assert all(colour.lightness() < floor for colour in shadow)


def test_frog_hops_rightwards_and_wraps_back_in_from_the_left(qtbot) -> None:
    frog = PixelFrog(pixel_size=2)
    qtbot.addWidget(frog)
    frog.resize(frog.sizeHint())
    start = _frog_left_edge(frog.grab().toImage())

    for _ in pixel_frog._CYCLE:
        frog._advance()
    assert _frog_left_edge(frog.grab().toImage()) == start + pixel_frog._HOP_STRIDE * 2

    max_step = max(dx for _, _, dx in pixel_frog._CYCLE)
    xs, edges = [frog._x], []
    for _ in range(len(pixel_frog._CYCLE) * (frog.width() // 2 // pixel_frog._HOP_STRIDE + 2)):
        frog._advance()
        xs.append(frog._x)
        edges.append(_frog_left_edge(frog.grab().toImage()))
    wraps = [after for before, after in itertools.pairwise(xs) if after < before]
    assert wraps  # it did reach the right edge
    # Every backwards move is a wrap that re-enters from just off the left
    # edge, never a teleport onto the track.
    assert all(-pixel_frog._SPRITE_COLS <= x <= -pixel_frog._SPRITE_COLS + max_step for x in wraps)
    assert 0 in edges and max(e for e in edges if e is not None) > frog.width() // 2


def test_narrowed_track_wraps_without_popping_in(qtbot) -> None:
    frog = PixelFrog(pixel_size=2)
    qtbot.addWidget(frog)
    frog.resize(frog.sizeHint())
    while frog._x < frog.width() // 2 - pixel_frog._SPRITE_COLS:
        frog._advance()

    frog.resize(pixel_frog._SPRITE_COLS * 2, frog.height())  # frog now far beyond the track
    frog._advance()

    assert frog._x <= -pixel_frog._SPRITE_COLS + max(dx for _, _, dx in pixel_frog._CYCLE)


def test_short_widget_falls_back_to_a_smaller_integer_scale(qtbot) -> None:
    frog = PixelFrog(pixel_size=4)
    qtbot.addWidget(frog)
    rows = pixel_frog._CANVAS_ROWS
    for height, expected in ((rows * 4, 4), (rows * 3 + 1, 3), (rows - 1, 1)):
        frog.resize(frog.sizeHint().width(), height)
        assert frog._scale() == expected


def test_timer_ticks_only_while_running_and_visible(qtbot) -> None:
    frog = PixelFrog()
    qtbot.addWidget(frog)

    frog.start()
    assert frog.is_running() and not frog._timer.isActive()  # hidden: no wakeups

    frog.show()
    qtbot.waitExposed(frog)
    assert frog._timer.isActive()
    first = frog.grab().toImage()
    qtbot.waitUntil(lambda: frog.grab().toImage() != first, timeout=2000)

    frog.hide()
    assert not frog._timer.isActive()
    frog.show()
    assert frog._timer.isActive()

    # Minimising is a spontaneous hide that leaves isVisible() True.
    frog.showMinimized()
    qtbot.waitUntil(lambda: not frog._timer.isActive(), timeout=2000)
    frog.showNormal()
    qtbot.waitUntil(frog._timer.isActive, timeout=2000)

    qtbot.waitUntil(lambda: frog.grab().toImage() != first, timeout=2000)
    frog.stop()
    assert not frog.is_running() and not frog._timer.isActive()
    assert frog.grab().toImage() == first  # stopped mid-hop rewinds to sitting

    # Starting while minimised must wait for the restore.
    frog.showMinimized()
    qtbot.waitUntil(frog.isMinimized, timeout=2000)
    frog.start()
    assert not frog._timer.isActive()
    frog.showNormal()
    qtbot.waitUntil(frog._timer.isActive, timeout=2000)
