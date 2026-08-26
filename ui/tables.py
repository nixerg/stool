"""Table behaviour the four tables in this app want the same way, plus the
chrome that frames them."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor, QIcon, QPainter, QPalette
from PySide6.QtWidgets import (
    QAbstractItemDelegate,
    QAbstractItemView,
    QPushButton,
    QHeaderView,
    QLabel,
    QLineEdit,
    QStyle,
    QStyledItemDelegate,
    QTableWidget,
)

from ui.icons import ICON_BUTTON_STYLE, line_icon


def _shifted(base: QColor, toward: QColor, amount: float) -> QColor:
    """`base` moved a fraction of the way toward `toward`."""
    return QColor(
        round(base.red() + (toward.red() - base.red()) * amount),
        round(base.green() + (toward.green() - base.green()) * amount),
        round(base.blue() + (toward.blue() - base.blue()) * amount),
    )


# Nothing in these tables can be selected, so the hover highlight the native styles
# paint under the pointer promises an interaction the row does not have.
CONTROL_TABLE_STYLE = """
QTableWidget::item:hover {
    background: transparent;
}
"""

# The standard push buttons the keyboard walk visits. Windows hides the focus
# rectangle on a button the mouse focused, and never draws one for a frameless
# control -- so a walk that is working would still be invisible. A neutral ring
# in the same grey family as the hover tints marks whichever stop holds focus;
# scoped to :focus only, so idle buttons keep their native look.
CONTROL_BUTTON_STYLE = """
QPushButton:focus:enabled {
    border: 1px solid rgba(127, 127, 127, 170);
    border-radius: 3px;
    background: rgba(127, 127, 127, 40);
}
"""

# Start width for the Status column of both control tables. Sized for the
# services table's "Killed, waiting", the longest status either ever holds --
# the process table only says Running or Not exist, but the two tables sit one
# above the other, and columns that step sideways past each other read as a
# mistake. Draggable after that.
STATUS_COLUMN_WIDTH = 110

# The compact window's status cell: one painted dot, in a column wide enough
# for it and nothing else.
LAMP_COLUMN_WIDTH = 28

# A lamp's diameter in pixels, drawn by LampDelegate. Fixed rather than scaled
# from any font: a text dot needs a giant glyph to be seen, and the giant glyph
# drags every row height up with it. The lamp is the lamp's size; the rows stay
# ordinary.
LAMP_DOT_SIZE = 14


class LampDelegate(QStyledItemDelegate):
    """Paints a compact status cell as a plain disc.

    Colour comes from the item's ForegroundRole -- the same place the old text
    status took its colour from, so the waiting flash (a faded colour) works
    unchanged -- and the tooltip stays on the item too. Whatever text the cell
    holds is deliberately not drawn."""

    def paint(self, painter: QPainter, option, index) -> None:
        data = index.data(Qt.ItemDataRole.ForegroundRole)
        color = data.color() if isinstance(data, QBrush) else data
        if not isinstance(color, QColor):
            # Nothing to lamp with (an unexpected cell): fall back to the
            # ordinary rendering rather than drawing nothing at all.
            super().paint(painter, option, index)
            return

        # The row's own background first -- selection and hover included. Drawn
        # disc-only, this one cell would stay flat while the rest of its row lit
        # up. The item holds no text in this form, so the base paints the
        # background and nothing else.
        super().paint(painter, option, index)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        center = option.rect.center()
        painter.drawEllipse(center, LAMP_DOT_SIZE / 2, LAMP_DOT_SIZE / 2)
        painter.restore()


def close_open_editor(table: QTableWidget) -> None:
    """Drop a rename box left open on `table`.

    Clearing an item's ItemIsEditable stops the *next* edit, not one already
    open: the editor is a live widget sitting over the cell, and Qt leaves it
    there until something closes it. Reverted rather than committed -- switching
    the window's form is not a way to confirm a half-typed name."""
    if table.state() != QAbstractItemView.State.EditingState:
        return
    editor = table.findChild(QLineEdit)
    if editor is not None:
        table.closeEditor(editor, QAbstractItemDelegate.EndEditHint.RevertModelCache)


def dimmed_color(color: QColor) -> QColor:
    """`color` faded to a faint version of itself.

    The flash of a compact lamp whose action is still waiting: the off phase is
    not another colour but the same one seen through frosted glass, so a restart
    never reads as having changed colour mid-wait."""
    faded = QColor(color)
    faded.setAlpha(70)
    return faded


def section_heading(text: str) -> QLabel:
    """A caption naming the table under it.

    Two tables stacked in a splitter, each with column headings of its own,
    read as one long list interrupted by a gap: nothing on screen says the
    controls below the gap act on a different set of things. The caption
    names the group and the splitter handle draws the line between them.

    Weight only, no colour. A pinned colour would have to be picked twice,
    once per theme, and the label already takes the palette's text colour
    the way every other label in the window does."""
    label = QLabel(text)
    label.setObjectName("section_heading")
    label.setStyleSheet("font-weight: 600;")
    return label


class NoFocusRectDelegate(QStyledItemDelegate):
    """Paints cells without the focus rectangle the native styles draw around the
    single cell that was clicked.

    Selecting a row already paints the whole row. The rectangle on top of that
    reads as a second selection nested inside the first.

    The main window and the process panel drop it with setFocusPolicy(NoFocus)
    instead, which they can afford because their rows are never picked with the
    keyboard. The dialogs are pickers, so their tables have to stay focusable and
    the rectangle has to go some other way."""

    def paint(self, painter, option, index) -> None:
        option.state &= ~QStyle.StateFlag.State_HasFocus
        super().paint(painter, option, index)


class LeftBorderHeaderView(QHeaderView):
    """A horizontal header whose resizable sections drag from their LEFT border
    only -- the right border is the anchored one.

    Qt's own gesture drags a section by its right border. With the elastic
    (Stretch) column sitting at the far left and absorbing every change, that
    makes the section slide: its left border drifts along under the mouse while
    the grabbed edge moves, which reads as nonsense. So the native gesture is
    switched off here on purpose, and a left-border one takes its place: grab a
    few pixels either side of a section's left border and THAT border tracks the
    mouse while the right border holds still. It is the same absorption seen
    from the useful end -- shrinking the section hands the width to the stretch
    column on the far left, which nudges every position after it rightward by
    exactly what the left border moved.

    The line between two sections therefore belongs to the right-hand one, from
    both sides; there is no second gesture to collide with. The stretched name
    column has no grabbable line of its own -- it is the absorber, taking what
    the others leave -- and the button columns keep no handles for the same
    reason they stay ResizeToContents.

    This only behaves as described while the stretch column is the leftmost
    visible one -- the anchoring leans on it being the slack absorber."""

    def __init__(self, orientation, parent=None):
        super().__init__(orientation, parent)
        self.setMouseTracking(True)
        # An active left-border drag: (section, x of its left border at press,
        # the section's width at press). None whenever the press missed every
        # grip -- presses are swallowed rather than passed on, so no native
        # resize can start by accident.
        self._left_drag = None

    def _grip_width(self) -> int:
        """How close to a border a press has to land, matching Qt's old grips."""
        return self.style().pixelMetric(QStyle.PixelMetric.PM_HeaderGripMargin, None, self)

    def _left_border_hit(self, x: int) -> int | None:
        """The interactive section whose LEFT border x sits within grip range of,
        on either side of the line -- the band around a boundary is one target."""
        grip = self._grip_width()
        for v in range(self.count()):
            section = self.logicalIndex(v)
            left = self.sectionViewportPosition(section)
            if left - grip > x:
                break
            if (
                abs(x - left) <= grip
                and self.sectionResizeMode(section) == QHeaderView.ResizeMode.Interactive
            ):
                return section
        return None

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            # Swallowed whether or not a grip was hit: handing misses back to Qt
            # would let its right-border resize start, and that gesture is gone.
            section = self._left_border_hit(int(event.position().x()))
            if section is not None:
                self._left_drag = (section, int(event.position().x()), self.sectionSize(section))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        x = int(event.position().x())
        if self._left_drag is not None:
            # Moving the left border by (x - origin) changes the width by the
            # negative of that: the right border is the fixed one here.
            section, origin, width = self._left_drag
            self.resizeSection(section, max(width - (x - origin), self.minimumSectionSize()))
            event.accept()
            return
        super().mouseMoveEvent(event)
        # Qt's own move handler still shapes the cursor for its old right-border
        # grips -- including lines this header has made dead, such as the ones
        # around the button columns, where nothing can drag. It writes to the
        # viewport, so the answer goes there too and lands after it: split
        # arrows over a live band, plain arrow anywhere else.
        self.viewport().setCursor(
            Qt.CursorShape.SplitHCursor
            if self._left_border_hit(x) is not None
            else Qt.CursorShape.ArrowCursor
        )

    def mouseReleaseEvent(self, event) -> None:
        if self._left_drag is not None:
            self._left_drag = None
            event.accept()
            return
        super().mouseReleaseEvent(event)


def left_border_header(table) -> LeftBorderHeaderView:
    """Swap `table`'s horizontal header for the left-border one, so its draggable
    columns resize from their left border with the right one anchored. Call
    before the table is used -- replacing the header later would drop whatever
    the old one was told."""
    header = LeftBorderHeaderView(Qt.Orientation.Horizontal, table)
    table.setHorizontalHeader(header)
    return header


def make_columns_resizable(table, elastic_column: int, widths: dict) -> None:
    """Give the named columns a drag handle and a starting width, leaving one
    column stretched to absorb whatever they do not use.

    The stretched column was never the problem: a Stretch section fills the width
    correctly, it just cannot be dragged. What made a long path unreadable was the
    columns *beside* it being ResizeToContents, which sizes them to the widest
    value on the machine and is equally undraggable. Interactive gives those a
    handle, and Qt re-stretches the elastic column as they move -- so trading name
    width for path width no longer needs the window resized.

    Columns not named here are left exactly as the caller set them. The button
    columns stay sized to their contents on purpose: they hold no text to reveal,
    and dragging one narrow would only clip the buttons.
    """
    header = table.horizontalHeader()
    header.setSectionResizeMode(elastic_column, QHeaderView.ResizeMode.Stretch)
    for column, width in widths.items():
        header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
        header.resizeSection(column, width)


def interactive_column_widths(table) -> dict[str, int]:
    """The widths worth remembering, keyed by heading text.

    Only Interactive sections are collected. The stretched name column refills
    with whatever the others leave, and the button columns size themselves to
    their contents -- persisting either would save a number that describes this
    window's width rather than anything the user chose. Keyed by heading text
    rather than index, so inserting or reordering a column later cannot quietly
    hand one column's saved width to another.
    """
    header = table.horizontalHeader()
    widths = {}
    for column in range(table.columnCount()):
        if header.sectionResizeMode(column) != QHeaderView.ResizeMode.Interactive:
            continue
        widths[header.model().headerData(column, Qt.Orientation.Horizontal)] = (
            header.sectionSize(column)
        )
    return widths


def restore_column_widths(table, saved: dict[str, int]) -> None:
    """Put saved widths back on the draggable columns.

    Entries naming no column this table has -- a heading renamed or dropped
    since the config was written -- are skipped, leaving those columns at their
    defaults rather than misapplying someone else's width."""
    header = table.horizontalHeader()
    for column in range(table.columnCount()):
        if header.sectionResizeMode(column) != QHeaderView.ResizeMode.Interactive:
            continue
        heading = header.model().headerData(column, Qt.Orientation.Horizontal)
        if heading in saved:
            table.setColumnWidth(column, saved[heading])


def elide_instead_of_wrapping(table) -> None:
    r"""Keep long cell text on one line, cut off at the right-hand edge.

    Qt wraps cell text by default, and its line breaker treats a backslash as a
    break opportunity -- so C:\Windows\System32\... breaks straight after the
    "C:\". The row has room for one line, spends it on those three characters,
    and hides the rest on a second line it never draws. Widening the column does
    not help: the break is still there, so the cell shows "C:\" however much
    space it is given.

    With wrapping off the text is elided instead, which is what the column width
    was chosen for, and the tooltip carries the part that did not fit.
    """
    table.setWordWrap(False)


# -- row buttons ---------------------------------------------------------------
#
# Both control tables end their rows with the same square frameless glyph
# buttons, and both size a PID column around one of them.

# Square, because the buttons are frameless: the hover tint *is* the button as far
# as the eye is concerned, and a wide flat rectangle around a square glyph reads as
# a stray highlight rather than as the glyph lighting up. Kept under the 30px row
# height so the tint never touches the row above or below.
ROW_BUTTON_SIZE = 24

# Buttons stand this far apart, and the same distance in from the edges of the cell
# they sit in. The gap is what keeps one button's hover tint from reading as part of
# its neighbour, so the cell boundary needs it just as much as the space between two
# buttons does.
ROW_BUTTON_GAP = 6

# Windows PIDs are well under six digits, and their column is sized to fit that
# many so the number never has to be elided.
PID_DIGITS = 6
PID_CELL_PADDING = 16


def tinted_icon(widget, name: str) -> QIcon:
    """A row-button glyph in the widget's palette text colour, so the icons stay
    legible if the system switches to a dark theme."""
    return line_icon(
        name, widget.palette().color(QPalette.ColorRole.Text), ratio=widget.devicePixelRatio()
    )


def row_icon_button(host, object_name: str, icon_name: str, tooltip: str) -> QPushButton:
    """One frameless row button carrying a tinted glyph."""
    button = QPushButton()
    button.setObjectName(object_name)
    button.setIcon(tinted_icon(host, icon_name))
    button.setToolTip(tooltip)
    button.setFixedSize(ROW_BUTTON_SIZE, ROW_BUTTON_SIZE)
    button.setStyleSheet(ICON_BUTTON_STYLE)
    return button


def pid_column_width(table) -> int:
    """Room for the widest PID Windows hands out, plus the kill button and the
    insets on either side of the pair."""
    return (
        table.fontMetrics().horizontalAdvance("0" * PID_DIGITS)
        + ROW_BUTTON_SIZE
        + 2 * ROW_BUTTON_GAP
        + PID_CELL_PADDING
    )


def set_item_text_silently(table, item, text: str) -> None:
    """Write to an item without the change coming back round as an edit."""
    table.blockSignals(True)
    item.setText(text)
    table.blockSignals(False)
