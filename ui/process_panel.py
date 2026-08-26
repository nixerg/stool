"""The processes table: sources the user watches, and their running instances.

Kept out of MainWindow, which is already long. The panel owns its table, its
rendering and (from Task 8) its dialog and config writes; the window hands it
poll results and listens for `changed`."""

import logging
import os
import subprocess
from typing import Optional

from PySide6.QtCore import QRect, QEvent, Qt, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QStyle,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from config import (
    ConfigError,
    ProcessConfig,
    append_processes_to_config,
    remove_process_from_config,
    update_process_display_name,
)
from process_manager import ProcessInfo, ProcessStatus, normalized_path
from ui.add_process_dialog import AddProcessDialog
from ui.tables import (
    CONTROL_BUTTON_STYLE,
    close_open_editor,
    LampDelegate,
    LAMP_COLUMN_WIDTH,
    ROW_BUTTON_GAP,
    ROW_BUTTON_SIZE,
    STATUS_COLUMN_WIDTH,
    elide_instead_of_wrapping,
    interactive_column_widths,
    make_columns_resizable,
    pid_column_width,
    restore_column_widths,
    row_icon_button,
    section_heading,
    set_item_text_silently,
    left_border_header,
)
from worker import ActionWorker

_NAME_COL, _PID_COL, _STATUS_COL, _ACTIONS_COL, _REMOVE_COL = 0, 1, 2, 3, 4

_STATUS_COLORS = {
    ProcessStatus.RUNNING: QColor("green"),
    # The same grey a service that is not installed gets: both mean "there is
    # nothing here to act on".
    ProcessStatus.NOT_EXIST: QColor("gray"),
}

_KILL_TOOLTIP = "Kill this process"
_REVEAL_TOOLTIP = "Open this executable's folder in Explorer"
_EXPAND_TOOLTIP = "Show this source's other instances"
_COLLAPSE_TOOLTIP = "Show only the oldest instance"

# In the compact window the PID cell keeps only its kill button, so the column
# shrinks to exactly the button and the insets either side of it.
_COMPACT_PID_COLUMN_WIDTH = ROW_BUTTON_SIZE + 2 * ROW_BUTTON_GAP

# The space between a name and the instance count drawn after it. Wide enough
# that the count reads as its own mark rather than part of the name, narrow
# enough that it still reads as belonging to that name.
_COUNT_GAP = 6

# A row is identified by its source and the PID in it; None is the placeholder.
RowKey = tuple[str, Optional[int]]

# The viewport events that carry a mouse position the toggle cares about.
_MOUSE_EVENTS = (
    QEvent.Type.MouseButtonPress,
    QEvent.Type.MouseButtonRelease,
    QEvent.Type.MouseButtonDblClick,
    QEvent.Type.MouseMove,
)


def reveal_in_explorer(path: str) -> None:
    """Show `path` selected in a Windows Explorer window.

    /select wants one argument with the comma and no space, and a path spelled
    with backslashes -- a forward-slashed spelling opens something else entirely
    -- so the configured spelling is normalised first. Popen rather than run():
    explorer returns before any window exists (and reports odd exit codes even
    when it succeeds), and blocking the UI thread on it would only stall the
    table."""
    subprocess.Popen(["explorer", f"/select,{os.path.normpath(path)}"])


class _NameCellDelegate(QStyledItemDelegate):
    """Paints a group's instance count after its name.

    The count is drawn rather than being a widget: a cell widget on the name
    column would make Qt refuse to open the in-place rename editor at all,
    since a widget-owned index is not editable. Input for the drawn control is
    answered by the panel's viewport event filter.

    Nothing is reserved ahead of the name. The count says a group is there, and
    where it sits depends on the name it follows -- so the panel owns the
    geometry (`group_count_rect`) and this only draws where it is told, which
    is what keeps clicks landing exactly on what is painted."""

    HOVER_TINT = QColor(127, 127, 127, 60)

    def __init__(self, panel):
        super().__init__(panel)
        self._panel = panel

    def paint(self, painter, option, index) -> None:
        row = index.row()
        rect = self._panel.group_count_rect(row)
        if rect is None:
            super().paint(painter, option, index)
            return

        # The name first, in the width the count leaves it: handing Qt the
        # narrowed rect is what makes it elide a long name *before* the count
        # rather than over it.
        name_option = QStyleOptionViewItem(option)
        name_option.rect.adjust(0, 0, -(rect.width() + _COUNT_GAP), 0)
        super().paint(painter, name_option, index)

        # The hover tint is what says the count is clickable, matching the
        # stylesheet the real row buttons get.
        if self._panel._hover == (row, True):
            painter.fillRect(rect, self.HOVER_TINT)
        painter.save()
        # Dimmed against the name: a readout of the group, not part of what the
        # user named it.
        color = QColor(option.palette.color(QPalette.ColorRole.Text))
        color.setAlpha(150)
        painter.setPen(color)
        painter.drawText(
            rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self._panel.group_count_text(row),
        )
        painter.restore()


class ProcessPanel(QWidget):
    """Renders tracked processes and emits `changed` when the window should
    re-poll — after an add, a removal, or a kill."""

    changed = Signal()
    # The visible rows changed without the data changing -- a group folded or
    # unfolded. Separate from `changed` on purpose: it must not trigger a
    # re-poll, but the window still has to relay its Tab walk over the row
    # buttons that came and went.
    rows_changed = Signal()

    def __init__(
        self,
        controller,
        processes: list[ProcessConfig],
        config_path: str,
        refresh_interval_seconds: float,
        parent=None,
    ):
        super().__init__(parent)
        self._controller = controller
        self._processes = processes
        self._config_path = config_path
        self._refresh_interval_seconds = refresh_interval_seconds
        self._logger = logging.getLogger("service_control")

        # The rows currently on screen, in table order.
        self._rows: list[RowKey] = []
        # Last poll's instances, keyed by normalised path.
        self._groups: dict[str, list[ProcessInfo]] = {}
        # Sources currently unfolded to all their instances. Session-only view
        # state: never written to the config, and dropped on close with the rest
        # of the panel.
        self._expanded: set[str] = set()
        # PIDs with a kill in flight.
        self._busy_pids: set = set()
        self._workers: list = []
        # Where the pointer last was, as (row, inside-the-toggle): the painted
        # toggle's hover tint needs it, the way a real button gets one free.
        self._hover = (None, False)
        # Set between a press that hit the toggle and its release: the release
        # (and any double click in between) belongs to the toggle and must not
        # reach the table as an edit attempt or a selection.
        self._press_swallowed = False
        # The compact window renders statuses as lamps and hides its chrome; the
        # widths the draggable columns had in the full form are stashed here for
        # the trip back. The lamp delegate is parented to the panel -- the table
        # does not exist yet this early.
        self._compact = False
        self._full_column_widths: dict[int, int] = {}
        self._lamp_delegate = LampDelegate(self)

        self._build_ui()
        self._render()

    # -- construction --

    def _build_ui(self) -> None:
        self.table = QTableWidget(0, 5)
        # Left-border resizing only, same as the services table.
        left_border_header(self.table)
        self.table.setHorizontalHeaderLabels(["Name", "PID", "Status", "Actions", ""])
        # Both button columns size themselves to their contents: they hold no
        # text to reveal, and dragging one narrow would only clip the buttons.
        for column in (_ACTIONS_COL, _REMOVE_COL):
            self.table.horizontalHeader().setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        # Name takes what the others leave, and both text columns are draggable.
        # The PID cells hold widgets, and ResizeToContents measures items only, so
        # that column gets an explicit width rather than shrinking onto the word
        # "PID" and clipping the number.
        elide_instead_of_wrapping(self.table)
        make_columns_resizable(
            self.table,
            elastic_column=_NAME_COL,
            widths={_PID_COL: pid_column_width(self.table), _STATUS_COL: STATUS_COLUMN_WIDTH},
        )
        self.table.horizontalHeader().setHighlightSections(False)
        # Held open from the first frame: a bar that appears only when rows
        # outgrow the window shrinks the viewport by its width as it arrives,
        # shoving every column sideways -- most visibly when unfolding a group
        # adds half of its rows in one click.
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        # The name text starts after the toggle zone, which the delegate also
        # paints (see the delegate).
        self.table.setItemDelegateForColumn(_NAME_COL, _NameCellDelegate(self))
        # The painted toggle's input arrives at the viewport; the panel filters
        # it into clicks, hover tints and tooltips (see eventFilter).
        self.table.viewport().setMouseTracking(True)
        self.table.viewport().installEventFilter(self)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.DoubleClicked)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.itemChanged.connect(self._on_item_changed)

        add_row = QHBoxLayout()
        self.add_process_button = QPushButton("+  Add Process")
        self.add_process_button.setToolTip("Add a running process to this list")
        # Same visible focus ring as the services panel's buttons: the Tab
        # walk stops here, and Windows hides mouse-initiated focus rectangles.
        self.add_process_button.setStyleSheet(CONTROL_BUTTON_STYLE)
        self.add_process_button.clicked.connect(self._on_add_process_clicked)
        add_row.addWidget(self.add_process_button)
        add_row.addStretch()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        # Under the splitter's rule: the line ends the services section, the
        # caption opens this one. Kept as an attribute: the compact form drops
        # the caption entirely -- two lists, one above the other, name
        # themselves.
        self.caption = section_heading("Processes")
        layout.addWidget(self.caption)
        layout.addWidget(self.table)
        layout.addLayout(add_row)

    # -- public API --

    def tracked(self) -> list[ProcessConfig]:
        return self._processes

    def apply_poll(self, groups: dict[str, list[ProcessInfo]]) -> None:
        self._groups = dict(groups)
        self._render()

    def saved_column_widths(self) -> dict[str, int]:
        """This table's draggable column widths, for the window to persist into
        this table's own config section."""
        return interactive_column_widths(self.table)

    def restore_column_widths(self, saved: dict[str, int]) -> None:
        """Put widths saved by a previous session back on the draggable columns."""
        restore_column_widths(self.table, saved)

    def set_compact(self, compact: bool) -> None:
        """Switch the panel between the full form's table and the compact one.

        The compact window shows each source as name, status lamp and kill
        button only: no PID readout (the kill button keeps its cell), no folder
        or trash buttons, and none of the chrome -- Add Process and the column
        headings. Grouping is untouched: the painted instance count still folds
        and unfolds on a click, exactly as in the full form. Renaming does not
        come along: the small window has nothing to type into."""
        if compact == self._compact:
            return

        # Before anything moves: a rename box open right now belongs to the form
        # being left, and the table underneath is about to stop accepting edits.
        close_open_editor(self.table)

        if compact:
            # The user may have dragged these; give them back verbatim later.
            self._full_column_widths = {
                _PID_COL: self.table.columnWidth(_PID_COL),
                _STATUS_COL: self.table.columnWidth(_STATUS_COL),
            }
        self._compact = compact

        self.caption.setVisible(not compact)
        self.add_process_button.setVisible(not compact)
        # The compact window's status cell is a painted disc, not text: the
        # delegate draws it from the item's ForegroundRole and ignores whatever
        # words are there. Rows keep their ordinary height -- nothing typed in
        # the cell can grow them.
        self.table.setItemDelegateForColumn(
            _STATUS_COL, self._lamp_delegate if compact else None
        )
        self.table.horizontalHeader().setVisible(not compact)
        self.table.setColumnHidden(_ACTIONS_COL, compact)
        self.table.setColumnHidden(_REMOVE_COL, compact)

        if compact:
            self.table.setColumnWidth(_PID_COL, _COMPACT_PID_COLUMN_WIDTH)
            self.table.setColumnWidth(_STATUS_COL, LAMP_COLUMN_WIDTH)
        else:
            widths = self._full_column_widths
            self.table.setColumnWidth(
                _PID_COL, widths.get(_PID_COL, pid_column_width(self.table))
            )
            self.table.setColumnWidth(
                _STATUS_COL, widths.get(_STATUS_COL, STATUS_COLUMN_WIDTH)
            )

        # _refresh_row owns every visibility this mode touches -- lamps, pid
        # labels, the source-level buttons -- so one pass over the rows lands it.
        for row in range(self.table.rowCount()):
            self._refresh_row(row)

    def row_action_buttons(self) -> list[QWidget]:
        """Per-row buttons in reading order for the window's Tab walk: kill,
        then the folder button, then the trash, row by row. The painted group
        toggle is not a widget, so it has no slot in the chain -- it stays a
        pointer-only control."""
        buttons: list[QWidget] = []
        for row in range(self.table.rowCount()):
            for column in (_PID_COL, _ACTIONS_COL, _REMOVE_COL):
                widget = self.table.cellWidget(row, column)
                if widget is not None:
                    # Children come back in insertion order, which is the layout's
                    # left-to-right order.
                    buttons += widget.findChildren(QPushButton)
        return buttons

    # -- rendering --

    def _desired_rows(self) -> list[RowKey]:
        """Sources in config order, each collapsed to its oldest instance or,
        when it has none, to a single placeholder.

        Collapsed is the default and the resting state: a source running many
        copies of itself would otherwise flood the table. Only a source the user
        has unfolded shows all of its instances, oldest first -- the backend
        orders them by start time, so `instances[0]` is always the one shown
        while folded.

        This is the whole group lifecycle. An instance exiting shrinks the list;
        the last one exiting leaves the placeholder; a process starting on an
        idle source takes the placeholder's place; a second one lands at the end
        of the group because the backend orders by start time. None of those are
        special cases here."""
        desired: list[RowKey] = []
        for proc in self._processes:
            key = normalized_path(proc.path)
            instances = self._groups.get(key, [])
            if not instances:
                desired.append((key, None))
            elif key in self._expanded:
                desired.extend((key, inst.pid) for inst in instances)
            else:
                desired.append((key, instances[0].pid))
        return desired

    def _render(self) -> None:
        """Diff the table towards the desired rows, then refresh every cell.

        Diffed rather than rebuilt: rebuilding every row on every poll would
        destroy the cell widget under the pointer twice a second, killing hover
        and tooltips, and would close a rename editor as fast as it opened.

        Expansion is pruned before the diff so a group whose instances have
        dropped to one folds back of its own accord: an expanded view of a single
        instance has lost its point, and keeping the stale flag would leave a
        toggle promising an expansion that no longer offers anything.
        Identical polls prune nothing and change no rows."""
        for key in [k for k in self._expanded if len(self._groups.get(k, [])) < 2]:
            self._expanded.discard(key)

        desired = self._desired_rows()
        wanted = set(desired)

        # Drop rows that are gone. Backwards, so the indices stay valid.
        for index in range(len(self._rows) - 1, -1, -1):
            if self._rows[index] not in wanted:
                self.table.removeRow(index)
                self._rows.pop(index)

        # Insert what is new. Survivors are already in the desired relative
        # order — both orders come from config order then start time — so
        # comparing position by position is enough.
        for index, key in enumerate(desired):
            if index >= len(self._rows) or self._rows[index] != key:
                self.table.insertRow(index)
                self._rows.insert(index, key)
                self._build_row(index, key)

        for index in range(len(self._rows)):
            self._refresh_row(index)

    def _build_row(self, row: int, key: RowKey) -> None:
        source_path, pid = key

        self.table.blockSignals(True)
        name_item = QTableWidgetItem("")
        self.table.setItem(row, _NAME_COL, name_item)
        status_item = QTableWidgetItem("")
        status_item.setFlags(status_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.table.setItem(row, _STATUS_COL, status_item)
        self.table.blockSignals(False)

        # No cell widget on the name column: the group toggle is painted by the
        # delegate into the zone the text is inset by, because a widget-owned
        # index would make Qt refuse to open the rename editor.

        pid_widget = QWidget()
        pid_layout = QHBoxLayout(pid_widget)
        pid_layout.setContentsMargins(ROW_BUTTON_GAP, 0, ROW_BUTTON_GAP, 0)
        pid_label = QLabel("—")
        pid_label.setObjectName("pid_label")
        pid_layout.addWidget(pid_label)
        pid_layout.addStretch()
        kill_button = row_icon_button(self, "kill_button", "kill", _KILL_TOOLTIP)
        kill_button.clicked.connect(lambda _, k=key: self._on_kill_clicked(k))
        pid_layout.addWidget(kill_button)
        self.table.setCellWidget(row, _PID_COL, pid_widget)

        actions_widget = QWidget()
        actions_layout = QHBoxLayout(actions_widget)
        actions_layout.setContentsMargins(ROW_BUTTON_GAP, 0, ROW_BUTTON_GAP, 0)
        reveal_button = row_icon_button(self, "reveal_button", "folder", _REVEAL_TOOLTIP)
        # Carries the configured path rather than the row's key: the folder is
        # the source's, whichever instance -- or placeholder -- sits on the row.
        reveal_button.clicked.connect(lambda _, p=source_path: self._on_reveal_clicked(p))
        actions_layout.addWidget(reveal_button)
        self.table.setCellWidget(row, _ACTIONS_COL, actions_widget)

        remove_widget = QWidget()
        remove_layout = QHBoxLayout(remove_widget)
        remove_layout.setContentsMargins(ROW_BUTTON_GAP, 0, ROW_BUTTON_GAP, 0)
        remove_button = row_icon_button(
            self, "remove_button", "remove", "Remove this process from the list"
        )
        remove_button.clicked.connect(lambda _, p=source_path: self._on_remove_clicked(p))
        remove_layout.addWidget(remove_button)
        self.table.setCellWidget(row, _REMOVE_COL, remove_widget)

    def _is_first_of_group(self, row: int) -> bool:
        """The group's top row. Positional, so when the oldest instance exits the
        next row inherits the name and the trash button."""
        if row == 0:
            return True
        return self._rows[row - 1][0] != self._rows[row][0]

    def _config_for(self, source_path: str) -> ProcessConfig | None:
        for proc in self._processes:
            if normalized_path(proc.path) == source_path:
                return proc
        return None

    def group_count_text(self, row: int) -> str | None:
        """The instance count drawn after this row's name, or None when the row
        carries none.

        The rule lives here rather than in the painter so paint, clicks and
        tooltips all answer the same question: only a group's main row counts,
        and only when more than one instance is running -- a lone instance or a
        placeholder is a name and nothing else."""
        if not 0 <= row < len(self._rows):
            return None
        source_path, _ = self._rows[row]
        if not self._is_first_of_group(row):
            return None
        running = len(self._groups.get(source_path, []))
        if running < 2:
            return None
        return f"({running})"

    def group_count_rect(self, row: int) -> QRect | None:
        """Where that count is painted, in viewport coordinates -- and so the
        zone a click has to land in to fold or unfold the group.

        Measured from the name it follows, which means measuring the name as it
        is actually drawn: elided to whatever the count leaves it. Computing
        against the untruncated name would put the zone off the end of a long
        row, where the pointer can never reach it."""
        text = self.group_count_text(row)
        if text is None:
            return None
        item = self.table.item(row, _NAME_COL)
        cell = self.table.visualItemRect(item)
        metrics = self.table.fontMetrics()
        width = metrics.horizontalAdvance(text)
        # The margin Qt's own item painter starts text at; the delegate hands it
        # the same rect, so the two agree by construction.
        margin = (
            self.table.style().pixelMetric(
                QStyle.PixelMetric.PM_FocusFrameHMargin, None, self.table
            )
            + 1
        )
        available = cell.width() - 2 * margin - width - _COUNT_GAP
        shown = metrics.elidedText(item.text(), Qt.TextElideMode.ElideRight, available)
        return QRect(
            # Measured from the cell, not the viewport: the two agree only while
            # the name column is the leftmost one and nothing scrolls sideways.
            cell.left() + margin + metrics.horizontalAdvance(shown) + _COUNT_GAP,
            cell.top(),
            width,
            cell.height(),
        )

    def group_count_visible(self, row: int) -> bool:
        return self.group_count_rect(row) is not None

    def eventFilter(self, obj, event) -> bool:
        """Answers input for the painted name-cell toggle: presses toggle the
        group, the hover tint follows the pointer, and the tooltip names the
        action. Everything outside the toggle's rectangle falls through to the
        table untouched, which is what keeps double-click rename working."""
        if obj is not self.table.viewport():
            return super().eventFilter(obj, event)

        t = event.type()
        if t == QEvent.Type.ToolTip:
            # A help event carries pos(), not position(); and around the glyph
            # the item's own tooltip -- the configured path -- must keep working.
            pos = event.pos()
            row = self.table.rowAt(pos.y())
            rect = self.group_count_rect(row) if row >= 0 else None
            if rect is not None and rect.contains(pos):
                expanded = self._rows[row][0] in self._expanded
                QToolTip.showText(
                    event.globalPos(),
                    _COLLAPSE_TOOLTIP if expanded else _EXPAND_TOOLTIP,
                    self.table,
                )
                return True
            return super().eventFilter(obj, event)

        if t not in _MOUSE_EVENTS:
            if t == QEvent.Type.Leave and self._hover != (None, False):
                self._hover = (None, False)
                # A press dragged off the glyph is no longer the toggle's.
                self._press_swallowed = False
                self.table.viewport().update()
            return super().eventFilter(obj, event)

        position = event.position().toPoint()
        row = self.table.rowAt(position.y())
        rect = self.group_count_rect(row) if row >= 0 else None
        on_toggle = rect is not None and rect.contains(position)

        if (
            t == QEvent.Type.MouseButtonPress
            and on_toggle
            and event.button() == Qt.MouseButton.LeftButton
        ):
            self._on_toggle_group_clicked(self._rows[row][0])
            self._press_swallowed = True
            return True
        # A press that hit the toggle owns its release, and any double click in
        # between: none of those may reach the table, or a fast double click on
        # the glyph would open the rename editor.
        if self._press_swallowed and t in (
            QEvent.Type.MouseButtonRelease,
            QEvent.Type.MouseButtonDblClick,
            QEvent.Type.MouseMove,
        ):
            if t == QEvent.Type.MouseButtonRelease:
                self._press_swallowed = False
            return True

        if t == QEvent.Type.MouseMove:
            hovered = (row, on_toggle) if rect is not None else (None, False)
            if hovered != self._hover:
                self._hover = hovered
                # Repaint so the tint can follow the pointer.
                self.table.viewport().update()

        return super().eventFilter(obj, event)

    def _refresh_row(self, row: int) -> None:
        source_path, pid = self._rows[row]
        proc = self._config_for(source_path)
        if proc is None:
            return
        first = self._is_first_of_group(row)

        name_item = self.table.item(row, _NAME_COL)
        self.table.blockSignals(True)
        # The name on the group's first row only. The blank is what makes the
        # grouping visible without a separator, and it is why the source-level
        # controls belong on the first row too.
        name_item.setText(proc.display_name if first else "")
        name_item.setToolTip(proc.path if first else "")
        flags = name_item.flags()
        # The group's first row owns the name, so it owns the rename -- but not
        # in the compact window, which is a glance-and-act surface with nothing
        # to type into.
        if first and not self._compact:
            name_item.setFlags(flags | Qt.ItemFlag.ItemIsEditable)
        else:
            name_item.setFlags(flags & ~Qt.ItemFlag.ItemIsEditable)
        self.table.blockSignals(False)

        status = ProcessStatus.RUNNING if pid is not None else ProcessStatus.NOT_EXIST
        status_item = self.table.item(row, _STATUS_COL)
        if self._compact:
            # The compact window's lamp: a painted disc in the status colour
            # (LampDelegate draws it), with the word it stands for on hover.
            # No words stay in the cell for the delegate to ignore.
            status_item.setText("")
            status_item.setForeground(_STATUS_COLORS[status])
            status_item.setToolTip(status.value)
        else:
            # The word itself, and no hover text: the lamp's tooltip must not
            # outlive the trip back up to the full form.
            status_item.setText(status.value)
            status_item.setForeground(_STATUS_COLORS[status])
            status_item.setToolTip("")

        pid_widget = self.table.cellWidget(row, _PID_COL)
        pid_label = pid_widget.findChild(QLabel, "pid_label")
        # The compact window keeps only the kill button in this cell.
        pid_label.setVisible(not self._compact)
        pid_label.setText(str(pid) if pid is not None else "—")
        kill_button = pid_widget.findChild(QPushButton, "kill_button")
        kill_button.setEnabled(pid is not None and pid not in self._busy_pids)

        # Hidden rather than absent on continuation rows, so a row that becomes
        # its group's first does not need its widgets rebuilt. The reveal button
        # hides with the trash: both act on the source, and one set of source
        # controls per group is what makes the grouping legible. The compact
        # window offers neither -- its rows are name, lamp and kill.
        actions_widget = self.table.cellWidget(row, _ACTIONS_COL)
        actions_widget.findChild(QPushButton, "reveal_button").setVisible(
            first and not self._compact
        )
        remove_button = self.table.cellWidget(row, _REMOVE_COL).findChild(
            QPushButton, "remove_button"
        )
        remove_button.setVisible(first and not self._compact)
        # The name-cell toggle needs no refresh pass: the delegate reads live
        # state while painting, and every poll repaints through here.

    # -- handlers, completed in Task 8 --

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        """Commit an in-place rename of a source's display name."""
        if item.column() != _NAME_COL:
            return
        row = item.row()
        if row >= len(self._rows):
            return
        # Only a group's first row carries a name, so only it can be renamed.
        if not self._is_first_of_group(row):
            return

        source_path = self._rows[row][0]
        proc = self._config_for(source_path)
        if proc is None:
            return

        new_name = item.text().strip()
        if not new_name:
            # A blank label says nothing about which executable the row is.
            set_item_text_silently(self.table, item, proc.display_name)
            return

        set_item_text_silently(self.table, item, new_name)
        if new_name == proc.display_name:
            return
        proc.display_name = new_name

        try:
            update_process_display_name(self._config_path, proc.path, new_name)
        except ConfigError as exc:
            # As on the service paths: the rename has already taken effect in
            # this session, so warn rather than reverting it.
            QMessageBox.warning(
                self,
                "Could Not Save Config",
                f"The process was renamed for this session, but saving it failed: {exc}",
            )

    def _on_add_process_clicked(self) -> None:
        dialog = AddProcessDialog(
            self._controller,
            {normalized_path(proc.path) for proc in self._processes},
            self._refresh_interval_seconds,
            self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._add_processes(dialog.processes_to_add)

    def _add_processes(self, processes: list[ProcessConfig]) -> None:
        known = {normalized_path(proc.path) for proc in self._processes}
        new_processes = [p for p in processes if normalized_path(p.path) not in known]
        if not new_processes:
            return

        self._processes.extend(new_processes)
        # Rendered at once, as placeholders, rather than waiting for the poll the
        # window is about to start: a row that appears a second later reads as
        # the add not having worked.
        self._render()

        try:
            append_processes_to_config(self._config_path, new_processes)
        except ConfigError as exc:
            QMessageBox.warning(
                self,
                "Could Not Save Config",
                f"The process was added for this session, but saving it failed: {exc}",
            )

        self.changed.emit()

    def _on_remove_clicked(self, source_path: str) -> None:
        proc = self._config_for(source_path)
        if proc is None:
            return

        reply = QMessageBox.question(
            self,
            "Remove Process",
            f"Remove '{proc.display_name}' from this list?\n\n"
            "This only stops the app from watching it. Any processes running "
            "from it are left running.",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self._processes.remove(proc)
        self._groups.pop(source_path, None)
        self._render()

        try:
            remove_process_from_config(self._config_path, proc.path)
        except ConfigError as exc:
            QMessageBox.warning(
                self,
                "Could Not Save Config",
                f"The process was removed for this session, but saving it failed: {exc}",
            )

        self.changed.emit()

    def _on_toggle_group_clicked(self, source_path: str) -> None:
        """Fold or unfold this source's group between one row and all of them.

        Pure view state, and deliberately quiet: no config write -- the choice
        lasts this session only -- and no `changed`, since the window would only
        re-poll for data the last poll already delivered. Rendering straight off
        the instances in hand keeps the toggle instant."""
        if source_path in self._expanded:
            self._expanded.discard(source_path)
        else:
            self._expanded.add(source_path)
        self._render()
        self.rows_changed.emit()

    def _on_reveal_clicked(self, source_path: str) -> None:
        """Open the folder holding this source's executable, file selected.

        Works whether or not an instance is running: the folder is the source's,
        not the process'. A path that has stopped existing is said so -- handing
        Explorer a missing path makes it open wherever it likes, which reads as
        the button having done nothing."""
        proc = self._config_for(source_path)
        if proc is None:
            return

        path = os.path.normpath(proc.path)
        if not os.path.exists(path):
            QMessageBox.warning(
                self,
                "Folder Not Found",
                f"'{proc.display_name}' is not on disk at\n{path}\n\n"
                "It may have been moved, renamed, or deleted.",
            )
            return

        try:
            reveal_in_explorer(path)
        except OSError as exc:
            # Mirrors the config-save warnings: the click happened, so say what
            # failed instead of leaving a button that appears to do nothing.
            self._logger.warning(f"{proc.display_name}: could not open {path}: {exc}")
            QMessageBox.warning(self, "Could Not Open Folder", f"Could not open {path}: {exc}")

    def _on_kill_clicked(self, key: RowKey) -> None:
        source_path, pid = key
        if pid is None:
            return
        proc = self._config_for(source_path)
        if proc is None:
            return

        reply = QMessageBox.question(
            self,
            "Kill Process",
            f"Kill process {pid} of '{proc.display_name}'?\n\n"
            "The process is ended immediately. Anything it was in the middle of "
            "may be lost.",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        # The dialog runs a nested event loop, so polls keep landing while the
        # user reads it. If that process exited and the source respawned in the
        # meantime, the PID they agreed to kill may now belong to a different
        # process -- and this is immediate and irreversible.
        if pid not in {inst.pid for inst in self._groups.get(source_path, [])}:
            self._logger.warning(
                f"{proc.display_name}: PID {pid} was gone by the time the kill was "
                f"confirmed; nothing was killed"
            )
            return

        self._busy_pids.add(pid)
        self._render()

        worker = ActionWorker(lambda p=pid, label=proc.display_name: self._controller.kill(p, label))
        worker.action_finished.connect(lambda _result, p=pid: self._on_kill_finished(p))
        self._workers.append(worker)
        worker.finished.connect(
            lambda w=worker: self._workers.remove(w) if w in self._workers else None
        )
        worker.start()

    def wait_for_workers(self, timeout_ms: int) -> None:
        """Drain in-flight kill threads before the references to them go away.

        The panel is a child widget, so it never receives a close event of its
        own -- the window calls this from its closeEvent. Without it, dropping
        the last reference to a running QThread aborts the process with
        'QThread: Destroyed while thread is still running'."""
        for worker in list(self._workers):
            if worker.isRunning():
                worker.wait(timeout_ms)

    def _on_kill_finished(self, pid: int) -> None:
        self._busy_pids.discard(pid)
        self._render()
        # The window bumps its epoch and re-polls, so the row goes now rather
        # than lingering until the next tick.
        self.changed.emit()
