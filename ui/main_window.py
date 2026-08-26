"""The window shell: splitters, the log pane, and the poll loop both tables hang
off. The services table lives in ServicesPanel; the processes table in
ProcessPanel."""


import logging

from PySide6.QtCore import QEvent, QSize, Qt, QTimer
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHBoxLayout,
    QLineEdit,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from config import (
    MIN_WINDOW_DIMENSION,
    AppConfig,
    update_config_section,
    update_config_sections,
)
from controller import ServiceController
from logger import QtLogEmitter
from ui.process_panel import ProcessPanel
from ui.services_panel import ServicesPanel
from ui.tables import (
    _shifted,
    CONTROL_BUTTON_STYLE,
    section_heading,
    row_icon_button,
)
from ui.tray_icon import ServicesTrayIcon
from worker import PollResult, PollWorker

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

# Space above and below the rule on the handle between the two tables. Qt lays
# the handle out as margin, then border, then handleWidth of interior -- so the
# same number in both places puts the line in the middle of the band, and the
# band stays 13px tall, which is enough of a target to drag.
_TABLES_RULE_GAP = 6

# The compact window's width, and it does not resize: a glance-and-act surface.
# Anything the user drags out of this would only be a second geometry to
# remember alongside the full form's. The height is not a constant -- the
# window hugs its two lists, however many collapsed rows they hold (see
# _adjust_compact_height).
_COMPACT_WIDTH = 430

# A last-resort floor for the hug: an empty pair of lists still has to read as
# a window. Real content stands well above it -- it must never add white space
# under short lists, which is the one thing the hug exists to prevent.
_COMPACT_MIN_HEIGHT = 120

# Headroom kept between the fitted compact height and the working screen's
# bottom when an unfolded group would otherwise run off it.
_COMPACT_SCREEN_SLACK = 60

# Qt's ceiling for one widget dimension, used to lift the fixed-size compact
# window's maximum back off on the way to the full form.
_MAX_WIDGET_DIMENSION = 16777215

_logger = logging.getLogger("service_control")

# The log pane is frameless, so a focused one looks exactly like an idle one.
# Same neutral ring family as CONTROL_BUTTON_STYLE: scoped to :focus, so the
# document keeps its borderless look otherwise.
_LOG_FOCUS_STYLE = """
QPlainTextEdit:focus {
    border: 1px solid rgba(127, 127, 127, 170);
}
"""


def _view_is_editing(widget: QWidget) -> bool:
    """True when `widget` sits inside an item view that has an editor open --
    an Esc there belongs to the rename, not to dropping the selection."""
    parent = widget.parentWidget()
    while parent is not None:
        if isinstance(parent, QAbstractItemView):
            return parent.state() == QAbstractItemView.State.EditingState
        parent = parent.parentWidget()
    return False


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
        # Stored before _build_ui(), which constructs both panels from them.
        self._process_controller = process_controller
        # Bumped every time an action finishes or either table changes. A poll
        # started under an earlier epoch read the machine before that change
        # landed, so what it brings back is discarded instead of overwriting
        # what the change achieved.
        self._action_epoch = 0
        # Only one poll runs at a time; this remembers a request that arrived
        # while one was already in flight.
        self._polling = False
        self._poll_pending = False
        self._workers: list = []  # keep strong refs so QThreads aren't GC'd mid-run
        self._poll_worker = None
        # The keyboard walk's ordered stops; filled in by _refresh_tab_stops()
        # at the end of _build_ui() and retaken whenever rows change.
        self._tab_stops: list = []

        # Which of the window's two forms is showing, and what the full form
        # looked like the compact one was entered -- so switching back puts it
        # where switching away found it. Seeded from the config, which is also
        # what decides the form the app opens in.
        self._form = "full"
        self._full_size = QSize(
            app_config.main_window.width, app_config.main_window.height
        )
        self._full_maximized = app_config.main_window.maximized
        # Seeded from the config like the size above it: a session that opens
        # compact enters that form before the window is ever laid out, and
        # nothing measured there is worth capturing. Without the saved
        # proportions standing here already, the first trip up to the full form
        # would hand it a ratio nothing chose instead of the user's layout.
        self._full_splitter_sizes: list[int] | None = app_config.main_window.splitter_sizes
        self._full_tables_splitter_sizes: list[int] | None = (
            app_config.main_window.tables_splitter_sizes
        )

        self._build_ui()
        # Tab and Backtab inside this window are rerouted through the window's
        # own traversal (see eventFilter): delivered to the focused widget they
        # die inside the item views, whose cell widgets Qt will not walk to.
        QApplication.instance().installEventFilter(self)

        self._restore_splitter_sizes(app_config.main_window.splitter_sizes)
        self._restore_tables_splitter_sizes(app_config.main_window.tables_splitter_sizes)
        # Each table's widths live in their own config section. Applied after the
        # panels are built (their headers carry the resize modes the restore
        # filters on), before showing; entries naming no known column are
        # dropped by the panel.
        for panel, table_config in (
            (self.services_panel, app_config.services_table),
            (self.process_panel, app_config.processes_table),
        ):
            if table_config.column_widths is not None:
                panel.restore_column_widths(table_config.column_widths)
        # Applied after the sizes: width/height are the geometry a restored
        # window comes back at, and maximizing keeps them for un-maximizing.
        # Skipped when the compact form is what was last used -- its fixed size
        # replaces all of it for this session, and the flag stays stored for the
        # trip back to the full form.
        if app_config.main_window.maximized and app_config.main_window.form != "compact":
            self.setWindowState(self.windowState() | Qt.WindowState.WindowMaximized)

        # Open in whichever form was last used; "full" is the default and needs
        # nothing here. The choice is written back the moment it is switched,
        # not on close, so a crash cannot undo it.
        if app_config.main_window.form == "compact":
            self._enter_compact(persist=False)

        log_emitter.log_emitted.connect(self._append_log)

        # A tray icon is a bonus, not a requirement: desktops without a tray
        # (or a Windows Explorer running without one) still get the full app.
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray_icon = ServicesTrayIcon(self)
            self.tray_icon.show()
        else:
            self.tray_icon = None

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(int(app_config.main_window.poll_interval_seconds * 1000))
        self._poll_timer.timeout.connect(self._start_poll)
        self._poll_timer.start()

        # The countdown and the refresh age both change once a second.
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(1000)
        self._tick_timer.timeout.connect(lambda: self.services_panel.tick())
        self._tick_timer.start()

        self._start_poll()

    def _build_ui(self) -> None:
        self.services_panel = ServicesPanel(
            self._controller,
            self._app_config.services,
            self._config_path,
            add_refresh_seconds=self._app_config.add_service_window.refresh_interval_seconds,
        )
        # An add, a removal or an action finishing all change what the next poll
        # should read, and make any poll still in flight stale.
        self.services_panel.changed.connect(self._on_services_changed)
        self.services_panel.progressed.connect(self._bump_epoch)
        # Adds and removals change which row buttons exist, so the Tab walk is
        # relaid alongside the re-poll they trigger.
        self.services_panel.changed.connect(self._refresh_tab_stops)
        # The compact window's bulk icons mirror the real buttons' enabled
        # state, whose rules live inside the panel: every path that moves it
        # announces itself through one of these two signals.
        self.services_panel.changed.connect(self._sync_bulk_mirrors)
        self.services_panel.progressed.connect(self._sync_bulk_mirrors)

        # The two tables split the top pane between them; the outer splitter
        # keeps meaning "tables above, log below", so main_window.splitter_sizes
        # still means what it always did and old configs restore correctly.
        self.tables_splitter = QSplitter(Qt.Orientation.Vertical)
        self.tables_splitter.addWidget(self.services_panel)
        self.tables_splitter.addWidget(self._build_process_pane())
        self.tables_splitter.setChildrenCollapsible(False)
        # Only this splitter is given the rule: the log below already reads as a
        # different kind of thing, and a second line would only add furniture.
        self.tables_splitter.setHandleWidth(_TABLES_RULE_GAP)
        self.tables_splitter.setStyleSheet(_splitter_style(self.palette()))

        table_pane = self.tables_splitter

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        # A read-only viewer still eats Tab as an edit keystroke unless told
        # otherwise -- the dead end the whole Tab walk used to die in.
        self.log_view.setTabChangesFocus(True)
        self.log_view.setMaximumBlockCount(_LOG_VIEW_MAX_LINES)
        # The walk skips this viewer, but a click lands focus here: show it,
        # or the document reads as focused-nowhere the same as every button
        # whose ring Windows declines to draw.
        self.log_view.setStyleSheet(_LOG_FOCUS_STYLE)

        # Clears the view only. The log file is the record, and a button that
        # quietly truncated it would be a trap.
        log_row = QHBoxLayout()
        self.clear_log_button = QPushButton("Clear")
        self.clear_log_button.setToolTip("Clear the log shown here; the log file is not touched")
        self.clear_log_button.setStyleSheet(CONTROL_BUTTON_STYLE)
        self.clear_log_button.clicked.connect(self.log_view.clear)
        # The far end of the last row is where a window's exit conventionally
        # lives. A real close -- the same path as the title bar's X and the
        # tray's Exit -- so workers drain and the layout is written back.
        self.close_button = QPushButton("Close")
        self.close_button.setStyleSheet(CONTROL_BUTTON_STYLE)
        self.close_button.clicked.connect(self.close)
        # Beside Close, not past it: the corner stays the window's exit, and the
        # way down to the small window sits just inside it.
        self.compact_button = QPushButton("Compact")
        self.compact_button.setToolTip("Switch to the small window: both lists as lamps and buttons, nothing else")
        self.compact_button.setStyleSheet(CONTROL_BUTTON_STYLE)
        self.compact_button.clicked.connect(self._on_compact_clicked)
        log_row.addWidget(self.clear_log_button)
        log_row.addStretch()
        log_row.addWidget(self.compact_button)
        log_row.addWidget(self.close_button)

        # Mirrors the table pane: the buttons that act on a pane live in it, so
        # they move with it when the split is dragged.
        # The heading gives the log the same "this gap separates groups" reading
        # the two tables get from theirs -- without it the pane reads as the
        # bottom half of the process list.
        log_pane = QWidget()
        log_layout = QVBoxLayout(log_pane)
        log_layout.setContentsMargins(0, 0, 0, 0)
        log_layout.addWidget(section_heading("Log"))
        log_layout.addWidget(self.log_view)
        log_layout.addLayout(log_row)

        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.addWidget(table_pane)
        self.splitter.addWidget(log_pane)
        # Same drawn rule between the panes as inside them: one visual language
        # for "these are separate sections". Width alone is empty space -- the
        # stylesheet is what paints the line.
        self.splitter.setHandleWidth(_TABLES_RULE_GAP)
        self.splitter.setStyleSheet(_splitter_style(self.palette()))
        # Neither pane may be dragged shut: a collapsed pane looks like a bug and
        # leaves no handle-adjacent area to drag it back open.
        self.splitter.setChildrenCollapsible(False)

        central = QWidget()
        layout = QVBoxLayout(central)
        # Default margins stay: they are the frame of air between the controls
        # and the window border, and zeroing them left the bottom row touching
        # the edge. The two forms are pages of one stack: the full form as built
        # above, and the compact one the panels move into when it is switched
        # to. Only the current page's controls exist as far as the keyboard walk
        # is concerned; a stacked-away page is hidden, which the walk skips.
        self.mode_stack = QStackedWidget()
        full_page = QWidget()
        full_layout = QVBoxLayout(full_page)
        full_layout.setContentsMargins(0, 0, 0, 0)
        full_layout.addWidget(self.splitter)
        self.mode_stack.addWidget(full_page)
        self.compact_page = self._build_compact_page()
        self.mode_stack.addWidget(self.compact_page)
        layout.addWidget(self.mode_stack)
        self.setCentralWidget(central)

        # Every control exists now, so the traversal can be laid out in screen
        # order rather than the order Qt happened to build things in.
        self._refresh_tab_stops()
        self._sync_bulk_mirrors()

    def _build_compact_page(self) -> QWidget:
        """The small window's shell: the two panels' slots and the bottom row of
        bulk icons and the way back.

        No captions of its own: each panel already carries its heading inside
        itself (the same one the full form shows), so a second pair here would
        name each list twice. The panels themselves are NOT placed here -- they
        still belong to the full form's splitters until _enter_compact() moves
        them, so this page is built once with gaps the panels slot into."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(8, 4, 8, 8)
        # Slots: panel, panel -- the panels land on the first two indices in
        # _enter_compact.
        bulk_row = QHBoxLayout()
        bulk_row.setContentsMargins(0, 0, 0, 0)
        # The same glyphs the service rows carry, doing what the full form's
        # Stop All / Start All / Restart All buttons do -- through the panel's
        # public entry point, so every guard those buttons carry applies.
        self.stop_all_mirror_button = row_icon_button(self, "bulk_stop_button", "stop", "Stop All")
        self.start_all_mirror_button = row_icon_button(self, "bulk_start_button", "start", "Start All")
        self.restart_all_mirror_button = row_icon_button(
            self, "bulk_restart_button", "restart", "Restart All"
        )
        for action, button in (
            ("stop", self.stop_all_mirror_button),
            ("start", self.start_all_mirror_button),
            ("restart", self.restart_all_mirror_button),
        ):
            button.clicked.connect(lambda _, a=action: self._on_bulk_mirror_clicked(a))
            bulk_row.addWidget(button)
        bulk_row.addStretch()

        self.full_view_button = QPushButton("Full view")
        self.full_view_button.setToolTip("Switch back to the full window")
        self.full_view_button.setStyleSheet(CONTROL_BUTTON_STYLE)
        self.full_view_button.clicked.connect(self._on_full_view_clicked)
        bulk_row.addWidget(self.full_view_button)

        layout.addLayout(bulk_row)
        return page

    def _on_compact_clicked(self) -> None:
        self._enter_compact()

    def _on_full_view_clicked(self) -> None:
        self._leave_compact()

    def _on_bulk_mirror_clicked(self, action: str) -> None:
        self.services_panel.request_bulk_action(action)
        # request_bulk_action runs the confirmation dialog first; only after it
        # comes back do the real buttons grey out. One sync here catches that
        # without waiting for the run's first progress signal.
        self._sync_bulk_mirrors()

    def _sync_bulk_mirrors(self) -> None:
        """Copy the real bulk buttons' enabled state onto the compact window's
        icon stand-ins, which sit outside the panel that owns the rules."""
        panel = self.services_panel
        for mirror, source in (
            (self.stop_all_mirror_button, panel.stop_all_button),
            (self.start_all_mirror_button, panel.start_all_button),
            (self.restart_all_mirror_button, panel.restart_all_button),
        ):
            mirror.setEnabled(source.isEnabled())

    def eventFilter(self, obj, event) -> bool:
        """Own Tab, Backtab and Esc for this window.

        Delivered the normal way -- to whatever holds focus -- Tab dies inside
        the item views: a press on a row button hands it to that button's
        focusNextPrevChild, and Qt's search from inside a view's cell widgets
        comes back empty. So the walk is done here instead, stepping through
        `_tab_stops` -- the enabled controls snapped in screen order by
        `_refresh_tab_stops` -- which also sidesteps setTabOrder entirely:
        Qt silently drops a pair whose second widget is disabled, and row
        buttons recreated by a poll land at the end of Qt's own chain until
        something re-splices them. Esc steps out of keyboard navigation
        altogether by dropping focus -- except inside line edits, where Esc
        still means "cancel this edit". Only keys aimed inside this window are
        taken; dialogs keep their native behaviour."""
        if (
            event.type() == QEvent.Type.KeyPress
            and isinstance(obj, QWidget)
            and obj.window() is self
        ):
            key = event.key()
            forward = key == Qt.Key.Key_Tab
            if forward or key == Qt.Key.Key_Backtab:
                stops = self._live_stops()
                if stops:
                    try:
                        self._step_focus(stops, forward)
                    except Exception:
                        # A dead walk must never eat the keys silently: fall
                        # back to Qt's own traversal and leave a trace in the
                        # log the user can actually find.
                        _logger.exception("keyboard walk failed; using Qt's")
                        return super().eventFilter(obj, event)
                    return True
            if (
                key == Qt.Key.Key_Escape
                and not isinstance(obj, QLineEdit)
                and not _view_is_editing(obj)
            ):
                focused = QApplication.focusWidget()
                if focused is not None:
                    # Nothing stays selected: navigation starts fresh from the
                    # first control on the next Tab.
                    focused.clearFocus()
                return True
        return super().eventFilter(obj, event)

    def _live_stops(self) -> list:
        """The snapshot with dead entries dropped.

        Rows a poll recreated leave the previous buttons deleted on the C++
        side while this window still holds their wrappers; touching one raises
        RuntimeError, and an exception escaping an event filter is swallowed
        by Qt -- which would eat every later Tab. Probing each entry prunes
        them and retakes the snapshot the first time one is found.

        isVisibleTo(self) rather than isVisible(): plain isVisible() is False
        for every widget whose window has not been shown yet, which would
        report the entire walk as dead on the first snapshot."""
        live = []
        for stop in self._tab_stops:
            try:
                # And not isHidden(): a control on the stacked-away form's page
                # is not hidden itself -- its page is -- so isHidden() would
                # leave the inactive form's controls in the walk, where
                # setFocus() silently does nothing and the walk stalls for
                # good. isVisibleTo answers "visible if the window were shown",
                # which covers the page switch and the pre-show snapshot alike.
                if stop.isVisibleTo(self) and stop.isEnabled():
                    live.append(stop)
            except RuntimeError:
                continue
        if len(live) != len(self._tab_stops):
            # Something in the snapshot is gone or no longer walkable; retake it
            # from the live widgets rather than trusting the pruned copy.
            self._refresh_tab_stops()
            return self._tab_stops
        return live

    def _step_focus(self, stops: list, forward: bool) -> None:
        """Move focus to the neighbour of the current stop, wrapping at both
        ends of the ring."""
        try:
            index = stops.index(QApplication.focusWidget())
        except ValueError:
            # Focus sits outside the walk (a clicked-in log view, nothing at
            # all): Tab enters at the top, Backtab at the bottom.
            index = 0 if forward else len(stops) - 1
        else:
            index = (index + (1 if forward else -1)) % len(stops)
        stops[index].setFocus()

    def _refresh_tab_stops(self) -> None:
        """Snapshot the enabled controls, in on-screen order, for the walk.

        Left to itself Qt follows widget creation order, which scatters the
        stops -- and its setTabOrder chain is hostile to a live table: pairs
        into disabled buttons silently never take, and row widgets a poll
        recreates land at the end of the chain until re-spliced. A plain list
        sidesteps all of it; rows come and go as services are added and removed
        and as polls fill the process table, so the snapshot is retaken each
        time a panel reports a change or a poll lands. The log view is skipped
        deliberately: a read-only document takes a focus stop but shows no
        clear selection, which reads as the walk landing on nothing.

        Hidden controls are skipped as firmly as disabled ones: a continuation
        row inside an expanded process group hides its source buttons without
        disabling them, and setFocus() on a hidden widget silently does nothing
        -- so taking one as a stop would move the index, leave focus where it
        was, and stall the walk there for good. Visibility is judged with
        isVisibleTo(this window), so controls on whichever form is stacked away
        are skipped too: they are not hidden themselves, only their page is."""
        services = self.services_panel
        process = self.process_panel
        self._tab_stops = [
            widget
            for widget in (
                *services.row_action_buttons(),
                services.add_service_button,
                services.stop_all_button,
                services.start_all_button,
                services.restart_all_button,
                services.refresh_button,
                *process.row_action_buttons(),
                process.add_process_button,
                self.clear_log_button,
                self.compact_button,
                self.close_button,
                self.stop_all_mirror_button,
                self.start_all_mirror_button,
                self.restart_all_mirror_button,
                self.full_view_button,
            )
            if widget.isVisibleTo(self) and widget.isEnabled()
        ]

    def _build_process_pane(self) -> ProcessPanel:
        self.process_panel = ProcessPanel(
            self._process_controller,
            self._app_config.processes,
            self._config_path,
            self._app_config.add_process_window.refresh_interval_seconds,
        )
        # An add, a removal or a kill all change what the next poll should read,
        # and all of them make a poll still in flight stale.
        self.process_panel.changed.connect(self._on_services_changed)
        # Same reason as the services panel: its row buttons come and go.
        self.process_panel.changed.connect(self._refresh_tab_stops)
        # Folding a group changes the rows without changing the data, so it
        # deliberately emits no `changed` -- but the buttons it adds and removes
        # still belong in the walk, and nothing else would retake the snapshot
        # until the next poll happened to land. The compact window also hugs
        # its rows, so a fold or unfold re-fits its height.
        self.process_panel.rows_changed.connect(self._refresh_tab_stops)
        self.process_panel.rows_changed.connect(self._request_compact_refit)
        return self.process_panel

    # -- switching forms --

    @staticmethod
    def _valid_splitter_sizes(splitter: QSplitter) -> list[int] | None:
        """The splitter's current pane sizes, unless any pane measures zero --
        a window closed before it was ever laid out reports those, and they
        would restore as nonsense."""
        sizes = list(splitter.sizes())
        if len(sizes) == 2 and all(size > 0 for size in sizes):
            return sizes
        return None

    def _clear_own_focus(self) -> None:
        """Drop focus before a form switch reparents the panels out from under
        it -- but only this window's focus. focusWidget() is application-wide,
        and the same `window() is self` guard the key filter carries keeps a
        dialog's focus out of it."""
        focused = QApplication.focusWidget()
        if focused is not None and focused.window() is self:
            focused.clearFocus()

    def _enter_compact(self, persist: bool = True) -> None:
        """Fold the window down to its compact form.

        The two panels move out of the full form's splitters and into the
        compact page's slots -- the same live panels, so polls, actions, waits
        and busy states carry straight across -- the window takes its fixed
        compact size, and what the full form looked like is remembered for the
        way back."""
        if self._form == "compact":
            return

        self._clear_own_focus()

        if self.isVisible():
            # Only a shown window can answer any of these: the startup path
            # enters the compact form before show(), where isMaximized() is
            # always False and the splitters report whatever their unlaid-out
            # minimums happen to be -- nonzero, so no validity check catches
            # them, and close enough to real numbers to look like an answer.
            # Everything seeded from the config has to survive that, all the way
            # to the trip back up to the full form.
            if self.isMaximized() or self.isFullScreen():
                # Both come back as maximized; a full-screen session is rare
                # enough that maximizing is a fine place to land.
                self._full_maximized = True
            else:
                self._full_maximized = False
                self._full_size = self.size()
            self._full_splitter_sizes = (
                self._valid_splitter_sizes(self.splitter) or self._full_splitter_sizes
            )
            self._full_tables_splitter_sizes = (
                self._valid_splitter_sizes(self.tables_splitter)
                or self._full_tables_splitter_sizes
            )

        # Out of the splitters, into the compact page's slots: panel, panel.
        self.services_panel.setParent(None)
        self.process_panel.setParent(None)
        layout = self.compact_page.layout()
        layout.insertWidget(0, self.services_panel)
        layout.insertWidget(1, self.process_panel)

        self.services_panel.set_compact(True)
        self.process_panel.set_compact(True)

        self.mode_stack.setCurrentWidget(self.compact_page)
        self._form = "compact"
        # Fixed, not resizable -- but the height is the lists', not a constant:
        # the window hugs its rows (see _adjust_compact_height).
        self.setFixedWidth(_COMPACT_WIDTH)
        self._adjust_compact_height()
        # One more pass once the event loop has polished the reparented panels
        # -- measured straight away, neither their rows nor the layout's own
        # cached minimum are trustworthy yet.
        self._request_compact_refit()
        self._sync_bulk_mirrors()
        self._refresh_tab_stops()
        if persist:
            self._persist_form("compact")

    def _leave_compact(self, persist: bool = True) -> None:
        """Put the full form back exactly as the compact one found it."""
        if self._form != "compact":
            return

        self._clear_own_focus()

        self.services_panel.setParent(None)
        self.process_panel.setParent(None)
        # Same order as at construction: services above processes.
        self.tables_splitter.addWidget(self.services_panel)
        self.tables_splitter.addWidget(self.process_panel)

        self.services_panel.set_compact(False)
        self.process_panel.set_compact(False)

        self.mode_stack.setCurrentIndex(0)
        self._form = "full"
        # Lift the compact size off before touching the geometry again.
        self.setMinimumSize(0, 0)
        self.setMaximumSize(_MAX_WIDGET_DIMENSION, _MAX_WIDGET_DIMENSION)
        # The tables were pinned to their compact content; let them take
        # whatever the splitters hand them again.
        for panel in (self.services_panel, self.process_panel):
            panel.table.setMinimumHeight(0)
            panel.table.setMaximumHeight(_MAX_WIDGET_DIMENSION)
        if self._full_maximized:
            self.setWindowState(self.windowState() | Qt.WindowState.WindowMaximized)
        else:
            self.setWindowState(
                self.windowState()
                & ~Qt.WindowState.WindowMaximized
                & ~Qt.WindowState.WindowFullScreen
            )
            self.resize(self._full_size)
        # The splitters were emptied on the way down, so their proportions come
        # back from what was captured -- falling back to the defaults when
        # nothing valid was.
        self._restore_splitter_sizes(self._full_splitter_sizes)
        self._restore_tables_splitter_sizes(self._full_tables_splitter_sizes)
        self._sync_bulk_mirrors()
        self._refresh_tab_stops()
        if persist:
            self._persist_form("full")

    def _persist_form(self, form: str) -> None:
        """Write the form choice through now, not on close.

        Switching form is a deliberate act and the config rewrite is tiny;
        waiting for closeEvent would lose the choice to a crash."""
        self._app_config.main_window.form = form
        try:
            update_config_section(self._config_path, "main_window", {"form": form})
        except Exception as exc:
            # As with the close-time layout write: the switch has already taken
            # effect for this session, so say so and move on rather than
            # blocking the switch on persistence.
            _logger.warning("Could not save the window form: %s", exc)

    # -- compact sizing --

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # The height taken at a startup entry into the compact form was an
        # estimate: row heights only answer truthfully once the window exists
        # on screen. Now they do.
        if self._form == "compact":
            self._request_compact_refit()

    def _request_compact_refit(self) -> None:
        """Re-fit the compact height on the next pass of the event loop.

        Never adjust synchronously: called from inside a render or a toggle,
        the tables' pins are fresh but the layouts they sit in still report
        their cached minimum -- and the fit lands on stale numbers. One loop
        pass later, everything is flushed."""
        QTimer.singleShot(0, self._adjust_compact_height)

    def _adjust_compact_height(self) -> None:
        """Fit the compact window's height to its two lists.

        Collapsed content is what fits: one row per service, one per source,
        plus the bulk row -- not a constant with room to spare under short
        lists. Each table is pinned to exactly its rows' height first, so the
        page's own minimum -- margins, spacings and all, resolved by Qt itself
        rather than re-guessed here -- IS the window's ideal height. Guessing
        the arithmetic by hand was tried and drifted: style-dependent spacing
        does not show up in hints, and white space collected under the process
        list.

        Unfolding a group re-fits and grows -- up to compact_max_services /
        compact_max_processes rows a piece, beyond which that list scrolls --
        and nothing grows past what the working screen allows."""
        if self._form != "compact":
            return

        limits = (
            (self.services_panel, self._app_config.main_window.compact_max_services),
            (self.process_panel, self._app_config.main_window.compact_max_processes),
        )
        for panel, limit in limits:
            table = panel.table
            content = 2 * table.frameWidth()
            header = table.horizontalHeader()
            if not header.isHidden():
                content += header.height()
            visible_rows = min(table.rowCount(), limit)
            if table.rowCount():
                content += visible_rows * table.rowHeight(0)
            else:
                content += visible_rows * table.verticalHeader().defaultSectionSize()
            # Pinned so the page's minimum cannot be talked smaller, and so no
            # layout stretch can hand the tables a pixel more than their rows
            # need -- that surplus was the white space under the last rows.
            table.setMinimumHeight(content)
            table.setMaximumHeight(content)

        # Fresh pins make every cached layout total above them stale; asked
        # without this flush, the page still reports its previous minimum and
        # the fit lands one step in the past.
        for panel, _ in limits:
            panel.layout().invalidate()
        page_layout = self.compact_page.layout()
        page_layout.invalidate()
        # The central widget's own margins are part of what the height must
        # cover -- ignoring them squeezed the bulk row into the bottom edge.
        central_margins = self.centralWidget().layout().contentsMargins()
        content = (
            page_layout.totalMinimumSize().height()
            + central_margins.top()
            + central_margins.bottom()
        )

        # This window's screen, not the primary one: a compact window dragged
        # to a shorter second monitor has to fit that monitor.
        screen = self.screen() or QApplication.primaryScreen()
        ceiling = (
            screen.availableGeometry().height() - _COMPACT_SCREEN_SLACK
            if screen is not None
            else _COMPACT_MIN_HEIGHT
        )
        self.setFixedHeight(max(_COMPACT_MIN_HEIGHT, min(content, ceiling)))

    def _restore_splitter_sizes(self, sizes: list[int] | None) -> None:
        if sizes is not None:
            self.splitter.setSizes(sizes)
            return
        total = max(self.height(), sum(_DEFAULT_SPLIT_RATIO))
        top = total * _DEFAULT_SPLIT_RATIO[0] // sum(_DEFAULT_SPLIT_RATIO)
        self.splitter.setSizes([top, total - top])

    def _restore_tables_splitter_sizes(self, sizes: list[int] | None) -> None:
        if sizes is not None:
            self.tables_splitter.setSizes(sizes)
            return
        total = max(self.height(), sum(_DEFAULT_TABLES_SPLIT_RATIO))
        top = total * _DEFAULT_TABLES_SPLIT_RATIO[0] // sum(_DEFAULT_TABLES_SPLIT_RATIO)
        self.tables_splitter.setSizes([top, total - top])

    # -- polling --

    def _append_log(self, line: str) -> None:
        self.log_view.appendPlainText(line)

    def _bump_epoch(self) -> None:
        # Any poll still in flight read the machine before this change landed.
        self._action_epoch += 1

    def _on_services_changed(self) -> None:
        self._bump_epoch()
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
            self.services_panel.services,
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

        self.services_panel.mark_refreshed()

        if result.processes is not None:
            # None means the scan failed; the table keeps what it had rather than
            # reporting every source as gone.
            self.process_panel.apply_poll(result.processes)

        self.services_panel.apply_poll(result.services)

        # Rows appeared, grew or shrank with the readings -- the walk through
        # their buttons follows.
        self._refresh_tab_stops()
        # A fresh reading may have crossed the line a bulk direction waits for.
        self._sync_bulk_mirrors()
        # ...or changed how many rows the compact window hugs.
        self._request_compact_refit()

    # -- closing --

    def _changed_layout_fields(self) -> dict[str, dict]:
        """The window, pane and column sizes worth writing back, grouped by the
        config section each lives in -- skipping any that would make the config
        unloadable or that the user never changed.

        The tables' widths live in sections of their own (services_table,
        processes_table); everything here otherwise belongs to main_window."""
        if self._form == "compact":
            # Nothing measured now describes the full form: the compact window
            # is a fixed size, and its squeezed columns' widths would overwrite
            # exactly the geometry this exists to preserve. The form choice
            # itself is written the moment it switches, so there is nothing of
            # its own to save here either.
            return {}

        saved = self._app_config.main_window
        main_window = {}
        sections = {}

        sizes = list(self.splitter.sizes())
        # A window closed before it was ever laid out reports zero-height panes.
        # Persisting that would write a config the app then refuses to load.
        if len(sizes) == 2 and all(size > 0 for size in sizes):
            if sizes != saved.splitter_sizes:
                main_window["splitter_sizes"] = sizes

        tables_sizes = list(self.tables_splitter.sizes())
        # A window closed before it was ever laid out reports zero-height panes;
        # persisting that would write a config the app then refuses to load.
        if len(tables_sizes) == 2 and all(size > 0 for size in tables_sizes):
            if tables_sizes != saved.tables_splitter_sizes:
                main_window["tables_splitter_sizes"] = tables_sizes

        for panel, table_config, section in (
            (self.services_panel, self._app_config.services_table, "services_table"),
            (self.process_panel, self._app_config.processes_table, "processes_table"),
        ):
            widths = panel.saved_column_widths()
            if widths != table_config.column_widths:
                sections[section] = {"column_widths": widths}

        # A maximized window would otherwise save the size of the screen, and
        # reopen filling it without being maximized.
        size = self.normalGeometry().size() if self.isMaximized() or self.isFullScreen() else self.size()
        if size.width() >= MIN_WINDOW_DIMENSION and size.height() >= MIN_WINDOW_DIMENSION:
            if size.width() != saved.width:
                main_window["width"] = size.width()
            if size.height() != saved.height:
                main_window["height"] = size.height()

        # Maximized is saved alongside the size to restore to: without it the
        # window would reopen merely large, at a size nothing chose.
        maximized = self.isMaximized()
        if maximized != saved.maximized:
            main_window["maximized"] = maximized

        if main_window:
            sections["main_window"] = main_window
        return sections

    def _save_window_layout(self) -> None:
        # Rewriting the config reformats it, so don't touch the file at all when
        # nothing moved, and write every section that moved in one go.
        sections = self._changed_layout_fields()
        if not sections:
            return
        try:
            update_config_sections(self._config_path, sections)
        except Exception as exc:
            # The user is on their way out; a dialog here would be in the way, and
            # losing a pane position is not worth blocking the close for -- nor is
            # it worth an exception escaping closeEvent, so this catches broadly.
            import logging

            logging.getLogger("service_control").warning(
                "Could not save the window layout: %s", exc
            )

    def closeEvent(self, event) -> None:
        """Give in-flight worker threads a chance to finish before the window (and
        its references to them) go away — otherwise Qt aborts with
        'QThread: Destroyed while thread is still running'."""
        # The Tab reroute filter is app-scoped and points back here; leaving it
        # registered would have Qt delivering events into a dying window.
        QApplication.instance().removeEventFilter(self)
        self._poll_timer.stop()
        self._tick_timer.stop()
        if self._poll_worker is not None and self._poll_worker.isRunning():
            self._poll_worker.wait(_WORKER_SHUTDOWN_WAIT_MS)
        for worker in list(self._workers):
            if worker.isRunning():
                worker.wait(_WORKER_SHUTDOWN_WAIT_MS)
        # Both panels keep workers of their own, and being child widgets they
        # never receive a close event of their own to drain them on.
        self.services_panel.wait_for_workers(_WORKER_SHUTDOWN_WAIT_MS)
        self.process_panel.wait_for_workers(_WORKER_SHUTDOWN_WAIT_MS)
        self._save_window_layout()
        event.accept()
