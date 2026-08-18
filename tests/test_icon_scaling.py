"""How the row glyphs are scaled, not how they look.

The artwork itself is a ready-made asset and is deliberately untested. What is
tested here is our own code: rendering at a device pixel ratio must produce the
same glyph at a higher resolution, not a magnified crop of it.
"""

import os

import pytest

QT_AVAILABLE = True
try:
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QApplication
except Exception:
    QT_AVAILABLE = False


@pytest.fixture(autouse=True)
def _qapp():
    if not QT_AVAILABLE:
        pytest.skip("PySide6 not importable in this environment")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    yield app


def _inked_band(pixmap):
    """The first and last rows carrying ink, as a fraction of the pixmap's height,
    so the answer is comparable across resolutions."""
    image = pixmap.toImage()
    height = image.height()
    rows = [
        y
        for y in range(height)
        for x in range(image.width())
        if image.pixelColor(x, y).alpha() > 40
    ]
    assert rows, "the glyph rendered as nothing at all"
    return min(rows) / height, max(rows) / height


@pytest.mark.parametrize("ratio", [1.5, 2.0])
def test_a_scaled_glyph_keeps_the_shape_it_has_at_ratio_one(ratio):
    from ui.icons import ICON_SIZE, _res_dir, _tinted

    path = os.path.join(_res_dir(), "start.png")
    colour = QColor("#204080").rgba()

    plain = _tinted(path, colour, ICON_SIZE, 1.0)
    scaled = _tinted(path, colour, ICON_SIZE, ratio)

    assert scaled.width() == int(ICON_SIZE * ratio)
    assert scaled.devicePixelRatio() == ratio
    # Without the source pixmap carrying the same ratio, the glyph is drawn
    # `ratio` times too big and clipped, which lands the ink far down the box.
    plain_top, plain_bottom = _inked_band(plain)
    scaled_top, scaled_bottom = _inked_band(scaled)
    assert scaled_top == pytest.approx(plain_top, abs=0.04)
    assert scaled_bottom == pytest.approx(plain_bottom, abs=0.04)


def test_an_unknown_glyph_name_is_rejected():
    """The name comes from our own call sites, so a typo should fail loudly rather
    than render a blank button."""
    from ui.icons import line_icon

    with pytest.raises(KeyError):
        line_icon("no-such-glyph", QColor("#204080"))


def test_a_missing_asset_says_so_instead_of_rendering_nothing(monkeypatch, tmp_path):
    """Qt hands back a null pixmap rather than raising, which paints as a blank
    button -- the exact way a mispackaged build fails, and it must not be silent."""
    import ui.icons

    monkeypatch.setattr(ui.icons, "_res_dir", lambda: str(tmp_path))
    ui.icons._tinted.cache_clear()

    with pytest.raises(FileNotFoundError, match="stop.png"):
        ui.icons.line_icon("stop", QColor("#204080"))

    ui.icons._tinted.cache_clear()
