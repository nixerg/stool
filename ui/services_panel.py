"""The services table: rows, their buttons, and every service action on them.

Symmetric with ProcessPanel and kept out of MainWindow for the same reason.
The window hands it poll results and listens for `changed` (re-poll wanted)
and `progressed` (one service of a bulk run landed; epoch bump only).
"""

import logging
import time

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from config import (
    ConfigError,
    ServiceConfig,
    append_services_to_config,
    remove_service_from_config,
    update_service_display_name,
)
from controller import ActionResult, ServiceController, WaitPhase
from service_manager import ServiceInfo, ServiceStatus
from ui.add_service_dialog import AddServiceDialog
from ui.tables import (
    CONTROL_BUTTON_STYLE,
    CONTROL_TABLE_STYLE,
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
    dimmed_color,
    left_border_header,
)
from worker import ActionWaitBridge, ActionWorker

# What each action leaves a service in when it succeeds. The row says so at
# once rather than holding the pre-action status until a poll gets round to
# confirming it -- a stop whose row still reads Running looks like a stop that
# did nothing.
_ACTION_OUTCOMES = {
    "stop": ServiceStatus.STOPPED,
    "kill": ServiceStatus.STOPPED,
    "start": ServiceStatus.RUNNING,
    "restart": ServiceStatus.RUNNING,
}

_STATUS_COLORS = {
    ServiceStatus.RUNNING: QColor("green"),
    ServiceStatus.STOPPED: QColor("red"),
    ServiceStatus.START_PENDING: QColor("orange"),
    ServiceStatus.STOP_PENDING: QColor("orange"),
    ServiceStatus.NOT_INSTALLED: QColor("gray"),
    ServiceStatus.UNKNOWN: QColor("gray"),
}

_NAME_COL, _PID_COL, _STATUS_COL, _STARTUP_COL, _ACTIONS_COL, _REMOVE_COL = 0, 1, 2, 3, 4, 5

# Start width for Startup. Only ever holds "Automatic", "Manual" or "Disabled".
_STARTUP_COLUMN_WIDTH = 90

_BULK_LABELS = {"stop": "Stop All", "start": "Start All", "restart": "Restart All"}

_WAIT_LABELS = {
    WaitPhase.GRACEFUL.value: "Stopping",
    WaitPhase.AFTER_KILL.value: "Killed, waiting",
    WaitPhase.STARTING.value: "Starting",
}

# A wait renders in the colour of the state it is heading for, so a restart's
# row does not swing between two different in-between colours.
_WAIT_COLORS = {
    WaitPhase.GRACEFUL.value: ServiceStatus.STOP_PENDING,
    WaitPhase.AFTER_KILL.value: ServiceStatus.STOP_PENDING,
    WaitPhase.STARTING.value: ServiceStatus.START_PENDING,
}

_KILL_TOOLTIP = "Kill this service's process"
_KILL_NOW_TOOLTIP = "Kill now, don't wait for the timeout"

# In the compact window the PID cell keeps only its kill button, so the column
# shrinks to exactly the button and the insets either side of it.
_COMPACT_PID_COLUMN_WIDTH = ROW_BUTTON_SIZE + 2 * ROW_BUTTON_GAP


class ServicesPanel(QWidget):
    """Renders the services under the app's control and runs their actions."""

    # An add, a removal or a finished action changed what the next poll should
    # read, and made any poll still in flight stale.
    changed = Signal()
    # One service of a bulk run finished mid-run. Its result is already on its
    # row; only the staleness guard needs to hear about it.
    progressed = Signal()

    def __init__(
        self,
        controller: ServiceController,
        services: list[ServiceConfig],
        config_path: str,
        add_refresh_seconds: float,
        parent=None,
    ):
        super().__init__(parent)
        self._controller = controller
        self._services = services
        self._config_path = config_path
        self._add_refresh_seconds = add_refresh_seconds
        self._busy_services: set = set()
        self._bulk_label = ""
        # Last PID seen per service name, so the kill button knows what to kill.
        self._pids: dict[str, int | None] = {}
        # Service name to the bridge carrying its action's waits, and to the
        # (phase, deadline) of any wait currently running on it.
        self._action_waits: dict[str, ActionWaitBridge] = {}
        self._action_deadlines: dict[str, tuple[str, float]] = {}
        self._last_status: dict[str, ServiceStatus] = {}
        self._last_refresh: float | None = None
        # The compact window renders statuses as coloured dots instead of words,
        # hides its chrome, and flashes a dot whose action is still waiting. The
        # widths the draggable columns had in the full form are stashed here for
        # the trip back.
        self._compact = False
        self._blink_on = True
        self._full_column_widths: dict[int, int] = {}
        # The compact window draws statuses as painted discs; the delegate is
        # swapped onto the status column for the trip down and off again.
        # Parented to the panel -- the table does not exist yet this early.
        self._lamp_delegate = LampDelegate(self)
        self._workers: list = []  # keep strong refs so QThreads aren't GC'd mid-run
        self._logger = logging.getLogger("service_control")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        # Kept as an attribute: the compact form drops the caption entirely --
        # two lists, one above the other, name themselves.
        self.caption = section_heading("Services")
        layout.addWidget(self.caption)
        layout.addWidget(self._build_table())

        add_row = QHBoxLayout()
        self.add_service_button = QPushButton("+  Add Service")
        self.add_service_button.setToolTip("Add another Windows service to this list")
        self.add_service_button.clicked.connect(self._on_add_service_clicked)
        add_row.addWidget(self.add_service_button)
        add_row.addStretch()

        # Sits after the stretch, so it stays pinned to the right edge of the row.
        self.refresh_age_label = QLabel("not refreshed yet")
        self.refresh_age_label.setToolTip("How old the status and PID readings are")
        add_row.addWidget(self.refresh_age_label)

        bulk_row = QHBoxLayout()
        self.stop_all_button = QPushButton("Stop All")
        self.start_all_button = QPushButton("Start All")
        self.restart_all_button = QPushButton("Restart All")
        self.refresh_button = QPushButton("Refresh")
        # Every button the Tab walk visits paints its own focus ring: Windows
        # hides the focus rectangle on a mouse-focused button, so without this
        # a working walk is invisible.
        for walk_button in (
            self.stop_all_button,
            self.start_all_button,
            self.restart_all_button,
            self.refresh_button,
            self.add_service_button,
        ):
            walk_button.setStyleSheet(CONTROL_BUTTON_STYLE)
        self.stop_all_button.clicked.connect(lambda: self._on_bulk_clicked("stop"))
        self.start_all_button.clicked.connect(lambda: self._on_bulk_clicked("start"))
        self.restart_all_button.clicked.connect(lambda: self._on_bulk_clicked("restart"))
        # The Refresh button asks the window for a poll, exactly as an action
        # finishing does.
        self.refresh_button.clicked.connect(self.changed.emit)
        for button in (self.stop_all_button, self.start_all_button, self.restart_all_button, self.refresh_button):
            bulk_row.addWidget(button)

        # The buttons act on the table, so they share its pane and move with it
        # when the split is dragged.
        layout.addLayout(add_row)
        layout.addLayout(bulk_row)

        self._populate_table()
        # An empty control list has nothing to act on in bulk.
        self._set_bulk_buttons_enabled(True)

    def _build_table(self) -> QTableWidget:
        self.table = QTableWidget(0, 6)
        # Left-border resizing only: a column's left edge drags with the right
        # one held still, and the sliding right-border gesture is gone.
        left_border_header(self.table)
        self.table.setHorizontalHeaderLabels(
            ["Service Name", "PID", "Status", "Startup", "Actions", ""]
        )
        for column in (_ACTIONS_COL, _REMOVE_COL):
            self.table.horizontalHeader().setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        elide_instead_of_wrapping(self.table)
        make_columns_resizable(
            self.table,
            elastic_column=_NAME_COL,
            widths={
                _PID_COL: pid_column_width(self.table),
                _STATUS_COL: STATUS_COLUMN_WIDTH,
                _STARTUP_COL: _STARTUP_COLUMN_WIDTH,
            },
        )
        # No header styling of its own: the default header is the look the
        # process table uses, and one look for both tables reads as one system.
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.verticalHeader().setVisible(False)
        # The table is a control surface, not a document: apart from the name,
        # every cell is either a live readout or a button, so there is nothing
        # worth selecting. The name is the one thing the user owns, and a
        # double-click renames it in place.
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.DoubleClicked)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.setStyleSheet(CONTROL_TABLE_STYLE)
        self.table.itemChanged.connect(self._on_item_changed)
        return self.table

    # -- public API --

    @property
    def services(self) -> list[ServiceConfig]:
        return self._services

    def apply_poll(self, results: dict[str, ServiceInfo]) -> None:
        """Put one poll's readings on the rows."""
        # Re-read the rows from the current service list: a removal may have landed
        # while this poll was in flight.
        for row, svc in enumerate(self._services):
            info = results.get(svc.name)
            if info is None:
                continue
            self._pids[svc.name] = info.pid
            self._render_pid(row, info.pid)
            self._last_status[svc.name] = info.status
            self._render_status(row)

            startup_item = self.table.item(row, _STARTUP_COL)
            if startup_item is not None:
                startup_item.setText(info.start_type.value if info.start_type else "—")

            if svc.name not in self._busy_services:
                self._set_row_buttons_enabled(row, info.status != ServiceStatus.NOT_INSTALLED)

        # The fresh readings may just have crossed the all-running / all-stopped
        # line that Start All and Stop All wait for.
        self._set_bulk_buttons_enabled(not self._busy_services)

    def mark_refreshed(self) -> None:
        """Record when a poll landed, for the age readout."""
        # Measures the age of the data on screen, so the automatic poll resets it
        # too: the number normally sits near zero and climbs only when polling
        # stalls, which is the condition worth seeing.
        self._last_refresh = time.monotonic()
        self._update_refresh_age()

    def set_compact(self, compact: bool) -> None:
        """Switch the panel between the full form's table and the compact one.

        The compact window shows each service as name, status lamp and action
        buttons only: no PID readout (the kill button keeps its cell), no
        Startup column, no trash button, and none of the chrome -- Add Service,
        the refresh age, Refresh and the bulk buttons, which the window replaces
        with its own icon row. Everything stays wired exactly as before; only
        what is on screen changes."""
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

        for widget in (
            self.caption,
            self.add_service_button,
            self.refresh_age_label,
            self.refresh_button,
            self.stop_all_button,
            self.start_all_button,
            self.restart_all_button,
        ):
            widget.setVisible(not compact)
        # The compact window's status cell is a painted disc, not text: the
        # delegate draws it from the item's ForegroundRole and ignores whatever
        # words are there. Rows keep their ordinary height -- nothing typed in
        # the cell can grow them.
        self.table.setItemDelegateForColumn(
            _STATUS_COL, self._lamp_delegate if compact else None
        )
        self.table.horizontalHeader().setVisible(not compact)
        self.table.setColumnHidden(_STARTUP_COL, compact)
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

        for row in range(self.table.rowCount()):
            label = self._pid_label(row)
            if label is not None:
                label.setVisible(not compact)
            remove_button = self._remove_button(row)
            if remove_button is not None:
                remove_button.setVisible(not compact)
            name_item = self.table.item(row, _NAME_COL)
            if name_item is not None:
                # Blocked: setFlags arrives on itemChanged, which is where a
                # real rename commits from -- unblocked it would read this as
                # the user having retyped the name.
                self.table.blockSignals(True)
                self._set_name_editable(name_item, not compact)
                self.table.blockSignals(False)
            self._render_status(row)

    def tick(self) -> None:
        """Once a second, from the window's tick timer."""
        # Drives the compact lamp flash: a waiting dot alternates between its
        # colour and a faded version of it at this rate.
        self._blink_on = not self._blink_on
        self._update_refresh_age()
        for name in list(self._action_deadlines):
            row = self._row_of(name)
            if row is not None:
                self._render_status(row)

    def wait_for_workers(self, timeout_ms: int) -> None:
        """Drain in-flight action threads before the references to them go away."""
        for worker in list(self._workers):
            if worker.isRunning():
                worker.wait(timeout_ms)

    def saved_column_widths(self) -> dict[str, int]:
        """This table's draggable column widths, for the window to persist into
        this table's own config section."""
        return interactive_column_widths(self.table)

    def restore_column_widths(self, saved: dict[str, int]) -> None:
        """Put widths saved by a previous session back on the draggable columns."""
        restore_column_widths(self.table, saved)

    def row_action_buttons(self) -> list[QWidget]:
        """This table's per-row buttons in reading order: row by row, and left
        to right within a row -- kill, stop/start/restart, then the trash. The
        window walks the list to lay the Tab order through the rows before the
        buttons below the table."""
        buttons: list[QWidget] = []
        for row in range(self.table.rowCount()):
            for column in (_PID_COL, _ACTIONS_COL, _REMOVE_COL):
                widget = self.table.cellWidget(row, column)
                if widget is not None:
                    # Children come back in insertion order, which is the layout's
                    # left-to-right order.
                    buttons += widget.findChildren(QPushButton)
        return buttons

    def _update_refresh_age(self) -> None:
        if self._last_refresh is None:
            self.refresh_age_label.setText("not refreshed yet")
            return
        seconds = int(time.monotonic() - self._last_refresh)
        self.refresh_age_label.setText(f"refreshed {seconds}s ago")

    def _populate_table(self) -> None:
        for svc in self._services:
            self._append_table_row(svc)

    def _append_table_row(self, svc: ServiceConfig) -> None:
        """Add a row for `svc` at the end of the table.

        Rows come and go as services are added and removed, so nothing here may
        capture the row index: the buttons carry the service and look its row up
        when they fire."""
        row = self.table.rowCount()
        self.table.insertRow(row)

        # Filling a fresh row emits the same itemChanged signal an in-place rename
        # arrives on, and there is nothing to persist here.
        self.table.blockSignals(True)
        name_item = QTableWidgetItem(svc.display_name)
        # A row built while the compact window is up starts read-only like the
        # rest of them; set_compact puts the flag back on the way to the full
        # form.
        self._set_name_editable(name_item, not self._compact)
        self.table.setItem(row, _NAME_COL, name_item)
        status_item = QTableWidgetItem(ServiceStatus.UNKNOWN.value)
        # Only the name is the user's to change; the status is a readout.
        status_item.setFlags(status_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.table.setItem(row, _STATUS_COL, status_item)
        startup_item = QTableWidgetItem("")
        startup_item.setFlags(startup_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.table.setItem(row, _STARTUP_COL, startup_item)
        self.table.blockSignals(False)

        # The PID cell carries its own kill button, so it is a widget rather than
        # an item: the number and the button that acts on it belong together.
        pid_widget = QWidget()
        pid_layout = QHBoxLayout(pid_widget)
        pid_layout.setContentsMargins(ROW_BUTTON_GAP, 0, ROW_BUTTON_GAP, 0)
        pid_label = QLabel("—")
        pid_label.setObjectName("pid_label")
        # The compact window keeps only the kill button in this cell.
        pid_label.setVisible(not self._compact)
        pid_layout.addWidget(pid_label)
        pid_layout.addStretch()
        kill_button = row_icon_button(self, "kill_button", "kill", _KILL_TOOLTIP)
        # Nothing to kill until a poll reports a PID.
        kill_button.setEnabled(False)
        kill_button.clicked.connect(lambda _, s=svc: self._on_kill_clicked(s))
        pid_layout.addWidget(kill_button)
        self.table.setCellWidget(row, _PID_COL, pid_widget)

        actions_widget = QWidget()
        actions_layout = QHBoxLayout(actions_widget)
        actions_layout.setContentsMargins(ROW_BUTTON_GAP, 0, ROW_BUTTON_GAP, 0)
        actions_layout.setSpacing(ROW_BUTTON_GAP)

        for action, tooltip in (("stop", "Stop"), ("start", "Start"), ("restart", "Restart")):
            button = row_icon_button(self, f"{action}_button", action, tooltip)
            button.clicked.connect(lambda _, s=svc, a=action: self._on_row_action_clicked(s, a))
            actions_layout.addWidget(button)

        self.table.setCellWidget(row, _ACTIONS_COL, actions_widget)

        # The trash button sits in its own column rather than alongside the action
        # buttons: those get disabled for a service that is not installed, which is
        # exactly the case where removing it is what you want to do.
        remove_widget = QWidget()
        remove_layout = QHBoxLayout(remove_widget)
        remove_layout.setContentsMargins(ROW_BUTTON_GAP, 0, ROW_BUTTON_GAP, 0)
        remove_button = row_icon_button(
            self, "remove_button", "remove", "Remove this service from the list"
        )
        remove_button.clicked.connect(lambda _, s=svc: self._on_remove_clicked(s))
        remove_layout.addWidget(remove_button)
        self.table.setCellWidget(row, _REMOVE_COL, remove_widget)

    def _pid_label(self, row: int) -> QLabel | None:
        widget = self.table.cellWidget(row, _PID_COL)
        return None if widget is None else widget.findChild(QLabel, "pid_label")

    def _kill_button(self, row: int) -> QPushButton | None:
        widget = self.table.cellWidget(row, _PID_COL)
        return None if widget is None else widget.findChild(QPushButton, "kill_button")

    @staticmethod
    def _set_name_editable(item: QTableWidgetItem, editable: bool) -> None:
        """Whether this name can be renamed in place, and what it says on hover.

        The tooltip goes with the flag: a cell that promises a double-click
        rename it will not honour is worse than one that promises nothing.
        Callers block the table's signals -- setFlags arrives on itemChanged,
        the same signal a real rename commits on."""
        flags = item.flags()
        if editable:
            item.setFlags(flags | Qt.ItemFlag.ItemIsEditable)
            item.setToolTip("Double-click to rename")
        else:
            item.setFlags(flags & ~Qt.ItemFlag.ItemIsEditable)
            item.setToolTip("")

    def _remove_button(self, row: int) -> QPushButton | None:
        widget = self.table.cellWidget(row, _REMOVE_COL)
        return None if widget is None else widget.findChild(QPushButton, "remove_button")

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        """Commit an in-place rename of a service's display name."""
        if item.column() != _NAME_COL:
            return
        row = item.row()
        if row >= len(self._services):
            return

        svc = self._services[row]
        new_name = item.text().strip()
        if not new_name:
            # A blank label says nothing about which service the row is; there is
            # no sensible empty state here, so put the old name back.
            set_item_text_silently(self.table, item, svc.display_name)
            return

        set_item_text_silently(self.table, item, new_name)
        if new_name == svc.display_name:
            return
        svc.display_name = new_name

        try:
            update_service_display_name(self._config_path, svc.name, new_name)
        except ConfigError as exc:
            # Mirrors the add and remove paths: the rename has already taken
            # effect in this session, so warn rather than reverting it.
            QMessageBox.warning(
                self,
                "Could Not Save Config",
                f"The service was renamed for this session, but saving it failed: {exc}",
            )

    def _row_of(self, name: str) -> int | None:
        for row, svc in enumerate(self._services):
            if svc.name == name:
                return row
        return None

    def _on_add_service_clicked(self) -> None:
        dialog = AddServiceDialog(
            self._controller,
            {svc.name for svc in self._services},
            self._add_refresh_seconds,
            self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._add_services(dialog.services_to_add)

    def _add_services(self, services: list[ServiceConfig]) -> None:
        known_names = {svc.name for svc in self._services}
        new_services = [svc for svc in services if svc.name not in known_names]
        if not new_services:
            return

        for svc in new_services:
            self._services.append(svc)
            self._append_table_row(svc)

        try:
            append_services_to_config(self._config_path, new_services)
        except ConfigError as exc:
            # The services are already live in this session; only the persistence
            # failed, so warn rather than rolling the addition back.
            QMessageBox.warning(
                self,
                "Could Not Save Config",
                f"The service was added for this session, but saving it failed: {exc}",
            )

        self._set_bulk_buttons_enabled(True)
        self.changed.emit()

    def _forget(self, name: str) -> None:
        """Drop every piece of per-service state keyed by `name`.

        These dictionaries are populated from four different places, so removal
        needs one point that knows the whole set."""
        self._pids.pop(name, None)
        self._last_status.pop(name, None)
        self._action_waits.pop(name, None)
        self._action_deadlines.pop(name, None)
        self._busy_services.discard(name)

    def _on_remove_clicked(self, svc: ServiceConfig) -> None:
        reply = QMessageBox.question(
            self,
            "Remove Service",
            f"Remove '{svc.display_name}' from this list?\n\n"
            "This only stops the app from controlling it. The Windows service "
            "itself is left installed and running as it is.",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        row = self._row_of(svc.name)
        if row is None:
            return

        self._services.pop(row)
        self.table.removeRow(row)
        # Everything else keyed by this name goes too. A stale _pids entry would let
        # _set_row_buttons_enabled arm the kill button against a dead PID if the
        # service were re-added; the rest would simply never be collected.
        self._forget(svc.name)

        try:
            remove_service_from_config(self._config_path, svc.name)
        except ConfigError as exc:
            # Mirrors the add path: the removal has already taken effect in this
            # session, so warn rather than putting the row back.
            QMessageBox.warning(
                self,
                "Could Not Save Config",
                f"The service was removed for this session, but saving it failed: {exc}",
            )

        self._set_bulk_buttons_enabled(True)
        self.changed.emit()

    def _render_status(self, row: int) -> None:
        """Write the status cell from the last poll, or from a wait in progress.

        A live wait replaces the polled status rather than decorating it: during
        the wait that follows a kill the SCM has not caught up and still answers
        Running, which is the one thing this cell must not say.

        In the compact window the word becomes a lamp -- a painted disc in the
        status's colour (LampDelegate draws it; only colour and tooltip live on
        the item). A wait flashes its disc instead of counting down; the exact
        reading stays on the tooltip."""
        if row >= len(self._services):
            return
        item = self.table.item(row, _STATUS_COL)
        if item is None:
            return
        name = self._services[row].name

        pending = self._action_deadlines.get(name)
        if pending is not None:
            phase, deadline = pending
            remaining = max(0, int(round(deadline - time.monotonic())))
            color = _STATUS_COLORS[_WAIT_COLORS[phase]]
            if self._compact:
                self._paint_lamp(
                    item,
                    color if self._blink_on else dimmed_color(color),
                    f"{_WAIT_LABELS[phase]}… {remaining}s",
                )
            else:
                self._paint_word(item, f"{_WAIT_LABELS[phase]}… {remaining}s", color)
            return

        status = self._last_status.get(name)
        if self._compact:
            # No reading yet paints the same grey lamp it would settle into.
            self._paint_lamp(
                item,
                _STATUS_COLORS[status] if status is not None else _STATUS_COLORS[ServiceStatus.UNKNOWN],
                status.value if status is not None else ServiceStatus.UNKNOWN.value,
            )
        elif status is not None:
            self._paint_word(item, status.value, _STATUS_COLORS[status])
        else:
            # No reading yet, so there is no word to write -- but a lamp's
            # tooltip could still be sitting on the cell from a compact session
            # that switched up before its first poll landed, and hovering a
            # blank cell must not answer with it.
            item.setToolTip("")

    def _paint_lamp(self, item: QTableWidgetItem, color: QColor, tooltip: str) -> None:
        # No words: the delegate draws colour alone, and anything typed here
        # would linger on the item for the trip back to the full form.
        item.setText("")
        item.setForeground(color)
        item.setToolTip(tooltip)

    @staticmethod
    def _paint_word(item: QTableWidgetItem, text: str, color: QColor) -> None:
        """The full form's status cell: the reading itself, in its colour. The
        tooltip is cleared rather than left alone -- the word is on the cell
        now, and a lamp's hover text must not outlive the trip back up."""
        item.setText(text)
        item.setForeground(color)
        item.setToolTip("")

    def _render_pid(self, row: int, pid: int | None) -> None:
        label = self._pid_label(row)
        if label is not None:
            label.setText(str(pid) if pid else "—")

    def _apply_action_outcome(self, result) -> None:
        """Put what a successful action achieved on the row straight away.

        A failed action achieved nothing and has nothing to say, so the last real
        reading stands there until a poll replaces it."""
        if not isinstance(result, ActionResult) or not result.success:
            return
        status = _ACTION_OUTCOMES.get(result.action)
        if status is None:
            return

        name = result.service_name
        self._last_status[name] = status
        if status is ServiceStatus.STOPPED:
            # A stopped service has no process. Leaving the old PID on the row
            # would also leave the kill button armed against one that is gone.
            self._pids[name] = None
        elif result.pid is not None:
            # The action confirmed the service running and read its PID doing so.
            # Without this the row reads Running beside an empty PID column --
            # and a dead ✕ -- until the next poll asks the SCM the same question.
            self._pids[name] = result.pid

        row = self._row_of(name)
        if row is None:
            return
        self._render_pid(row, self._pids.get(name))
        self._render_status(row)

    def _set_row_buttons_enabled(self, row: int, enabled: bool) -> None:
        actions_widget = self.table.cellWidget(row, _ACTIONS_COL)
        for button in actions_widget.findChildren(QPushButton):
            button.setEnabled(enabled)

        kill_button = self._kill_button(row)
        if kill_button is not None:
            # Killing needs a live PID on top of an idle row: a stopped service
            # has no process to kill.
            has_pid = row < len(self._services) and self._pids.get(self._services[row].name) is not None
            kill_button.setEnabled(enabled and has_pid)

    def _new_action_wait(self, service_names: list[str]) -> ActionWaitBridge:
        """One bridge per action, registered against every service that action
        may wait on, so the kill button can find it from the row."""
        bridge = ActionWaitBridge(self)
        bridge.wait_started.connect(self._on_wait_started)
        bridge.wait_ended.connect(self._on_wait_ended)
        bridge.service_finished.connect(self._on_service_finished)
        for name in service_names:
            self._action_waits[name] = bridge
        return bridge

    def _on_service_finished(self, result: ActionResult) -> None:
        """One service of a bulk run is done — put what it achieved on its row now.

        Held back until the whole batch finishes, a service restarted first would
        read Stopped, the status its own stop left behind, for the rest of the
        run."""
        # Any poll still in flight read this service before its action landed.
        self.progressed.emit()
        self._apply_action_outcome(result)

    def _on_wait_started(self, service_name: str, phase: str, seconds: float) -> None:
        self._action_deadlines[service_name] = (phase, time.monotonic() + seconds)
        row = self._row_of(service_name)
        if row is None:
            return
        self._render_status(row)
        button = self._kill_button(row)
        if button is None:
            return
        # Only the graceful wait can be cut short: once the process is killed
        # there is nothing left to skip ahead to.
        interruptible = phase == WaitPhase.GRACEFUL.value
        button.setEnabled(interruptible)
        button.setToolTip(_KILL_NOW_TOOLTIP if interruptible else _KILL_TOOLTIP)

    def _on_wait_ended(self, service_name: str) -> None:
        self._action_deadlines.pop(service_name, None)
        row = self._row_of(service_name)
        if row is None:
            return
        self._render_status(row)
        button = self._kill_button(row)
        if button is not None:
            # The row is still busy until its action finishes.
            button.setEnabled(False)
            button.setToolTip(_KILL_TOOLTIP)

    def _on_kill_clicked(self, svc: ServiceConfig) -> None:
        pending = self._action_deadlines.get(svc.name)
        if pending is not None and pending[0] == WaitPhase.GRACEFUL.value:
            # A stop is already waiting this service out and will force-kill it
            # when the timeout expires. This only brings that forward, so there
            # is nothing to confirm and no second action to start.
            bridge = self._action_waits.get(svc.name)
            if bridge is not None:
                bridge.cancel()
            return

        pid = self._pids.get(svc.name)
        if pid is None:
            return

        reply = QMessageBox.question(
            self,
            "Kill Process",
            f"Kill process {pid} of '{svc.display_name}'?\n\n"
            "The process is ended immediately, without giving the service a "
            "chance to shut down. Anything it was in the middle of may be lost.",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        # The dialog runs a nested event loop, so polls keep landing while the user
        # reads it. If the service died and came back in that window, the PID they
        # agreed to kill may now belong to an unrelated process -- and this is an
        # immediate, irreversible kill. Make them look again instead.
        if self._pids.get(svc.name) != pid:
            self._logger.warning(
                f"{svc.display_name}: PID changed from {pid} to {self._pids.get(svc.name)} "
                f"while the kill was being confirmed; nothing was killed"
            )
            return

        self._start_row_action(svc, lambda: self._controller.kill_service_process(svc, pid))

    def _on_row_action_clicked(self, svc: ServiceConfig, action: str) -> None:
        wait = self._new_action_wait([svc.name])
        action_func = {
            "stop": lambda: self._controller.stop_service(svc, wait),
            "start": lambda: self._controller.start_service(svc, wait),
            "restart": lambda: self._controller.restart_service(svc, wait),
        }[action]
        self._start_row_action(svc, action_func)

    def _start_row_action(self, svc: ServiceConfig, action_func) -> None:
        row = self._row_of(svc.name)
        if row is None:
            return

        self._busy_services.add(svc.name)
        self._set_row_buttons_enabled(row, False)
        # Row and bulk actions are mutually exclusive: a bulk action started now
        # would drive this same service concurrently with the row action.
        self._set_bulk_buttons_enabled(False)

        worker = ActionWorker(action_func)
        worker.action_finished.connect(lambda result: self._on_row_action_finished(svc, result))
        self._workers.append(worker)
        worker.finished.connect(lambda w=worker: self._workers.remove(w) if w in self._workers else None)
        worker.start()

    def _on_row_action_finished(self, svc: ServiceConfig, result: ActionResult) -> None:
        self._busy_services.discard(svc.name)
        # Both are normally cleared by wait_ended; clearing again here means a
        # wait that never reports its end cannot pin the row's status forever.
        self._action_waits.pop(svc.name, None)
        self._action_deadlines.pop(svc.name, None)
        # After the deadline is cleared, so the outcome is not painted over by a
        # countdown that has already finished.
        self._apply_action_outcome(result)
        row = self._row_of(svc.name)
        if row is not None:
            self._set_row_buttons_enabled(row, True)
        if not self._busy_services:
            # Only re-enable bulk once no other row action is still in flight.
            self._set_bulk_buttons_enabled(True)
        self.changed.emit()

    def _services_requiring(self, action: str) -> list[ServiceConfig]:
        """The services a bulk action would actually change.

        Stop All has nothing to do to an already-stopped service, Start All to
        an already-running one, so those sit out; a service with no reading yet
        or in one of the in-between states stays in -- the same rule the
        buttons' enabled state applies. Restart All takes everything."""
        if action == "stop":
            settled = ServiceStatus.STOPPED
        elif action == "start":
            settled = ServiceStatus.RUNNING
        else:
            return list(self._services)
        return [
            svc for svc in self._services
            if self._last_status.get(svc.name) is not settled
        ]

    def _on_bulk_clicked(self, action: str) -> None:
        targets = self._services_requiring(action)
        total = len(self._services)
        if not targets:
            # The button greys out when nothing needs the action; reaching here
            # means a poll changed the facts between press and confirmation.
            return
        # When the bulk run would leave some services alone, say so -- a bare
        # count would read as the whole list again.
        scope = f"{len(targets)} of {total}" if len(targets) != total else f"{total}"
        noun = "service" if total == 1 else "services"
        reply = QMessageBox.question(
            self,
            "Confirm",
            f"This will {action} {scope} {noun}. Continue?",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        # The log is a running stream from several services at once; marking both
        # ends of a bulk run is what makes its lines findable as a block.
        self._bulk_label = _BULK_LABELS[action]
        self._logger.info(f"--- {self._bulk_label}: {scope} {noun} ---")

        for row in (self._row_of(svc.name) for svc in targets):
            if row is None:
                continue
            self._busy_services.add(self._services[row].name)
            self._set_row_buttons_enabled(row, False)

        self._set_bulk_buttons_enabled(False)

        wait = self._new_action_wait([svc.name for svc in targets])
        action_func = {
            "stop": lambda: self._controller.stop_all(targets, wait),
            "start": lambda: self._controller.start_all(targets, wait),
            "restart": lambda: self._controller.restart_all(targets, wait),
        }[action]

        worker = ActionWorker(action_func)
        worker.action_finished.connect(self._on_bulk_action_finished)
        self._workers.append(worker)
        worker.finished.connect(lambda w=worker: self._workers.remove(w) if w in self._workers else None)
        worker.start()

    def request_bulk_action(self, action: str) -> None:
        """Run a bulk action for a caller that has no button of its own to grey out.

        The bulk buttons carry three guards in their enabled state: mutual
        exclusion with an in-flight row action, nothing to act on when the list
        is empty, and nothing to change when every service already sits in the
        action's target state. A caller outside the panel -- the tray menu --
        cannot see any of them, so it asks the button that already knows."""
        button = {
            "stop": self.stop_all_button,
            "start": self.start_all_button,
            "restart": self.restart_all_button,
        }[action]
        if not button.isEnabled():
            return
        self._on_bulk_clicked(action)

    def _all_services_in_status(self, status: ServiceStatus) -> bool:
        """True when at least one service is tracked and every one of them last
        reported `status`. A service that has not been polled yet reports
        nothing, which keeps both directions available until the facts are in."""
        return bool(self._services) and all(
            self._last_status.get(svc.name) is status for svc in self._services
        )

    def _set_bulk_buttons_enabled(self, enabled: bool) -> None:
        # Add Service is disabled alongside the bulk buttons: a bulk action holds a
        # reference to the service list, and growing it mid-run would change the set
        # of services that action is working through. Removal is disabled for the
        # same reason, plus a removed row would leave its worker reporting into a
        # row that no longer exists.
        for button in (self.stop_all_button, self.start_all_button, self.restart_all_button):
            # Start All has nothing to do when every service already runs; Stop
            # All when every service is already stopped. Restart All always has
            # work, and an empty list leaves nothing for any of them to act on.
            useful = True
            if button is self.stop_all_button:
                useful = not self._all_services_in_status(ServiceStatus.STOPPED)
            elif button is self.start_all_button:
                useful = not self._all_services_in_status(ServiceStatus.RUNNING)
            button.setEnabled(enabled and bool(self._services) and useful)
        self.add_service_button.setEnabled(enabled)
        for row in range(self.table.rowCount()):
            self._set_remove_button_enabled(row, enabled)

    def _set_remove_button_enabled(self, row: int, enabled: bool) -> None:
        remove_widget = self.table.cellWidget(row, _REMOVE_COL)
        if remove_widget is None:
            return
        for button in remove_widget.findChildren(QPushButton):
            button.setEnabled(enabled)

    def _on_bulk_action_finished(self, results) -> None:
        if isinstance(results, Exception):
            # ActionWorker fails closed and delivers the exception as the payload.
            self._logger.error(f"{self._bulk_label}: failed: {results}")
        else:
            succeeded = sum(1 for result in results if result.success)
            self._logger.info(
                f"{self._bulk_label}: {succeeded} succeeded, {len(results) - succeeded} failed"
            )
        self._busy_services.clear()
        self._action_waits.clear()
        self._action_deadlines.clear()
        if not isinstance(results, Exception):
            for result in results:
                self._apply_action_outcome(result)
        self._set_bulk_buttons_enabled(True)
        self.changed.emit()
