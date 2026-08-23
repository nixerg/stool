import pytest

QT_AVAILABLE = True
try:
    from PySide6.QtGui import QPainter, QPixmap
    from PySide6.QtWidgets import (
        QApplication,
        QHeaderView,
        QStyle,
        QStyleOptionViewItem,
        QTableWidget,
        QTableWidgetItem,
    )
except Exception:
    QT_AVAILABLE = False


@pytest.fixture(autouse=True)
def _qapp():
    if not QT_AVAILABLE:
        pytest.skip("PySide6 not importable in this environment")
    app = QApplication.instance() or QApplication([])
    yield app


def make_table(qtbot, columns=4, width=600):
    table = QTableWidget(1, columns)
    qtbot.addWidget(table)
    # Shown and pumped, because a hidden widget does not lay its viewport out:
    # section sizes would be measured against a width the table never had.
    table.show()
    resize_table(table, width)
    return table


def resize_table(table, width):
    table.resize(width, 200)
    QApplication.processEvents()


def test_named_columns_become_draggable(qtbot):
    """The whole point: a ResizeToContents section has no handle to grab, so the
    column beside the path could not be given up to it."""
    from ui.tables import make_columns_resizable

    table = make_table(qtbot)
    header = table.horizontalHeader()
    header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)

    make_columns_resizable(table, elastic_column=2, widths={0: 160, 1: 60})

    for column in (0, 1):
        assert header.sectionResizeMode(column) == QHeaderView.ResizeMode.Interactive
    assert header.sectionSize(0) == 160
    assert header.sectionSize(1) == 60


def test_unnamed_columns_are_left_as_the_caller_set_them(qtbot):
    """Button columns stay sized to their buttons. Making them draggable would
    only offer the user a way to clip the buttons."""
    from ui.tables import make_columns_resizable

    table = make_table(qtbot)
    header = table.horizontalHeader()
    header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)

    make_columns_resizable(table, elastic_column=2, widths={0: 160, 1: 60})

    assert header.sectionResizeMode(3) == QHeaderView.ResizeMode.ResizeToContents


def test_the_elastic_column_takes_the_leftover_width(qtbot):
    from ui.tables import make_columns_resizable

    table = make_table(qtbot, columns=3, width=600)
    header = table.horizontalHeader()
    header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
    header.resizeSection(2, 40)

    make_columns_resizable(table, elastic_column=1, widths={0: 160})
    QApplication.processEvents()

    assert header.sectionSize(1) == table.viewport().width() - 160 - 40


def test_dragging_another_column_narrower_widens_the_elastic_one(qtbot):
    """The move the old layout made impossible: trade name width for path width
    without resizing the window."""
    from ui.tables import make_columns_resizable

    table = make_table(qtbot, columns=3)
    header = table.horizontalHeader()
    header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
    header.resizeSection(2, 40)
    make_columns_resizable(table, elastic_column=1, widths={0: 300})
    QApplication.processEvents()
    before = header.sectionSize(1)

    header.resizeSection(0, 100)
    QApplication.processEvents()

    assert header.sectionSize(1) == before + 200


def test_widening_the_table_widens_the_elastic_column_only(qtbot):
    from ui.tables import make_columns_resizable

    table = make_table(qtbot, columns=3, width=600)
    header = table.horizontalHeader()
    header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
    header.resizeSection(2, 40)
    make_columns_resizable(table, elastic_column=1, widths={0: 160})
    QApplication.processEvents()
    before = header.sectionSize(1)

    resize_table(table, 900)

    assert header.sectionSize(0) == 160
    assert header.sectionSize(1) > before


def test_the_columns_always_fill_the_viewport_exactly(qtbot):
    """The invariant a hand-rolled version of this got wrong: reading a
    ResizeToContents column's width while Qt was still about to change it left
    the columns a scrollbar wider than the viewport they sit in, and cells were
    painted off the edge of the table."""
    from ui.tables import make_columns_resizable

    table = make_table(qtbot, columns=4, width=600)
    header = table.horizontalHeader()
    header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
    make_columns_resizable(table, elastic_column=2, widths={0: 160, 1: 60})

    for width in (600, 900, 400):
        resize_table(table, width)
        total = sum(header.sectionSize(column) for column in range(4))
        assert total == table.viewport().width(), f"at table width {width}"


def test_no_focus_rect_delegate_strips_the_focus_state(qtbot):
    from ui.tables import NoFocusRectDelegate

    table = make_table(qtbot)
    option = QStyleOptionViewItem()
    option.state |= QStyle.StateFlag.State_HasFocus
    pixmap = QPixmap(120, 24)
    painter = QPainter(pixmap)
    try:
        NoFocusRectDelegate(table).paint(painter, option, table.model().index(0, 0))
    finally:
        painter.end()

    assert not (option.state & QStyle.StateFlag.State_HasFocus)


def test_a_long_path_stays_on_one_line(qtbot):
    r"""Qt breaks a line after a backslash, so C:\Windows\System32\... wrapped
    straight after the "C:\" -- the row had one line of height and spent it on
    three characters, whatever the column was widened to."""
    from ui.tables import elide_instead_of_wrapping

    table = make_table(qtbot, columns=1, width=340)
    table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
    table.setColumnWidth(0, 300)
    table.setItem(0, 0, QTableWidgetItem(
        r"C:\Windows\System32\DriverStore\FileRepository\sgx_psw.inf\aesm_service.exe"
    ))
    QApplication.processEvents()
    wrapped = table.sizeHintForRow(0)

    elide_instead_of_wrapping(table)
    QApplication.processEvents()

    assert table.sizeHintForRow(0) < wrapped


def test_a_section_heading_carries_its_text_and_a_findable_name(qtbot):
    """The name is what the window and the panel are located by; the weight is
    the whole visual job -- a plain label would sit at the same weight as the
    column headings under it and read as part of the table."""
    from ui.tables import section_heading

    heading = section_heading("Services")
    qtbot.addWidget(heading)

    assert heading.text() == "Services"
    assert heading.objectName() == "section_heading"
    assert "font-weight" in heading.styleSheet()


# -- left-border column resizing -----------------------------------------------
#
# The elastic column sits at the far left and absorbs every width change, so
# Qt's own right-border drag makes a section slide: its left border drifts with
# the mouse. That gesture is switched off here on purpose; a section is resized
# by grabbing a few pixels either side of its LEFT border, and the right border
# holds still while it does.

def make_left_border_table(qtbot):
    """A three-column table shaped like the real ones: elastic name first, two
    draggable columns after it."""
    from ui.tables import left_border_header, make_columns_resizable

    table = QTableWidget(1, 3)
    left_border_header(table)
    qtbot.addWidget(table)
    table.show()
    resize_table(table, 600)
    make_columns_resizable(table, elastic_column=0, widths={1: 160, 2: 60})
    QApplication.processEvents()
    return table


def drag_from(header, x, delta):
    """Press at x on the header, drag by delta pixels, release.

    Sent to the header's viewport -- that is where a real click lands, and the
    scroll-area machinery routes it back to the header's own handlers."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    target = header.viewport()
    y = header.rect().center().y()
    QTest.mousePress(target, Qt.MouseButton.LeftButton, pos=QPoint(x, y))
    QTest.mouseMove(target, QPoint(x + delta, y))
    QTest.mouseRelease(target, Qt.MouseButton.LeftButton, pos=QPoint(x + delta, y))


def test_dragging_a_left_border_widens_the_column_with_its_right_edge_fixed(qtbot):
    """The whole point of the gesture: whatever the left border does, the right
    one holds still, so the column resizes without sliding."""
    table = make_left_border_table(qtbot)
    header = table.horizontalHeader()
    right_edge_before = header.sectionViewportPosition(1) + header.sectionSize(1)

    drag_from(header, header.sectionViewportPosition(1) + 2, -30)

    assert header.sectionSize(1) == 190
    assert header.sectionViewportPosition(1) + header.sectionSize(1) == right_edge_before


def test_narrowing_from_the_left_border_hands_the_width_to_the_elastic_column(qtbot):
    """The freed width has to go somewhere; the elastic column on the far left
    is what takes it, which is what keeps the right border anchored."""
    table = make_left_border_table(qtbot)
    header = table.horizontalHeader()
    stretch_before = header.sectionSize(0)
    right_edge_before = header.sectionViewportPosition(1) + header.sectionSize(1)

    drag_from(header, header.sectionViewportPosition(1) + 2, 25)

    assert header.sectionSize(1) == 135
    assert header.sectionSize(0) == stretch_before + 25
    assert header.sectionViewportPosition(1) + header.sectionSize(1) == right_edge_before


def test_the_line_before_a_column_resizes_it_from_either_side(qtbot):
    """The line between two resizable columns belongs to the right-hand one,
    from both sides of it -- there is no second gesture for the left-hand one
    to collide with."""
    table = make_left_border_table(qtbot)
    header = table.horizontalHeader()

    # From the left column's side of the line.
    boundary = header.sectionViewportPosition(2)
    drag_from(header, boundary - 2, 10)
    assert header.sectionSize(2) == 50
    assert header.sectionSize(1) == 160

    # From the right column's side. Everything to the left moved with the first
    # drag, so the line is read again rather than reused.
    boundary = header.sectionViewportPosition(2)
    drag_from(header, boundary + 2, -15)
    assert header.sectionSize(2) == 65
    assert header.sectionSize(1) == 160


def test_the_sliding_right_border_drag_is_gone(qtbot):
    """A press away from every left-border band must start nothing at all --
    Qt's old right-border resize used to fire from exactly such a spot."""
    table = make_left_border_table(qtbot)
    header = table.horizontalHeader()
    before = tuple(header.sectionSize(c) for c in range(3))

    # Mid-column: half a column away from its own left border and from the
    # next one. (The line just inside the right border is alive again -- it is
    # the next column's left border now, and the either-side test pins that.)
    drag_from(
        header,
        header.sectionViewportPosition(1) + header.sectionSize(1) // 2,
        20,
    )

    assert tuple(header.sectionSize(c) for c in range(3)) == before


def test_the_cursor_grabs_only_over_lines_that_can_move(qtbot):
    """Qt's own hover logic still offers its resize cursor over lines this
    header has made dead -- before the button columns above all. The cursor
    must say grab only where a drag can actually happen."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from ui.tables import left_border_header, make_columns_resizable

    table = QTableWidget(1, 3)
    left_border_header(table)
    qtbot.addWidget(table)
    table.show()
    resize_table(table, 600)
    header = table.horizontalHeader()
    header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
    make_columns_resizable(table, elastic_column=0, widths={1: 160})
    QApplication.processEvents()

    def cursor_at(x):
        QTest.mouseMove(header.viewport(), QPoint(x, header.rect().center().y()))
        return header.viewport().cursor().shape()

    # A live band: the line before a resizable column.
    assert cursor_at(header.sectionViewportPosition(1) + 2) == Qt.CursorShape.SplitHCursor

    # Mid-column, and both sides of the line before the button column: dead.
    mid_column_1 = header.sectionViewportPosition(1) + header.sectionSize(1) // 2
    assert cursor_at(mid_column_1) == Qt.CursorShape.ArrowCursor
    assert cursor_at(header.sectionViewportPosition(2) - 3) == Qt.CursorShape.ArrowCursor
    assert cursor_at(header.sectionViewportPosition(2) + 4) == Qt.CursorShape.ArrowCursor


def test_a_button_column_takes_no_grip_and_gives_none_back(qtbot):
    """ResizeToContents columns hold no text to reveal, so their own lines stay
    dead -- and so does the line before them, which would otherwise hand the
    press back to the interactive neighbour's old right-border grip."""
    from ui.tables import left_border_header, make_columns_resizable

    table = QTableWidget(1, 3)
    left_border_header(table)
    qtbot.addWidget(table)
    table.show()
    resize_table(table, 600)
    header = table.horizontalHeader()
    header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
    make_columns_resizable(table, elastic_column=0, widths={1: 160})
    QApplication.processEvents()
    before = (header.sectionSize(0), header.sectionSize(1), header.sectionSize(2))

    # Inside the button column: no grip of its own.
    assert header._left_border_hit(header.sectionViewportPosition(2) + 6) is None
    drag_from(header, header.sectionViewportPosition(2) + 6, 20)
    assert (header.sectionSize(0), header.sectionSize(1), header.sectionSize(2)) == before

    # On the line itself, from the neighbour's side: the line belongs to the
    # button column, which cannot be resized, so nothing may move.
    drag_from(header, header.sectionViewportPosition(2) - 2, 20)
    assert (header.sectionSize(0), header.sectionSize(1), header.sectionSize(2)) == before
