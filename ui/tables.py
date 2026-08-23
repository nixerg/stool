"""Table behaviour the four tables in this app want the same way, plus the
chrome that frames them."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPalette
from PySide6.QtWidgets import (
    QPushButton,
    QHeaderView,
    QLabel,
    QStyle,
    QStyledItemDelegate,
)

from ui.icons import ICON_BUTTON_STYLE, line_icon


def _shifted(base: QColor, toward: QColor, amount: float) -> QColor:
    """`base` moved a fraction of the way toward `toward`."""
    return QColor(
        round(base.red() + (toward.red() - base.red()) * amount),
        round(base.green() + (toward.green() - base.green()) * amount),
        round(base.blue() + (toward.blue() - base.blue()) * amount),
    )


def header_style(palette: QPalette) -> str:
    """A flat header disappears into the rows. This lifts it off them without
    turning it into a band of colour: a few shades off the row background, and a
    line under it to seat the table.

    Derived from the palette rather than pinned, so it follows a dark theme the
    way the row icons do. A hardcoded light grey would leave the near-white text
    a dark theme supplies sitting on it, unreadable."""
    base = palette.base().color()
    text = palette.text().color()
    return f"""
QHeaderView::section {{
    background-color: {_shifted(base, text, 0.14).name()};
    border: none;
    border-bottom: 1px solid {_shifted(base, text, 0.35).name()};
    padding: 4px;
}}
"""


# Nothing in these tables can be selected, so the hover highlight the native styles
# paint under the pointer promises an interaction the row does not have.
CONTROL_TABLE_STYLE = """
QTableWidget::item:hover {
    background: transparent;
}
"""

# Start width for the Status column of both control tables. Sized for the
# services table's "Killed, waiting", the longest status either ever holds --
# the process table only says Running or Not exist, but the two tables sit one
# above the other, and columns that step sideways past each other read as a
# mistake. Draggable after that.
STATUS_COLUMN_WIDTH = 110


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


class TwoSidedHeaderView(QHeaderView):
    """A horizontal header whose interactive sections can be resized from their
    left border as well as their right one.

    Dragging a section's right border moves that border -- but since the elastic
    (Stretch) column sits at the far left and absorbs every change, the
    section's *left* border drifts too, and the whole column slides under the
    drag. Grabbing a section a few pixels inside its LEFT border does the
    opposite: the left border tracks the mouse and the right border holds still.
    It is the same absorption seen from the other end -- shrinking the section
    hands the width to the stretch column on the far left, which nudges every
    position after it rightward by exactly what the left border moved.

    A boundary between two resizable columns therefore serves both: pressing on
    the left column's side of the line gives the classic drag of that column,
    pressing on the right column's side resizes the right-hand one in place.

    This only behaves as described while the stretch column is the leftmost
    visible one -- the anchoring leans on it being the slack absorber."""

    def __init__(self, orientation, parent=None):
        super().__init__(orientation, parent)
        self.setMouseTracking(True)
        # An active left-border drag: (section, x of its left border at press,
        # the section's width at press). None whenever the mouse is doing
        # anything else -- Qt's own grips stay fully in charge then.
        self._left_drag = None
        self._cursor_ours = False

    def _grip_width(self) -> int:
        """How close to a border a press has to land, matching Qt's own grips."""
        return self.style().pixelMetric(QStyle.PixelMetric.PM_HeaderGripMargin, None, self)

    def _left_border_hit(self, x: int) -> int | None:
        """The interactive section whose LEFT border x sits within grip range of."""
        grip = self._grip_width()
        for v in range(self.count()):
            section = self.logicalIndex(v)
            left = self.sectionViewportPosition(section)
            if left - grip > x:
                break
            if (
                0 <= x - left <= grip
                and self.sectionResizeMode(section) == QHeaderView.ResizeMode.Interactive
            ):
                return section
        return None

    def mousePressEvent(self, event) -> None:
        x = int(event.position().x())
        if event.button() == Qt.MouseButton.LeftButton:
            section = self._left_border_hit(x)
            if section is not None:
                self._left_drag = (section, x, self.sectionSize(section))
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
        # Qt has just shaped the cursor for its own right-side grips; shape it
        # for ours without taking theirs back away from them.
        if self._left_border_hit(x) is not None:
            self.setCursor(Qt.CursorShape.SplitHCursor)
            self._cursor_ours = True
        elif self._cursor_ours:
            self.unsetCursor()
            self._cursor_ours = False

    def mouseReleaseEvent(self, event) -> None:
        if self._left_drag is not None:
            self._left_drag = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:
        if self._cursor_ours:
            self.unsetCursor()
            self._cursor_ours = False
        super().leaveEvent(event)


def two_sided_header(table) -> TwoSidedHeaderView:
    """Swap `table`'s horizontal header for the two-sided one, so its draggable
    columns can be resized from either border. Call before the table is used --
    replacing the header later would drop whatever the old one was told."""
    header = TwoSidedHeaderView(Qt.Orientation.Horizontal, table)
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
