"""Pixel-art hopping frog: a tiny busy indicator that travels left to right.

The frog is a fixed-colour sprite (like ``assets/window-icon.png``): a dark
outline and shaded greens read on both the dark and light theme. Only the
ground shadow is themed — it is the palette's ``WindowText`` at low alpha, so
it sits on whatever background ``theme.apply_theme`` installed.

Cheap on purpose: each sprite is a few colour layers of rects built once and
shared by every instance, and the timer only ticks while the widget is both
running *and* visible, so an idle or hidden frog costs nothing.
"""

from __future__ import annotations

import re
from functools import cache

from qtpy import QtCore, QtGui, QtWidgets

_COLOURS: dict[str, str] = {
    "O": "#24481a",  # outer outline (separates from a dark theme)
    "K": "#13230c",  # inner contour: leg folds, joints, mouth
    "D": "#3b7a1c",  # shade
    "G": "#58aa29",  # body
    "L": "#8fd74f",  # highlight
    "B": "#d9f0a8",  # belly
    "S": "#263445",  # sunglasses (brand nod)
    "C": "#5ad1ff",  # lens glint
}

# Side view, facing the direction of travel (right). "." is transparent; every
# sprite shares one grid so poses swap without the frog jittering.
_SPRITES: dict[str, tuple[str, ...]] = {
    # rest: hind leg folded in a Z under the haunch, front leg upright
    "sit": (
        "........................",
        "..............OOO.......",
        ".............OLLLO......",
        "...........OOSSCSSO.....",
        ".........OOLLGGGGGLO....",
        ".......OOLLGGGGGGGGGO...",
        "......OLLGGGGGGGGGGGGO..",
        ".....OLGGGGGGGGGGKKKO...",
        "....OLGGGGGGGGBBBBBO....",
        "....OGGGKKKKKGBBBBO.....",
        "....OGGKDDDDDKBGGO......",
        "....OGKDDDDDDDKKGKO.....",
        ".....ODGGGGGGGGOGGGO....",
        "......OOOOOOOOO.OOO.....",
    ),
    # crouch / settle: body and nose drop, fold squeezes, knee pokes forward
    "crouch": (
        "........................",
        "........................",
        "..............OOO.......",
        ".............OLLLO......",
        "...........OOSSCSSO.....",
        ".........OOLLGGGGGLO....",
        ".......OOLLGGGGGGGGGO...",
        "......OLLGGGGGGGGGGGGO..",
        ".....OLGGGGGGGGGGKKKO...",
        "....OLGGGGGGGGBBBBBO....",
        "....OGGGKKKKKKKBBBBO....",
        "...OGGGKDDDDDDDKBGO.....",
        "....ODDGGGGGGGGOGGGO....",
        ".....OOOOOOOOOO.OOO.....",
    ),
    # push-off: hind leg one straight diagonal, foot still flat; front leg tucked
    "push": (
        ".............OLLLO......",
        "...........OOSSCSSO.....",
        "..........OLLGGGGGLO....",
        ".........OLGGGGGGGGGO...",
        "........OLGGGGGGGKKO....",
        ".......OLGGGGGGBBBBO....",
        "......OLGGGGGBBBBKO.....",
        ".....OKGGGGGBBBOGGO.....",
        "....OLLKKOOOOOO.OGO.....",
        "...OLGDDO........O......",
        "..OLGDDO................",
        ".OLGDDO.................",
        "OGGGGO..................",
        ".OOOO...................",
    ),
    # rising: nose-up, hind legs fully straight behind, toes forked
    "rise": (
        "................OLLLO...",
        "..............OOSSCSSO..",
        "............OOLLGGGGGLO.",
        "..........OOLLGGGGGGGGGO",
        "........OOLLGGGGGGGGKKO.",
        ".......OLLGGGGGGGBBBBO..",
        ".....OOKGGGGGGBBBBBKGGO.",
        "...OOLLDOKGGBBBBOOOOGGO.",
        ".OOLLDDO.OOOOOOO....OO..",
        "OLLDDOO.................",
        "OGDODO..................",
        ".OO.O...................",
        "........................",
        "........................",
    ),
    # top of the arc: level, legs trailing, front legs forward-down
    "top": (
        "........................",
        "...............OOO......",
        "..............OLLLO.....",
        "..........OOOOSSCSSOO...",
        "........OOLLLLGGGGGLLO..",
        "......OOLLGGGGGGGGGGGGO.",
        ".OOOOOLLGGGGGGGGGGGKKO..",
        "OLLLLLDDGGGGGGGGBBBBO...",
        "ODDDDOOOOOGGGGBBBBKGGO..",
        "ODODO.....OOOOOOOOGGO...",
        ".O.O..............OO....",
        "........................",
        "........................",
        "........................",
    ),
    # descent: nose-down, front legs reach for the ground, hind legs fold (<)
    "fall": (
        ".....OOOO...............",
        "....OLLLLOOO..OOO.......",
        "...OLGGGGLLLOOLLLOO.....",
        "..OLGGGGGGGGLLSSCSSOO...",
        "..OGGGGGGGGGGGLGGGGGLO..",
        ".OLDKGGGGGGGGGGGGGGGGGO.",
        "OLDDDOKGGGGGGGGGGKKKOO..",
        "ODDKO.OOGGGBBBBBBGKO....",
        "ODGO....OOOOOOOOOOGGO...",
        ".OGGOOO...........OGGO..",
        "..OOGGGO...........OGO..",
        "....OOO.............O...",
        "........................",
        "........................",
    ),
    # touchdown: front feet land first, rump and hind feet still in the air
    "touch": (
        "........................",
        "...OOOO.................",
        "..OLLLLOO...............",
        ".OLGGGGLLOO.....OOO.....",
        ".OGGGGGGGLLOOOOOLLLO....",
        ".OGGGGGGGGGLLLLSSCSSO...",
        "OLKGGGGGGGGGGGGGGGGGLO..",
        "ODDKGGGGGGGGGGGGGGGGGGO.",
        "ODDDKKOGGGGGBBBBBKKOOO..",
        ".ODDGO.OOOGGBBBBGGO.....",
        "..OGGGO...OOOOOOGGO.....",
        "...OOO..........OGGO....",
        "................OGGGO...",
        ".................OOO....",
    ),
    # landing squash: lowest and widest, elbows bent, hind legs back under
    "squash": (
        "........................",
        "........................",
        "........................",
        "........................",
        "..............OOO.......",
        ".............OLLLO......",
        ".......OOOOOOSSCSSO.....",
        ".....OOLLLLLLGGGGGLO....",
        "...OOLLGGGGGGGGGGGGGO...",
        "..OLGGGGGGGGGGGGKKKO....",
        ".OGGGKKKKKKKKKBBBBBO....",
        ".OGKDDDDDDDDDKBBGGO.....",
        "..ODDDGGGGGGGGGOGGGO....",
        "...OOOOOOOOOOOO.OOO.....",
    ),
}

# One hop per cycle: (pose, lift above the ground, columns travelled this
# tick), all in sprite pixels.
_CYCLE: tuple[tuple[str, int, int], ...] = (
    ("sit", 0, 0),
    ("crouch", 0, 0),
    ("crouch", 0, 0),
    ("push", 0, 6),
    ("rise", 3, 1),
    ("top", 6, 6),
    ("fall", 3, 3),
    ("touch", 0, 2),
    ("squash", 0, 1),
    ("crouch", 0, 0),
    ("sit", 0, 0),
)
_TICK_MS = 90
_MAX_LIFT = max(lift for _, lift, _ in _CYCLE)
_HOP_STRIDE = sum(dx for _, _, dx in _CYCLE)
_SPRITE_COLS = len(_SPRITES["sit"][0])
_SPRITE_ROWS = len(_SPRITES["sit"])
# Canvas height = headroom for the highest hop + sprite + one shadow row.
_CANVAS_ROWS = _MAX_LIFT + _SPRITE_ROWS + 1
# Default track: room for a few hops before the frog wraps around.
_TRACK_HOPS = 3
_SHADOW_ALPHA = 70


def _runs(row: str, key: str) -> list[tuple[int, int]]:
    return [(match.start(), len(match.group())) for match in re.finditer(f"{re.escape(key)}+", row)]


def _layer_path(rows: tuple[str, ...], key: str) -> QtGui.QPainterPath:
    path = QtGui.QPainterPath()
    for y, row in enumerate(rows):
        for x, width in _runs(row, key):
            path.addRect(x, y, width, 1)
    return path


@cache
def _sprite_layers(name: str) -> tuple[tuple[QtGui.QColor, QtGui.QPainterPath], ...]:
    """One filled path per colour, built once and shared by every frog."""
    rows = _SPRITES[name]
    used = [key for key in _COLOURS if any(key in row for row in rows)]
    return tuple((QtGui.QColor(_COLOURS[key]), _layer_path(rows, key)) for key in used)


@cache
def _shadow_path(lift: int) -> QtGui.QPainterPath:
    """Ground shadow under the body that narrows as the frog rises."""
    inset = 4 + lift
    path = QtGui.QPainterPath()
    path.addRect(inset, _CANVAS_ROWS - 1, max(2, _SPRITE_COLS - 2 * inset), 1)
    return path


class PixelFrog(QtWidgets.QWidget):
    """Hopping-frog busy indicator. ``start()``/``stop()``; idles sitting still.

    The frog hops rightwards across the widget's width and re-enters from the
    left edge, so a wider layout simply gives it a longer track.
    """

    def __init__(self, parent: QtWidgets.QWidget | None = None, pixel_size: int = 4) -> None:
        super().__init__(parent)
        self._pixel_size = max(1, pixel_size)
        self._step = 0
        self._x = 0  # sprite pixels from the left edge of the track
        self._running = False
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(_TICK_MS)
        self._timer.timeout.connect(self._advance)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Fixed)
        self.setAccessibleName("Working")

    def start(self) -> None:
        self._running = True
        self._sync_timer()

    def stop(self) -> None:
        self._running = False
        self._step = 0
        self._x = 0
        self._sync_timer()
        self.update()

    def is_running(self) -> bool:
        return self._running

    def sizeHint(self) -> QtCore.QSize:  # type: ignore[override]
        cols = _SPRITE_COLS + _TRACK_HOPS * _HOP_STRIDE
        return QtCore.QSize(cols * self._pixel_size, _CANVAS_ROWS * self._pixel_size)

    def minimumSizeHint(self) -> QtCore.QSize:  # type: ignore[override]
        return QtCore.QSize(_SPRITE_COLS * self._pixel_size, _CANVAS_ROWS * self._pixel_size)

    def showEvent(self, event: QtGui.QShowEvent) -> None:  # type: ignore[override]
        super().showEvent(event)
        self._sync_timer()

    def hideEvent(self, event: QtGui.QHideEvent) -> None:  # type: ignore[override]
        super().hideEvent(event)
        # Minimising sends a spontaneous hide that leaves isVisible() True, so
        # stop unconditionally; the restore's show event resyncs.
        self._timer.stop()

    def _sync_timer(self) -> None:
        # A hidden frog (stacked page swapped out, window minimised) must not
        # keep waking the event loop.
        if not (self._running and self.isVisible() and not self.window().isMinimized()):
            self._timer.stop()
            return
        if not self._timer.isActive():
            self._timer.start()

    def _scale(self) -> int:
        # Integer scale keeps every sprite pixel a crisp square.
        return max(1, min(self._pixel_size, self.height() // _CANVAS_ROWS))

    def _track_cols(self) -> int:
        return max(_SPRITE_COLS, self.width() // self._scale())

    def _advance(self) -> None:
        self._step = (self._step + 1) % len(_CYCLE)
        step = _CYCLE[self._step][2]
        self._x += step
        track = self._track_cols()
        # Fully off the right edge -> re-enter from just beyond the left one.
        # Carry at most this tick's step, so a widget narrowed mid-run can't
        # pop the frog in already half-visible.
        if self._x >= track:
            self._x = min(self._x - track, step) - _SPRITE_COLS
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:  # type: ignore[override]
        pose, lift, _ = _CYCLE[self._step]
        scale = self._scale()
        shadow = QtGui.QColor(self.palette().color(QtGui.QPalette.ColorRole.WindowText))
        shadow.setAlpha(_SHADOW_ALPHA)
        painter = QtGui.QPainter(self)
        painter.translate(0, (self.height() - _CANVAS_ROWS * scale) // 2)
        painter.scale(scale, scale)
        painter.translate(self._x, 0)
        painter.fillPath(_shadow_path(lift), shadow)
        painter.translate(0, _MAX_LIFT - lift)
        for colour, path in _sprite_layers(pose):
            painter.fillPath(path, colour)
        painter.end()


__all__ = ["PixelFrog"]
