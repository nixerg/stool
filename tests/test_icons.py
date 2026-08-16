import os

import pytest

QT_AVAILABLE = True
try:
    from PySide6.QtCore import QSize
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


_NAMES = ("stop", "start", "restart", "kill", "remove", "dismiss")


@pytest.mark.parametrize("name", _NAMES)
def test_every_icon_draws_something(name):
    from ui.icons import ICON_SIZE, line_icon

    icon = line_icon(name, QColor("black"))

    assert icon.isNull() is False
    pixmap = icon.pixmap(QSize(ICON_SIZE, ICON_SIZE))
    assert pixmap.isNull() is False

    image = pixmap.toImage()
    painted = sum(
        1
        for y in range(image.height())
        for x in range(image.width())
        if image.pixelColor(x, y).alpha() > 0
    )
    assert painted > 0, f"the {name} icon is blank"


@pytest.mark.parametrize("name", _NAMES)
def test_icons_are_transparent_outside_the_glyph(name):
    """They sit on the row background, so the corners must not be filled."""
    from ui.icons import ICON_SIZE, line_icon

    image = line_icon(name, QColor("black")).pixmap(QSize(ICON_SIZE, ICON_SIZE)).toImage()

    assert image.pixelColor(0, 0).alpha() == 0


@pytest.mark.parametrize("name", _NAMES)
def test_icons_are_drawn_in_the_requested_colour(name):
    """The colour comes from the palette, so the icons follow a dark theme."""
    from ui.icons import ICON_SIZE, line_icon

    color = QColor("#204080")
    image = line_icon(name, color).pixmap(QSize(ICON_SIZE, ICON_SIZE)).toImage()

    # Only the solid core of a stroke is checked, and only within a tolerance:
    # the pixmap is stored premultiplied, which rounds each channel by a step,
    # and an antialiased diagonal never covers a pixel completely.
    solid = [
        image.pixelColor(x, y)
        for y in range(image.height())
        for x in range(image.width())
        if image.pixelColor(x, y).alpha() > 150
    ]
    assert solid, f"the {name} icon has no solid strokes to check"
    for pixel in solid:
        for drawn, wanted in zip(
            (pixel.red(), pixel.green(), pixel.blue()),
            (color.red(), color.green(), color.blue()),
        ):
            assert abs(drawn - wanted) <= 2, f"the {name} icon is not drawn in {color.name()}"


@pytest.mark.parametrize("name", _NAMES)
def test_icons_are_line_art_rather_than_filled_shapes(name):
    """Thin strokes, not solid blocks: no more than a third of the box is inked."""
    from ui.icons import ICON_SIZE, line_icon

    image = line_icon(name, QColor("black")).pixmap(QSize(ICON_SIZE, ICON_SIZE)).toImage()

    total = image.width() * image.height()
    inked = sum(
        1
        for y in range(image.height())
        for x in range(image.width())
        if image.pixelColor(x, y).alpha() > 0
    )
    assert inked < total / 3, f"the {name} icon is filled in, not drawn in lines"


def test_unknown_icon_name_is_rejected():
    from ui.icons import line_icon

    with pytest.raises(KeyError):
        line_icon("nonsense", QColor("black"))
