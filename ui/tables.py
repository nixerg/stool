"""Table behaviour the four tables in this app want the same way, plus the
chrome that frames them."""

from PySide6.QtWidgets import QHeaderView, QLabel, QStyle, QStyledItemDelegate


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
