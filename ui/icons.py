"""The row-button glyphs, loaded from the PNGs in res/.

They are tinted to a colour the caller passes in rather than used as they are:
the assets are black on transparent, and would disappear if the system switched
to a dark theme. Tinting keeps them following the palette the way the drawn
icons they replaced did.
"""

import os
import sys
from functools import lru_cache

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap

ICON_SIZE = 16

# The buttons these glyphs sit on. A raised button frame around every icon turns
# a row into a strip of chrome; drawing only the glyph keeps the row as line art,
# and the hover tint is what says it can be clicked.
ICON_BUTTON_STYLE = """
QPushButton {
    border: none;
    background: transparent;
}
QPushButton:hover:enabled {
    background: rgba(127, 127, 127, 60);
    border-radius: 4px;
}
QPushButton:pressed:enabled {
    background: rgba(127, 127, 127, 110);
    border-radius: 4px;
}
QPushButton:focus:enabled {
    background: rgba(127, 127, 127, 110);
    border-radius: 4px;
}
"""

_FILES = {
    "stop": "stop.png",
    "start": "start.png",
    "restart": "refresh.png",
    "kill": "close.png",
    "dismiss": "close.png",
    "remove": "trash.png",
    "folder": "folder.png",
    "branch_open": "branch-open.png",
    "branch_closed": "branch-closed.png",
}


def _res_dir() -> str:
    """Where the icon files live.

    PyInstaller unpacks bundled data to a temporary directory and points
    sys._MEIPASS at it; from source they sit in res/ at the project root."""
    bundled = getattr(sys, "_MEIPASS", None)
    if bundled is not None:
        return os.path.join(bundled, "res")
    package_dir = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(package_dir), "res")


@lru_cache(maxsize=None)
def _tinted(path: str, rgba: int, size: int, ratio: float) -> QPixmap:
    """Cached because every row asks for the same handful of glyphs, and each one
    costs a file read and a rescale."""
    source = QPixmap(path)
    if source.isNull():
        # Qt returns a null pixmap rather than raising, and a null one paints
        # nothing at all -- so without this a mispackaged build shows blank
        # buttons and says nothing about why.
        raise FileNotFoundError(f"Icon asset is missing or unreadable: {path}")

    pixels = max(1, int(size * ratio))
    scaled = source.scaled(
        pixels,
        pixels,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    # The painter below works in logical units. Without this the source counts
    # as `pixels` logical units wide instead of `size`, and the glyph is drawn
    # `ratio` times too large and cropped to the target -- invisible at ratio 1,
    # so only a scaled display shows it.
    scaled.setDevicePixelRatio(ratio)

    tinted = QPixmap(scaled.size())
    tinted.setDevicePixelRatio(ratio)
    tinted.fill(Qt.GlobalColor.transparent)
    painter = QPainter(tinted)
    painter.drawPixmap(0, 0, scaled)
    # Keeps the glyph's shape and replaces its colour.
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    # rect() is in device pixels while the painter is in logical ones, so this
    # over-covers at ratio > 1. Deliberate: SourceIn masks the fill to the glyph,
    # and over-covering cannot clip it the way an under-sized rect would.
    painter.fillRect(tinted.rect(), QColor.fromRgba(rgba))
    painter.end()
    return tinted


def line_icon(name: str, color: QColor, size: int = ICON_SIZE, ratio: float = 1.0) -> QIcon:
    """One of the named glyphs, tinted `color`.

    `ratio` is the device pixel ratio to render at, so the glyph stays crisp on
    a scaled display."""
    path = os.path.join(_res_dir(), _FILES[name])
    return QIcon(_tinted(path, color.rgba(), size, ratio))
