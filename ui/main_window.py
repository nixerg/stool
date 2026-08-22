import logging
import time
from typing import Dict, List, Optional, Tuple, Union

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPalette
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from config import (
    MIN_WINDOW_DIMENSION,
    AppConfig,
    ConfigError,
    ServiceConfig,
    append_services_to_config,
    remove_service_from_config,
    update_config_section,
    update_service_display_name,
)
from controller import ActionResult, ServiceController, WaitPhase
from logger import QtLogEmitter
from service_manager import ServiceStatus
from ui.add_service_dialog import AddServiceDialog
from ui.icons import ICON_BUTTON_STYLE, line_icon
from ui.process_panel import ProcessPanel
from ui.tables import elide_instead_of_wrapping, make_columns_resizable, section_heading
from worker import ActionWaitBridge, ActionWorker, PollResult, PollWorker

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

_NAME_COL, _PID_COL, _STATUS_COL, _ACTIONS_COL, _REMOVE_COL = 0, 1, 2, 3, 4

# Start width for Status. Wide enough for "Killed, waiting", and draggable after
# that.
_STATUS_COLUMN_WIDTH = 110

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

# How long to wait for each in-flight worker thread to finish on window close.
_WORKER_SHUTDOWN_WAIT_MS = 3000

# The log view keeps this many of the most recent lines: a session can run for
# days, and an unbounded document would grow with it. The log file remains the
# complete record; this only bounds what the window holds in memory.
_LOG_VIEW_MAX_LINES = 2000

# Proportions used for the table/log split when the config has no saved sizes.
_DEFAULT_SPLIT_RATIO = (3, 1)

# Services get the larger share: the list is usually longer, and processes are a
# readout rather than something you act on row by row.
_DEFAULT_TABLES_SPLIT_RATIO = (2, 1)

# Square, because the buttons are frameless: the hover tint *is* the button as far
# as the eye is concerned, and a wide flat rectangle around a square glyph reads as
# a stray highlight rather than as the glyph lighting up. Kept under the 30px row
# height so the tint never touches the row above or below.
_ROW_BUTTON_SIZE = 24

# Buttons stand this far apart, and the same distance in from the edges of the cell
# they sit in. The gap is what keeps one button's hover tint from reading as part of
# its neighbour, so the cell boundary needs it just as much as the space between two
# buttons does.
_ROW_BUTTON_GAP = 6

# Windows PIDs are well under six digits, and the column is sized to fit that
# many so the number never has to be elided.
_PID_DIGITS = 6
_PID_CELL_PADDING = 16

_REFRESH_AGE_NEVER = "not refreshed yet"

# The countdown and the refresh age both change once a second.
_TICK_INTERVAL_MS = 1000

def _shifted(base: QColor, toward: QColor, amount: float) -> QColor:
    """`base` moved a fraction of the way toward `toward`."""
    return QColor(
        round(base.red() + (toward.red() - base.red()) * amount),
        round(base.green() + (toward.green() - base.green()) * amount),
        round(base.blue() + (toward.blue() - base.blue()) * amount),
    )


def _header_style(palette: QPalette) -> str:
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

# Space above and below the rule on the handle between the two tables. Qt lays
# the handle out as margin, then border, then handleWidth of interior -- so the
# same number in both places puts the line in the middle of the band, and the
# band stays 13px tall, which is enough of a target to drag.
_TABLES_RULE_GAP = 6


def _splitter_style(palette: QPalette) -> str:
    """A rule down the middle of the handle between the two tables.

    Qt paints the handle as empty space, which reads as padding rather than as a
    boundary -- the services controls and the processes table below them looked
    like one surface. The line is the shade the column headers are underlined
    with, so the two pieces of chrome agree, and it comes off the palette for the
    same reason theirs does: a pinned grey disappears into a dark theme.

    Drawn as a border rather than as a background the margins shrink: a
    background-color on the handle fills the whole band whatever the margins say,
    which gives a grey stripe rather than a line."""
    base = palette.base().color()
    text = palette.text().color()
    return f"""
QSplitter::handle:vertical {{
    background: transparent;
    border-top: 1px solid {_shifted(base, text, 0.35).name()};
    margin-top: {_TABLES_RULE_GAP}px;
}}
"""


# Nothing in this table can be selected, so the hover highlight the native styles
# paint under the pointer promises an interaction the row does not have.
_TABLE_STYLE = """
QTableWidget::item:hover {
    background: transparent;
}
"""


class MainWindow(QMainWindow):
    def __init__(
        self,
        app_config: AppConfig,
        controller: ServiceController,
        log_emitter: QtLogEmitter,
        config_path: str = "config.json",
        process_controller=None,
        parent=None,
    ):
        super().__init__(parent)
        self.setWindowTitle("Windows Services Control")
        self.resize(app_config.main_window.width, app_config.main_window.height)

        self._app_config = app_config
        self._config_path = config_path
        self._controller = controller
        # Stored before _build_ui(), which constructs the process panel from it.
        self._process_controller = process_controller
        self._services = app_config.services
        self._busy_services: set = set()
        self._bulk_label = ""
        # Last PID seen per service name, so the kill button knows what to kill.
        self._pids: Dict[str, Optional[int]] = {}
        # Service name to the bridge carrying its action's waits, and to the
        # (phase, deadline) of any wait currently running on it.
        self._action_waits: Dict[str, ActionWaitBridge] = {}
        self._action_deadlines: Dict[str, Tuple[str, float]] = {}
        self._last_status: Dict[str, ServiceStatus] = {}
        self._last_refresh: Optional[float] = None
        # Bumped every time an action finishes. A poll started under an earlier
        # epoch read the services before that action landed, so what it brings
        # back is discarded instead of overwriting what the action achieved.
        self._action_epoch = 0
        # Only one poll runs at a time; this remembers a request that arrived
        # while one was already in flight.
        self._polling = False
        self._poll_pending = False
        self._workers: list = []  # keep strong refs so QThreads aren't GC'd mid-run
        self._logger = logging.getLogger("service_control")

        self._build_ui()
        self._populate_table()
        self._restore_splitter_sizes(app_config.main_window.splitter_sizes)
        self._restore_tables_splitter_sizes(app_config.main_window.tables_splitter_sizes)
        # An empty control list has nothing to act on in bulk.
        self._set_bulk_buttons_enabled(True)

        log_emitter.log_emitted.connect(self._append_log)

        self._poll_worker = None
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(int(app_config.main_window.poll_interval_seconds * 1000))
        self._poll_timer.timeout.connect(self._start_poll)
        self._poll_timer.start()

        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(_TICK_INTERVAL_MS)
        self._tick_timer.timeout.connect(self._on_tick)
        self._tick_timer.start()

        self._start_poll()

    def _build_ui(self) -> None:
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Service Name", "PID", "Status", "Actions", ""])
        for column in (_ACTIONS_COL, _REMOVE_COL):
            self.table.horizontalHeader().setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        # The PID cells hold widgets rather than items, and ResizeToContents
        # measures items only — left to itself the column shrinks to the width of
        # the word "PID" and clips the number.
        # Name takes what the others leave, and both text columns are draggable
        # so a long service name can be given room without resizing the window.
        # The PID cells hold widgets rather than items, and ResizeToContents
        # measures items only -- left to itself the column shrinks to the width of
        # the word "PID" and clips the number, so it gets an explicit width.
        elide_instead_of_wrapping(self.table)
        make_columns_resizable(
            self.table,
            elastic_column=_NAME_COL,
            widths={_PID_COL: self._pid_column_width(), _STATUS_COL: _STATUS_COLUMN_WIDTH},
        )
        self.table.horizontalHeader().setStyleSheet(_header_style(self.palette()))
        # Qt bolds the header section above the current cell, which here means a
        # heading changing weight as a side effect of clicking a row.
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.setStyleSheet(_TABLE_STYLE)
        self.table.verticalHeader().setVisible(False)
        # The table is a control surface, not a document: apart from the name,
        # every cell is either a live readout or a button, so there is nothing
        # worth selecting. The name is the one thing the user owns, and a
        # double-click renames it in place.
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.DoubleClicked)
        # The editor takes focus for itself when it opens, so the table itself
        # still never needs to hold it.
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.itemChanged.connect(self._on_item_changed)

        add_row = QHBoxLayout()
        self.add_service_button = QPushButton("+  Add Service")
        self.add_service_button.setToolTip("Add another Windows service to this list")
        self.add_service_button.clicked.connect(self._on_add_service_clicked)
        add_row.addWidget(self.add_service_button)
        add_row.addStretch()

        # Sits after the stretch, so it stays pinned to the right edge of the row.
        self.refresh_age_label = QLabel(_REFRESH_AGE_NEVER)
        self.refresh_age_label.setToolTip("How old the status and PID readings are")
        add_row.addWidget(self.refresh_age_label)

        bulk_row = QHBoxLayout()
        self.stop_all_button = QPushButton("Stop All")
        self.start_all_button = QPushButton("Start All")
        self.restart_all_button = QPushButton("Restart All")
        self.refresh_button = QPushButton("Refresh")
        self.stop_all_button.clicked.connect(lambda: self._on_bulk_clicked("stop"))
        self.start_all_button.clicked.connect(lambda: self._on_bulk_clicked("start"))
        self.restart_all_button.clicked.connect(lambda: self._on_bulk_clicked("restart"))
        self.refresh_button.clicked.connect(self._start_poll)
        for button in (self.stop_all_button, self.start_all_button, self.restart_all_button, self.refresh_button):
            bulk_row.addWidget(button)

        # The buttons act on the table, so they share its pane and move with it
        # when the split is dragged.
        services_pane = QWidget()
        services_layout = QVBoxLayout(services_pane)
        services_layout.setContentsMargins(0, 0, 0, 0)
        services_layout.addWidget(section_heading("Services"))
        services_layout.addWidget(self.table)
        services_layout.addLayout(add_row)
        services_layout.addLayout(bulk_row)

        self.process_panel = ProcessPanel(
            self._process_controller,
            self._app_config.processes,
            self._config_path,
            self._app_config.add_process_window.refresh_interval_seconds,
        )
        # An add, a removal or a kill all change what the next poll should read,
        # and all of them make a poll still in flight stale.
        self.process_panel.changed.connect(self._on_processes_changed)

        # The two tables split the top pane between them; the outer splitter
        # keeps meaning "tables above, log below", so main_window.splitter_sizes
        # still means what it always did and old configs restore correctly.
        self.tables_splitter = QSplitter(Qt.Orientation.Vertical)
        self.tables_splitter.addWidget(services_pane)
        self.tables_splitter.addWidget(self.process_panel)
        self.tables_splitter.setChildrenCollapsible(False)
        # Only this splitter is given the rule: the log below already reads as a
        # different kind of thing, and a second line would only add furniture.
        self.tables_splitter.setHandleWidth(_TABLES_RULE_GAP)
        self.tables_splitter.setStyleSheet(_splitter_style(self.palette()))

        table_pane = self.tables_splitter

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(_LOG_VIEW_MAX_LINES)

        # Clears the view only. The log file is the record, and a button that
        # quietly truncated it would be a trap.
        log_row = QHBoxLayout()
        self.clear_log_button = QPushButton("Clear")
        self.clear_log_button.setToolTip("Clear the log shown here; the log file is not touched")
        self.clear_log_button.clicked.connect(self.log_view.clear)
        log_row.addWidget(self.clear_log_button)
        log_row.addStretch()

        # Mirrors the table pane: the buttons that act on a pane live in it, so
        # they move with it when the split is dragged.
        log_pane = QWidget()
        log_layout = QVBoxLayout(log_pane)
        log_layout.setContentsMargins(0, 0, 0, 0)
        log_layout.addWidget(self.log_view)
        log_layout.addLayout(log_row)

        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.addWidget(table_pane)
        self.splitter.addWidget(log_pane)
        # Neither pane may be dragged shut: a collapsed pane looks like a bug and
        # leaves no handle-adjacent area to drag it back open.
        self.splitter.setChildrenCollapsible(False)

        central = QWidget()
        layout = QVBoxLayout(central)
        layout.addWidget(self.splitter)
        self.setCentralWidget(central)

    def _pid_column_width(self) -> int:
        """Room for the widest PID Windows hands out, plus the kill button and the
        insets on either side of the pair."""
        return (
            self.fontMetrics().horizontalAdvance("0" * _PID_DIGITS)
            + _ROW_BUTTON_SIZE
            + 2 * _ROW_BUTTON_GAP
            + _PID_CELL_PADDING
        )

    def _restore_splitter_sizes(self, sizes: Optional[List[int]]) -> None:
        if sizes is not None:
            self.splitter.setSizes(sizes)
            return
        total = max(self.height(), sum(_DEFAULT_SPLIT_RATIO))
        top = total * _DEFAULT_SPLIT_RATIO[0] // sum(_DEFAULT_SPLIT_RATIO)
        self.splitter.setSizes([top, total - top])

    def _restore_tables_splitter_sizes(self, sizes: Optional[List[int]]) -> None:
        if sizes is not None:
            self.tables_splitter.setSizes(sizes)
            return
        total = max(self.height(), sum(_DEFAULT_TABLES_SPLIT_RATIO))
        top = total * _DEFAULT_TABLES_SPLIT_RATIO[0] // sum(_DEFAULT_TABLES_SPLIT_RATIO)
        self.tables_splitter.setSizes([top, total - top])

    def _icon(self, name: str) -> QIcon:
        """A row-button glyph in the palette's text colour, so the icons stay
        legible if the system switches to a dark theme."""
        return line_icon(name, self.palette().color(QPalette.ColorRole.Text), ratio=self.devicePixelRatio())

    def _icon_button(self, object_name: str, icon_name: str, tooltip: str) -> QPushButton:
        button = QPushButton()
        button.setObjectName(object_name)
        button.setIcon(self._icon(icon_name))
        button.setToolTip(tooltip)
        button.setFixedSize(_ROW_BUTTON_SIZE, _ROW_BUTTON_SIZE)
        button.setStyleSheet(ICON_BUTTON_STYLE)
        return button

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
        name_item.setToolTip("Double-click to rename")
        self.table.setItem(row, _NAME_COL, name_item)
        status_item = QTableWidgetItem(ServiceStatus.UNKNOWN.value)
        # Only the name is the user's to change; the status is a readout.
        status_item.setFlags(status_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.table.setItem(row, _STATUS_COL, status_item)
        self.table.blockSignals(False)

        # The PID cell carries its own kill button, so it is a widget rather than
        # an item: the number and the button that acts on it belong together.
        pid_widget = QWidget()
        pid_layout = QHBoxLayout(pid_widget)
        pid_layout.setContentsMargins(_ROW_BUTTON_GAP, 0, _ROW_BUTTON_GAP, 0)
        pid_label = QLabel("—")
        pid_label.setObjectName("pid_label")
        pid_layout.addWidget(pid_label)
        pid_layout.addStretch()
        kill_button = self._icon_button("kill_button", "kill", _KILL_TOOLTIP)
        # Nothing to kill until a poll reports a PID.
        kill_button.setEnabled(False)
        kill_button.clicked.connect(lambda _, s=svc: self._on_kill_clicked(s))
        pid_layout.addWidget(kill_button)
        self.table.setCellWidget(row, _PID_COL, pid_widget)

        actions_widget = QWidget()
        actions_layout = QHBoxLayout(actions_widget)
        actions_layout.setContentsMargins(_ROW_BUTTON_GAP, 0, _ROW_BUTTON_GAP, 0)
        actions_layout.setSpacing(_ROW_BUTTON_GAP)

        for action, tooltip in (("stop", "Stop"), ("start", "Start"), ("restart", "Restart")):
            button = self._icon_button(f"{action}_button", action, tooltip)
            button.clicked.connect(lambda _, s=svc, a=action: self._on_row_action_clicked(s, a))
            actions_layout.addWidget(button)

        self.table.setCellWidget(row, _ACTIONS_COL, actions_widget)

        # The trash button sits in its own column rather than alongside the action
        # buttons: those get disabled for a service that is not installed, which is
        # exactly the case where removing it is what you want to do.
        remove_widget = QWidget()
        remove_layout = QHBoxLayout(remove_widget)
        remove_layout.setContentsMargins(_ROW_BUTTON_GAP, 0, _ROW_BUTTON_GAP, 0)
        remove_button = self._icon_button(
            "remove_button", "remove", "Remove this service from the list"
        )
        remove_button.clicked.connect(lambda _, s=svc: self._on_remove_clicked(s))
        remove_layout.addWidget(remove_button)
        self.table.setCellWidget(row, _REMOVE_COL, remove_widget)

    def _pid_label(self, row: int) -> Optional[QLabel]:
        widget = self.table.cellWidget(row, _PID_COL)
        return None if widget is None else widget.findChild(QLabel, "pid_label")

    def _kill_button(self, row: int) -> Optional[QPushButton]:
        widget = self.table.cellWidget(row, _PID_COL)
        return None if widget is None else widget.findChild(QPushButton, "kill_button")

    def _set_item_text(self, item: QTableWidgetItem, text: str) -> None:
        """Write to an item without the change coming back round as an edit."""
        self.table.blockSignals(True)
        item.setText(text)
        self.table.blockSignals(False)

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
            self._set_item_text(item, svc.display_name)
            return

        self._set_item_text(item, new_name)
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

    def _row_of(self, name: str) -> Optional[int]:
        for row, svc in enumerate(self._services):
            if svc.name == name:
                return row
        return None

    def _on_add_service_clicked(self) -> None:
        dialog = AddServiceDialog(
            self._controller,
            {svc.name for svc in self._services},
            self._app_config.add_service_window.refresh_interval_seconds,
            self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._add_services(dialog.services_to_add)

    def _add_services(self, services: List[ServiceConfig]) -> None:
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
        self._start_poll()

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
        self._start_poll()

    def _append_log(self, line: str) -> None:
        self.log_view.appendPlainText(line)

    def _on_processes_changed(self) -> None:
        # Any poll still in flight read the machine before this change landed.
        self._action_epoch += 1
        self._start_poll()

    def _start_poll(self) -> None:
        # Guarded by a flag rather than isRunning(), the way the Add Service
        # dialog guards its loads: a QThread's reported state lags both ends of
        # its run.
        if self._polling:
            # Remembered rather than dropped: the request a just-finished action
            # makes is the one that most needs to happen, and it is also the one
            # most likely to arrive while a poll is still out.
            self._poll_pending = True
            return
        self._polling = True
        self._poll_pending = False

        worker = PollWorker(
            self._controller,
            self._services,
            self._process_controller,
            self.process_panel.tracked(),
        )
        # Captured now, so the result can be checked against the epoch in force
        # when the poll began rather than the one in force when it lands.
        epoch = self._action_epoch
        worker.poll_finished.connect(
            lambda results, epoch=epoch: self._on_poll_finished(epoch, results)
        )
        self._poll_worker = worker
        # Also held in _workers: _on_poll_finished may start the next poll and
        # reassign _poll_worker while this thread is still winding down, and
        # dropping the last reference to a live QThread aborts the process.
        self._workers.append(worker)
        worker.finished.connect(
            lambda w=worker: self._workers.remove(w) if w in self._workers else None
        )
        worker.start()

    def _on_tick(self) -> None:
        self._update_refresh_age()
        for name in list(self._action_deadlines):
            row = self._row_of(name)
            if row is not None:
                self._render_status(row)

    def _update_refresh_age(self) -> None:
        if self._last_refresh is None:
            self.refresh_age_label.setText(_REFRESH_AGE_NEVER)
            return
        seconds = int(time.monotonic() - self._last_refresh)
        self.refresh_age_label.setText(f"refreshed {seconds}s ago")

    def _render_status(self, row: int) -> None:
        """Write the status cell from the last poll, or from a wait in progress.

        A live wait replaces the polled status rather than decorating it: during
        the wait that follows a kill the SCM has not caught up and still answers
        Running, which is the one thing this cell must not say."""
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
            item.setText(f"{_WAIT_LABELS[phase]}… {remaining}s")
            item.setForeground(_STATUS_COLORS[_WAIT_COLORS[phase]])
            return

        status = self._last_status.get(name)
        if status is not None:
            item.setText(status.value)
            item.setForeground(_STATUS_COLORS[status])

    def _render_pid(self, row: int, pid: Optional[int]) -> None:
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

    def _on_poll_finished(self, epoch: int, result: PollResult) -> None:
        self._polling = False
        if self._poll_pending:
            # Started before the staleness check below, so a discarded poll still
            # gets replaced by a fresh one rather than leaving the row unpolled.
            self._start_poll()

        if epoch != self._action_epoch:
            # This poll read the services before the most recent action finished,
            # so it describes a machine that no longer exists. Letting it land
            # would put the pre-action status back on screen, and hold it there
            # until the poll after this one.
            return

        # Measures the age of the data on screen, so the automatic poll resets it
        # too: the number normally sits near zero and climbs only when polling
        # stalls, which is the condition worth seeing.
        self._last_refresh = time.monotonic()
        self._update_refresh_age()

        if result.processes is not None:
            # None means the scan failed; the table keeps what it had rather than
            # reporting every source as gone.
            self.process_panel.apply_poll(result.processes)

        results = result.services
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

            if svc.name not in self._busy_services:
                self._set_row_buttons_enabled(row, info.status != ServiceStatus.NOT_INSTALLED)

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

    def _new_action_wait(self, service_names: List[str]) -> ActionWaitBridge:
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
        self._action_epoch += 1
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
        # Any poll still in flight read this service before the action landed.
        self._action_epoch += 1
        # After the deadline is cleared, so the outcome is not painted over by a
        # countdown that has already finished.
        self._apply_action_outcome(result)
        row = self._row_of(svc.name)
        if row is not None:
            self._set_row_buttons_enabled(row, True)
        if not self._busy_services:
            # Only re-enable bulk once no other row action is still in flight.
            self._set_bulk_buttons_enabled(True)
        self._start_poll()

    def _on_bulk_clicked(self, action: str) -> None:
        reply = QMessageBox.question(
            self,
            "Confirm",
            f"This will {action} {len(self._services)} services. Continue?",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        # The log is a running stream from several services at once; marking both
        # ends of a bulk run is what makes its lines findable as a block.
        self._bulk_label = _BULK_LABELS[action]
        self._logger.info(f"--- {self._bulk_label}: {len(self._services)} services ---")

        for row in range(len(self._services)):
            self._busy_services.add(self._services[row].name)
            self._set_row_buttons_enabled(row, False)

        self._set_bulk_buttons_enabled(False)

        wait = self._new_action_wait([svc.name for svc in self._services])
        action_func = {
            "stop": lambda: self._controller.stop_all(self._services, wait),
            "start": lambda: self._controller.start_all(self._services, wait),
            "restart": lambda: self._controller.restart_all(self._services, wait),
        }[action]

        worker = ActionWorker(action_func)
        worker.action_finished.connect(self._on_bulk_action_finished)
        self._workers.append(worker)
        worker.finished.connect(lambda w=worker: self._workers.remove(w) if w in self._workers else None)
        worker.start()

    def _set_bulk_buttons_enabled(self, enabled: bool) -> None:
        # Add Service is disabled alongside the bulk buttons: a bulk action holds a
        # reference to the service list, and growing it mid-run would change the set
        # of services that action is working through. Removal is disabled for the
        # same reason, plus a removed row would leave its worker reporting into a
        # row that no longer exists.
        for button in (self.stop_all_button, self.start_all_button, self.restart_all_button):
            # Nothing to act on when the list is empty.
            button.setEnabled(enabled and bool(self._services))
        self.add_service_button.setEnabled(enabled)
        for row in range(self.table.rowCount()):
            self._set_remove_button_enabled(row, enabled)

    def _set_remove_button_enabled(self, row: int, enabled: bool) -> None:
        remove_widget = self.table.cellWidget(row, _REMOVE_COL)
        if remove_widget is None:
            return
        for button in remove_widget.findChildren(QPushButton):
            button.setEnabled(enabled)

    def _on_bulk_action_finished(self, results: Union[List[ActionResult], Exception]) -> None:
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
        self._action_epoch += 1
        if not isinstance(results, Exception):
            for result in results:
                self._apply_action_outcome(result)
        self._set_bulk_buttons_enabled(True)
        self._start_poll()

    def _changed_layout_fields(self) -> dict:
        """The window and pane sizes worth writing back, skipping any that would
        make the config unloadable or that the user never changed.

        Keys are relative to the `main_window` section, which is where they live."""
        saved = self._app_config.main_window
        fields = {}

        sizes = list(self.splitter.sizes())
        # A window closed before it was ever laid out reports zero-height panes.
        # Persisting that would write a config the app then refuses to load.
        if len(sizes) == 2 and all(size > 0 for size in sizes):
            if sizes != saved.splitter_sizes:
                fields["splitter_sizes"] = sizes

        tables_sizes = list(self.tables_splitter.sizes())
        # A window closed before it was ever laid out reports zero-height panes;
        # persisting that would write a config the app then refuses to load.
        if len(tables_sizes) == 2 and all(size > 0 for size in tables_sizes):
            if tables_sizes != saved.tables_splitter_sizes:
                fields["tables_splitter_sizes"] = tables_sizes

        # A maximized window would otherwise save the size of the screen, and
        # reopen filling it without being maximized.
        size = self.normalGeometry().size() if self.isMaximized() or self.isFullScreen() else self.size()
        if size.width() >= MIN_WINDOW_DIMENSION and size.height() >= MIN_WINDOW_DIMENSION:
            if size.width() != saved.width:
                fields["width"] = size.width()
            if size.height() != saved.height:
                fields["height"] = size.height()

        return fields

    def _save_window_layout(self) -> None:
        # Rewriting the config reformats it, so don't touch the file at all when
        # nothing moved, and write everything that did move in one go.
        fields = self._changed_layout_fields()
        if not fields:
            return
        try:
            update_config_section(self._config_path, "main_window", fields)
        except Exception as exc:
            # The user is on their way out; a dialog here would be in the way, and
            # losing a pane position is not worth blocking the close for -- nor is
            # it worth an exception escaping closeEvent, so this catches broadly.
            self._logger.warning("Could not save the window layout: %s", exc)

    def closeEvent(self, event) -> None:
        """Give in-flight worker threads a chance to finish before the window (and
        its references to them) go away — otherwise Qt aborts with
        'QThread: Destroyed while thread is still running'."""
        self._poll_timer.stop()
        self._tick_timer.stop()
        if self._poll_worker is not None and self._poll_worker.isRunning():
            self._poll_worker.wait(_WORKER_SHUTDOWN_WAIT_MS)
        for worker in list(self._workers):
            if worker.isRunning():
                worker.wait(_WORKER_SHUTDOWN_WAIT_MS)
        # The panel keeps its own kill threads, and being a child widget it never
        # gets a close event of its own to drain them on.
        self.process_panel.wait_for_workers(_WORKER_SHUTDOWN_WAIT_MS)
        self._save_window_layout()
        event.accept()
