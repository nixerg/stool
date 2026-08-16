"""Thin-line monochrome icons for the row buttons.

Drawn here rather than taken from QStyle.standardIcon: the standard set is
colourful and heavy — its kill symbol is a red circle that reads as an alarm —
and a row of services is easier to scan when every control is line art of the
same weight. The colour is passed in so the icons follow the palette rather than
assuming a light theme.
"""

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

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
"""

_STROKE_WIDTH = 1.2

# Keeps the strokes off the edges of the box, so nothing is clipped and the
# glyphs line up optically with each other.
_INSET = 3.0
_CROSS_INSET = 1.2


def _draw_stop(painter: QPainter, box: QRectF) -> None:
    painter.drawRect(box)


def _draw_start(painter: QPainter, box: QRectF) -> None:
    path = QPainterPath(QPointF(box.left(), box.top()))
    path.lineTo(QPointF(box.right(), box.center().y()))
    path.lineTo(QPointF(box.left(), box.bottom()))
    path.closeSubpath()
    painter.drawPath(path)


_RESTART_START_ANGLE = 60
_RESTART_SPAN = 280

# As a fraction of the glyph's width. A short arrowhead reads as a nick in the
# arc at 16px rather than as a direction.
_RESTART_ARROW_ARM = 0.42
_RESTART_ARROW_SPREAD = 26


def _draw_restart(painter: QPainter, box: QRectF) -> None:
    # An open circle with an arrowhead on the loose end: a full ring would read
    # as a status light rather than an action.
    painter.drawArc(box, _RESTART_START_ANGLE * 16, _RESTART_SPAN * 16)

    # The arrowhead goes on the end the arc travels towards, splayed either side
    # of the tangent there so it points the way round.
    end_angle = _RESTART_START_ANGLE + _RESTART_SPAN
    radians = math.radians(end_angle)
    tip = QPointF(
        box.center().x() + (box.width() / 2) * math.cos(radians),
        box.center().y() - (box.height() / 2) * math.sin(radians),
    )
    # A solid head rather than two more strokes: at this size an outlined V of
    # the same weight as the arc just reads as a hook on the end of it.
    arm = box.width() * _RESTART_ARROW_ARM
    backwards = end_angle + 90 + 180
    head = QPainterPath(tip)
    for splay in (_RESTART_ARROW_SPREAD, -_RESTART_ARROW_SPREAD):
        direction = math.radians(backwards + splay)
        head.lineTo(
            QPointF(tip.x() + arm * math.cos(direction), tip.y() - arm * math.sin(direction))
        )
    head.closeSubpath()
    painter.fillPath(head, painter.pen().color())


def _draw_cross(painter: QPainter, box: QRectF) -> None:
    # Pulled in from the edges of the box: a cross drawn corner to corner spans
    # its diagonal and so reads as larger than the other glyphs beside it.
    box = box.adjusted(*(_CROSS_INSET, _CROSS_INSET, -_CROSS_INSET, -_CROSS_INSET))
    painter.drawLine(box.topLeft(), box.bottomRight())
    painter.drawLine(box.topRight(), box.bottomLeft())


def _draw_trash(painter: QPainter, box: QRectF) -> None:
    lid_y = box.top() + box.height() * 0.2
    painter.drawLine(QPointF(box.left(), lid_y), QPointF(box.right(), lid_y))

    # The handle above the lid.
    handle = box.width() * 0.25
    painter.drawLine(
        QPointF(box.center().x() - handle, box.top()),
        QPointF(box.center().x() + handle, box.top()),
    )

    # The can itself, tapering slightly towards the bottom.
    taper = box.width() * 0.1
    body = QPainterPath(QPointF(box.left() + taper * 0.5, lid_y))
    body.lineTo(QPointF(box.left() + taper * 1.5, box.bottom()))
    body.lineTo(QPointF(box.right() - taper * 1.5, box.bottom()))
    body.lineTo(QPointF(box.right() - taper * 0.5, lid_y))
    painter.drawPath(body)

    # The two ribs down the inside, which is what makes an outline read as a
    # bin rather than as a bucket or a cup.
    rib_top = lid_y + box.height() * 0.15
    rib_bottom = box.bottom() - box.height() * 0.1
    for offset in (-1, 1):
        x = box.center().x() + offset * box.width() * 0.18
        painter.drawLine(QPointF(x, rib_top), QPointF(x, rib_bottom))


_DRAWERS = {
    "stop": _draw_stop,
    "start": _draw_start,
    "restart": _draw_restart,
    "kill": _draw_cross,
    "dismiss": _draw_cross,
    "remove": _draw_trash,
}


def line_icon(name: str, color: QColor, size: int = ICON_SIZE, ratio: float = 1.0) -> QIcon:
    """Draw one of the named glyphs as a thin outline in `color`.

    `ratio` is the device pixel ratio to render at, so the strokes stay crisp on
    a scaled display."""
    draw = _DRAWERS[name]

    pixmap = QPixmap(int(size * ratio), int(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(color)
    pen.setWidthF(_STROKE_WIDTH)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    draw(painter, QRectF(_INSET, _INSET, size - 2 * _INSET, size - 2 * _INSET))
    painter.end()

    return QIcon(pixmap)
