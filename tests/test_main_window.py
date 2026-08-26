import re
import threading
import time

import pytest

QT_AVAILABLE = True
try:
    from PySide6.QtWidgets import QApplication, QHeaderView, QMessageBox
except Exception:
    QT_AVAILABLE = False

from config import AppConfig, ProcessConfig, ServiceConfig
from service_manager import ServiceInfo, ServiceStatus
from controller import ActionResult
from logger import QtLogEmitter
from process_manager import ProcessInfo, normalized_path
from ui.process_panel import _STATUS_COL as _PROCESS_STATUS_COL
from ui.services_panel import _ACTIONS_COL, _STATUS_COL as _SERVICE_STATUS_COL
from worker import PollResult


@pytest.fixture(autouse=True)
def _qapp():
    if not QT_AVAILABLE:
        pytest.skip("PySide6 not importable in this environment")
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(autouse=True)
def _isolate_cwd(tmp_path, monkeypatch):
    """Run every test from a scratch directory.

    MainWindow defaults to the relative path "config.json", and closing a window
    writes the splitter position back to it — from the repo root that would mean
    the test suite rewriting the project's own config file."""
    monkeypatch.chdir(tmp_path)


class StubController:
    def __init__(self):
        self.poll_result = {}
        self.stop_calls = []
        self.stop_all_calls = []
        self.start_all_calls = []
        self.kill_calls = []
        self.polled_names = []

    def poll_all(self, services):
        self.polled_names = [svc.name for svc in services]
        return dict(self.poll_result)

    def stop_service(self, svc, wait=None):
        self.stop_calls.append(svc.name)
        return ActionResult(svc.name, "stop", True, "stopped")

    def kill_service_process(self, svc, pid):
        self.kill_calls.append((svc.name, pid))
        return ActionResult(svc.name, "kill", True, f"killed PID {pid}")

    def start_service(self, svc, wait=None):
        return ActionResult(svc.name, "start", True, "started")

    def restart_service(self, svc, wait=None):
        return ActionResult(svc.name, "restart", True, "started")

    def stop_all(self, services, wait=None):
        self.stop_all_calls.append([s.name for s in services])
        return [ActionResult(s.name, "stop", True, "stopped") for s in services]

    def start_all(self, services, wait=None):
        self.start_all_calls.append([s.name for s in services])
        return [ActionResult(s.name, "start", True, "started") for s in services]

    def restart_all(self, services, wait=None):
        return [ActionResult(s.name, "restart", True, "started") for s in services]


_DEFAULT_SERVICES = (("Spooler", "Print Spooler"), ("MyCustomSvc", "My Custom Service"))


def make_app_config(services=_DEFAULT_SERVICES):
    return AppConfig(
        kill_timeout_seconds=30,
        log_file="unused.log",
        services=[ServiceConfig(name=name, display_name=display) for name, display in services],
    )


def poll_statuses(services_panel, statuses):
    """Land one poll's readings straight onto the panel, skipping the worker.

    The bulk-button rules below care about the state machine between polls, not
    about threads, so the tests feed apply_poll the way the window would."""
    services_panel.apply_poll({
        name: ServiceInfo(name, status, 1 if status is ServiceStatus.RUNNING else None)
        for name, status in statuses.items()
    })


def test_table_populated_from_config(qtbot):
    from ui.main_window import MainWindow

    app_config = make_app_config()
    window = MainWindow(app_config, StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    assert window.services_panel.table.rowCount() == 2
    assert window.services_panel.table.item(0, 0).text() == "Print Spooler"
    assert window.services_panel.table.item(1, 0).text() == "My Custom Service"


def test_window_starts_at_configured_size(qtbot):
    from ui.main_window import MainWindow

    app_config = make_app_config()
    app_config.main_window.width = 1234
    app_config.main_window.height = 876
    window = MainWindow(app_config, StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    assert (window.width(), window.height()) == (1234, 876)


def test_poll_result_updates_pid_and_status_columns(qtbot):
    from ui.main_window import MainWindow

    app_config = make_app_config()
    controller = StubController()
    controller.poll_result = {
        "Spooler": ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210),
        "MyCustomSvc": ServiceInfo("MyCustomSvc", ServiceStatus.STOPPED, None),
    }
    window = MainWindow(app_config, controller, QtLogEmitter())
    qtbot.addWidget(window)

    window.services_panel.refresh_button.click()
    qtbot.waitUntil(lambda: pid_text(window, 0) == "4210", timeout=2000)

    assert window.services_panel.table.item(0, 2).text() == "Running"
    assert pid_text(window, 1) == "—"
    assert window.services_panel.table.item(1, 2).text() == "Stopped"


def test_poll_result_shows_the_start_type(qtbot):
    """A disabled service's "why won't it start" answers itself on the row."""
    from service_manager import ServiceStartType
    from ui.main_window import MainWindow
    from ui.services_panel import _STARTUP_COL

    app_config = make_app_config()
    controller = StubController()
    controller.poll_result = {
        "Spooler": ServiceInfo(
            "Spooler", ServiceStatus.RUNNING, 4210, start_type=ServiceStartType.AUTOMATIC
        ),
        "MyCustomSvc": ServiceInfo("MyCustomSvc", ServiceStatus.STOPPED, None, start_type=None),
    }
    window = MainWindow(app_config, controller, QtLogEmitter())
    qtbot.addWidget(window)

    window.services_panel.refresh_button.click()
    qtbot.waitUntil(lambda: pid_text(window, 0) == "4210", timeout=2000)

    assert window.services_panel.table.item(0, _STARTUP_COL).text() == "Automatic"
    assert window.services_panel.table.item(1, _STARTUP_COL).text() == "—"


def test_log_emitter_appends_to_log_view(qtbot):
    from ui.main_window import MainWindow

    app_config = make_app_config()
    emitter = QtLogEmitter()
    window = MainWindow(app_config, StubController(), emitter)
    qtbot.addWidget(window)

    emitter.log_emitted.emit("12:00:00  Spooler: stop requested")

    assert "Spooler: stop requested" in window.log_view.toPlainText()


def test_clear_button_empties_the_log_view(qtbot):
    from ui.main_window import MainWindow

    emitter = QtLogEmitter()
    window = MainWindow(make_app_config(), StubController(), emitter)
    qtbot.addWidget(window)
    emitter.log_emitted.emit("12:00:00  Spooler: stop requested")

    window.clear_log_button.click()

    assert window.log_view.toPlainText() == ""


def test_log_view_keeps_only_the_most_recent_lines(qtbot):
    """A session can run for days; the view holds a bounded number of lines and
    drops the oldest as new ones land. The log file is the complete record."""
    from ui import main_window as main_window_module
    from ui.main_window import MainWindow

    emitter = QtLogEmitter()
    window = MainWindow(make_app_config(), StubController(), emitter)
    qtbot.addWidget(window)

    total = main_window_module._LOG_VIEW_MAX_LINES + 100
    for i in range(total):
        window._append_log(f"line {i}")

    assert window.log_view.maximumBlockCount() == main_window_module._LOG_VIEW_MAX_LINES
    assert f"line {total - 1}" in window.log_view.toPlainText()
    assert "line 0" not in window.log_view.toPlainText()


def test_row_stop_button_calls_controller_and_refreshes(qtbot):
    from ui.main_window import MainWindow

    app_config = make_app_config()
    controller = StubController()
    window = MainWindow(app_config, controller, QtLogEmitter())
    qtbot.addWidget(window)

    stop_button = window.services_panel.table.cellWidget(0, _ACTIONS_COL).findChild(object, "stop_button")
    stop_button.click()

    qtbot.waitUntil(lambda: controller.stop_calls == ["Spooler"], timeout=2000)

def test_stop_all_button_shows_confirmation_and_calls_controller(qtbot, monkeypatch):
    from ui.main_window import MainWindow

    app_config = make_app_config()
    controller = StubController()
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    window = MainWindow(app_config, controller, QtLogEmitter())
    qtbot.addWidget(window)

    window.services_panel.stop_all_button.click()

    qtbot.waitUntil(lambda: controller.stop_all_calls == [["Spooler", "MyCustomSvc"]], timeout=2000)


def test_stop_all_button_cancelled_does_not_call_controller(qtbot, monkeypatch):
    from ui.main_window import MainWindow

    app_config = make_app_config()
    controller = StubController()
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.No))
    window = MainWindow(app_config, controller, QtLogEmitter())
    qtbot.addWidget(window)

    window.services_panel.stop_all_button.click()

    assert controller.stop_all_calls == []


def test_not_installed_service_disables_row_buttons(qtbot):
    from ui.main_window import MainWindow

    app_config = make_app_config()
    controller = StubController()
    controller.poll_result = {
        "Spooler": ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210),
        "MyCustomSvc": ServiceInfo("MyCustomSvc", ServiceStatus.NOT_INSTALLED, None),
    }
    window = MainWindow(app_config, controller, QtLogEmitter())
    qtbot.addWidget(window)

    window.services_panel.refresh_button.click()
    qtbot.waitUntil(lambda: window.services_panel.table.item(1, 2).text() == "Not Installed", timeout=2000)

    actions_widget = window.services_panel.table.cellWidget(1, _ACTIONS_COL)
    for object_name in ("stop_button", "start_button", "restart_button"):
        button = actions_widget.findChild(object, object_name)
        assert button.isEnabled() is False


def test_row_action_disables_bulk_buttons_until_it_finishes(qtbot):
    """Row actions and bulk actions must be mutually exclusive in both directions,
    otherwise two workers can drive the same service concurrently."""
    from ui.main_window import MainWindow

    release = threading.Event()

    class BlockingController(StubController):
        def stop_service(self, svc, wait=None):
            release.wait(5)
            return super().stop_service(svc)

    controller = BlockingController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    stop_button = window.services_panel.table.cellWidget(0, _ACTIONS_COL).findChild(object, "stop_button")
    stop_button.click()

    assert window.services_panel.stop_all_button.isEnabled() is False
    assert window.services_panel.start_all_button.isEnabled() is False
    assert window.services_panel.restart_all_button.isEnabled() is False

    release.set()

    qtbot.waitUntil(lambda: window.services_panel.stop_all_button.isEnabled(), timeout=5000)
    assert window.services_panel.start_all_button.isEnabled() is True
    assert window.services_panel.restart_all_button.isEnabled() is True


def test_bulk_buttons_stay_disabled_while_another_row_action_is_in_flight(qtbot):
    from ui.main_window import MainWindow

    release = threading.Event()

    class BlockingController(StubController):
        def stop_service(self, svc, wait=None):
            if svc.name == "MyCustomSvc":
                release.wait(5)
            return super().stop_service(svc)

    controller = BlockingController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    window.services_panel.table.cellWidget(1, _ACTIONS_COL).findChild(object, "stop_button").click()
    window.services_panel.table.cellWidget(0, _ACTIONS_COL).findChild(object, "stop_button").click()

    # Row 0 finishes immediately, but row 1 is still running: bulk stays disabled.
    qtbot.waitUntil(lambda: "Spooler" not in window.services_panel._busy_services, timeout=5000)
    assert window.services_panel.stop_all_button.isEnabled() is False

    release.set()
    # Both rows were driven to Stopped, so Stop All now rightly stays dark --
    # its mirror is what comes back once the last row action lands.
    qtbot.waitUntil(lambda: window.services_panel.start_all_button.isEnabled(), timeout=5000)


def test_start_all_greys_out_when_every_service_is_running(qtbot):
    """A Start All over services that already all run has nothing to do; the
    button says so instead of promising an action that can only fail."""
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    poll_statuses(window.services_panel, {
        "Spooler": ServiceStatus.RUNNING,
        "MyCustomSvc": ServiceStatus.RUNNING,
    })

    assert window.services_panel.start_all_button.isEnabled() is False
    assert window.services_panel.stop_all_button.isEnabled() is True
    assert window.services_panel.restart_all_button.isEnabled() is True


def test_stop_all_greys_out_when_every_service_is_stopped(qtbot):
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    poll_statuses(window.services_panel, {
        "Spooler": ServiceStatus.STOPPED,
        "MyCustomSvc": ServiceStatus.STOPPED,
    })

    assert window.services_panel.stop_all_button.isEnabled() is False
    assert window.services_panel.start_all_button.isEnabled() is True
    assert window.services_panel.restart_all_button.isEnabled() is True


def test_mixed_statuses_keep_both_bulk_directions_available(qtbot):
    """All-running and all-stopped are the only states with nothing to do; any
    mix means at least one service could move in either direction."""
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    poll_statuses(window.services_panel, {
        "Spooler": ServiceStatus.RUNNING,
        "MyCustomSvc": ServiceStatus.STOPPED,
    })

    assert window.services_panel.start_all_button.isEnabled() is True
    assert window.services_panel.stop_all_button.isEnabled() is True


def test_before_any_poll_neither_direction_is_assumed(qtbot):
    """Unknown states disable nothing: greying Start All before the first poll
    would claim knowledge the app does not have yet."""
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    assert window.services_panel.start_all_button.isEnabled() is True
    assert window.services_panel.stop_all_button.isEnabled() is True


def test_the_bulk_directions_flip_as_the_statuses_flip_between_polls(qtbot):
    """Polls alone drive the rule -- no action has to run for a direction to
    become useful or useless."""
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    panel = window.services_panel

    poll_statuses(panel, {"Spooler": ServiceStatus.STOPPED, "MyCustomSvc": ServiceStatus.STOPPED})
    assert panel.stop_all_button.isEnabled() is False
    assert panel.start_all_button.isEnabled() is True

    poll_statuses(panel, {"Spooler": ServiceStatus.RUNNING, "MyCustomSvc": ServiceStatus.RUNNING})
    assert panel.stop_all_button.isEnabled() is True
    assert panel.start_all_button.isEnabled() is False


def test_stopping_the_last_running_service_from_its_row_greys_stop_all(qtbot):
    """The optimistic outcome path counts too: a row action's result lands in
    the same status store the polls use, so Stop All follows immediately
    instead of waiting for the next tick to discover everyone stopped."""
    from ui.main_window import MainWindow

    window = MainWindow(
        make_app_config(services=(("Solo", "Solo Service"),)), StubController(), QtLogEmitter()
    )
    qtbot.addWidget(window)
    panel = window.services_panel

    poll_statuses(panel, {"Solo": ServiceStatus.RUNNING})
    assert panel.stop_all_button.isEnabled() is True

    panel.table.cellWidget(0, _ACTIONS_COL).findChild(object, "stop_button").click()
    qtbot.waitUntil(lambda: not panel._busy_services, timeout=5000)

    assert panel.stop_all_button.isEnabled() is False
    assert panel.start_all_button.isEnabled() is True


def test_close_event_does_not_crash_with_workers_running(qtbot):
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    window.show()

    window.services_panel.table.cellWidget(0, _ACTIONS_COL).findChild(object, "stop_button").click()
    window.close()

    assert window.isVisible() is False


def test_actions_column_resizes_to_contents(qtbot):
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    header = window.services_panel.table.horizontalHeader()
    assert header.sectionResizeMode(_ACTIONS_COL) == QHeaderView.ResizeMode.ResizeToContents


def test_the_table_elides_rather_than_wrapping(qtbot):
    """A long service name would otherwise wrap and show only its first word."""
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    assert window.services_panel.table.wordWrap() is False


def test_the_text_columns_are_draggable(qtbot):
    """PID and Status used to be Fixed and ResizeToContents, neither of which has
    a drag handle -- so the only way to give the service name more room was to
    widen the window."""
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    header = window.services_panel.table.horizontalHeader()

    assert header.sectionResizeMode(_PID_COL) == QHeaderView.ResizeMode.Interactive
    assert header.sectionResizeMode(_STATUS_COL) == QHeaderView.ResizeMode.Interactive
    assert header.sectionResizeMode(_NAME_COL) == QHeaderView.ResizeMode.Stretch


# --- keyboard traversal -------------------------------------------------------


def tab_walk(window):
    """Walk Tab the way a keyboard delivers it: every press goes to whatever
    holds focus, and the walk stops when focus revisits a widget (the ring
    closed). Returns the stops in order plus the widget the ring landed on."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    visited, seen = [], set()
    while True:
        focused = QApplication.focusWidget()
        if focused is None or id(focused) in seen:
            return visited, focused
        seen.add(id(focused))
        visited.append(focused)
        QTest.keyClick(focused, Qt.Key_Tab)


def test_tab_walks_every_control_in_screen_order_and_wraps(qtbot):
    """Tab used to follow creation order -- the log pane is built between the
    tables' widgets, so it landed mid-walk -- and died outright once inside the
    tables: Qt will not traverse into or between an item view's cell widgets
    from the focused widget's side. The window now reroutes Tab through its own
    traversal over an explicit screen-order chain: down each service row, Add
    Service, Stop All / Start All / Restart All / Refresh, then Add Process,
    Clear, and back to the first service row."""
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    window.show()
    # Traversal needs a realized window: keys pressed before the first expose
    # have nothing to move focus through.
    qtbot.waitExposed(window)

    services = window.services_panel
    expected = [
        *services.row_action_buttons(),
        services.add_service_button,
        services.stop_all_button,
        services.start_all_button,
        services.restart_all_button,
        services.refresh_button,
        window.process_panel.add_process_button,
        window.clear_log_button,
        window.compact_button,
        window.close_button,
    ]
    # The kill buttons sit first in each row but stay disabled until their poll
    # reports a PID; traversal skips disabled widgets, so the reachable walk is
    # the expected list minus them.
    reachable = [w for w in expected if w.isEnabled()]
    reachable[0].setFocus()
    QApplication.processEvents()

    visited, landed = tab_walk(window)

    assert visited == reachable
    # The step that revisited the start is what closed the ring on it.
    assert landed is reachable[0]

    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    # Backtab out of the first stop lands on the last one: the ring runs both
    # ways.
    QTest.keyClick(reachable[0], Qt.Key_Backtab)
    assert QApplication.focusWidget() is reachable[-1]


def test_process_rows_walk_between_add_service_and_add_process(qtbot, tmp_path):
    """With a tracked source present, its row buttons take their place in the
    same screen order -- after Add Service and the bulk buttons, before Add
    Process and Clear -- rather than wherever creation order left them."""
    window, _, _ = make_window_with_process(qtbot, tmp_path, [_worker_instance(4812)])
    qtbot.waitUntil(
        lambda: window.process_panel.table.item(0, _PROCESS_STATUS_COL).text() == "Running",
        timeout=2000,
    )
    window.show()
    # Same realized-window requirement as the walk spec above.
    qtbot.waitExposed(window)

    process = window.process_panel
    expected = [
        *window.services_panel.row_action_buttons(),
        window.services_panel.add_service_button,
        window.services_panel.stop_all_button,
        window.services_panel.start_all_button,
        window.services_panel.restart_all_button,
        window.services_panel.refresh_button,
        *process.row_action_buttons(),
        process.add_process_button,
        window.clear_log_button,
        window.compact_button,
        window.close_button,
    ]
    expected = [w for w in expected if w.isEnabled()]
    expected[0].setFocus()
    QApplication.processEvents()

    visited, _ = tab_walk(window)

    assert visited == expected


def test_the_read_only_log_hands_tab_on_instead_of_eating_it(qtbot):
    """The log is deliberately not a stop of the walk -- a read-only document
    takes focus but shows no clear selection, which reads as landing nowhere.
    Clicked into anyway, it must still hand Tab onward rather than swallow it
    as an edit keystroke no read-only document can spend."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)
    # Sync the focus before pressing keys: a key aimed at a widget whose focus
    # event has not been delivered yet goes nowhere useful.
    window.log_view.setFocus()
    QApplication.processEvents()

    QTest.keyClick(window.log_view, Qt.Key_Tab)
    landed = QApplication.focusWidget()
    assert landed is not None and landed is not window.log_view

    # The explicit order runs on both sides of the skipped viewer: backwards
    # out of Clear is Add Process, and out of Add Process the last useful
    # button under the services table.
    window.clear_log_button.setFocus()
    QApplication.processEvents()
    QTest.keyClick(QApplication.focusWidget(), Qt.Key_Backtab)
    assert QApplication.focusWidget() is window.process_panel.add_process_button

    window.process_panel.add_process_button.setFocus()
    QApplication.processEvents()
    QTest.keyClick(QApplication.focusWidget(), Qt.Key_Backtab)
    assert QApplication.focusWidget() is window.services_panel.refresh_button


def test_esc_drops_the_selection_until_the_next_tab(qtbot):
    """Esc steps out of keyboard navigation altogether: nothing stays selected,
    and the next Tab starts the walk from the very first control."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)
    window.services_panel.stop_all_button.setFocus()
    QApplication.processEvents()

    QTest.keyClick(QApplication.focusWidget(), Qt.Key_Escape)
    assert QApplication.focusWidget() is None

    # With nothing focused, the key falls to the window itself -- and the walk
    # starts from the top.
    QTest.keyClick(window, Qt.Key_Tab)
    first = [
        w for w in (
            *window.services_panel.row_action_buttons(),
            window.services_panel.add_service_button,
        )
        if w.isEnabled()
    ][0]
    assert QApplication.focusWidget() is first


def test_the_walk_skips_controls_that_died_since_the_snapshot(qtbot):
    """A poll can leave the snapshot holding wrappers whose C++ side is already
    gone; touching one raises inside the event filter, and Qt swallows
    exceptions from filters -- which would eat every later Tab. Dead entries
    are pruned on the way through instead."""
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QPushButton

    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)

    # Slip a control into the snapshot and kill its C++ side behind the
    # window's back, the way a row rebuilt between snapshots leaves things.
    victim = QPushButton()
    after_stop_all = window._tab_stops.index(window.services_panel.stop_all_button) + 1
    window._tab_stops.insert(after_stop_all, victim)
    victim.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    window.services_panel.stop_all_button.setFocus()
    QApplication.processEvents()
    QTest.keyClick(QApplication.focusWidget(), Qt.Key_Tab)

    assert QApplication.focusWidget() is window.services_panel.start_all_button
    assert victim not in window._tab_stops


def test_every_walk_stop_paints_a_visible_focus_state(qtbot):
    """Windows hides the focus rectangle on a button the mouse focused, and the
    row buttons are deliberately frameless -- so a walk that worked would still
    be invisible, reading as "Tab does nothing". Every control the walk stops
    on carries its own :focus rule instead."""
    from ui.icons import ICON_BUTTON_STYLE
    from ui.main_window import MainWindow
    from ui.tables import CONTROL_BUTTON_STYLE

    # Row buttons tint on focus like they do on hover; the standard controls
    # draw a neutral ring.
    assert ":focus" in ICON_BUTTON_STYLE
    assert ":focus" in CONTROL_BUTTON_STYLE
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    for name in ("stop_all_button", "start_all_button", "restart_all_button",
                 "refresh_button", "add_service_button"):
        assert ":focus" in getattr(window.services_panel, name).styleSheet()
    assert ":focus" in window.clear_log_button.styleSheet()
    assert ":focus" in window.process_panel.add_process_button.styleSheet()
    assert ":focus" in window.log_view.styleSheet()
    # The form switches are standard controls; the compact bulk icons are
    # frameless row buttons, so they tint on focus like their row cousins do.
    assert ":focus" in window.compact_button.styleSheet()
    assert ":focus" in window.full_view_button.styleSheet()
    for name in ("stop_all_mirror_button", "start_all_mirror_button",
                 "restart_all_mirror_button"):
        assert getattr(window, name).styleSheet() == ICON_BUTTON_STYLE


def test_the_close_button_sits_in_the_bottom_right_and_closes(qtbot):
    """The far end of the last row is where a window's exit conventionally
    lives, and clicking it is a real close -- the same path as the title bar's
    X -- not a hide. The Compact button sits just inside it."""
    from PySide6.QtCore import QPoint

    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)

    clear = window.clear_log_button
    close = window.close_button
    compact = window.compact_button
    assert close.isVisible()
    # Same row as Clear, strictly to its right: the bottom right corner.
    assert close.mapTo(window, QPoint(0, 0)).y() == clear.mapTo(window, QPoint(0, 0)).y()
    assert close.mapTo(window, QPoint(0, 0)).x() > clear.mapTo(window, QPoint(0, 0)).x()
    # Close keeps the corner; Compact is the next button in.
    assert compact.mapTo(window, QPoint(0, 0)).y() == close.mapTo(window, QPoint(0, 0)).y()
    assert compact.mapTo(window, QPoint(0, 0)).x() < close.mapTo(window, QPoint(0, 0)).x()

    window.close_button.click()
    assert not window.isVisible()
    assert window._tab_stops[-1] is close
    assert window._tab_stops[-2] is compact


def test_esc_still_cancels_an_open_rename_editor(qtbot):
    """The Esc handler drops selection, but inside a line edit Esc means
    "cancel this edit" and must keep doing exactly that."""
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QAbstractItemView, QApplication, QLineEdit

    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)
    panel = window.services_panel
    item = panel.table.item(0, 0)
    panel.table.editItem(item)
    QApplication.processEvents()
    editor = panel.table.findChild(QLineEdit)
    assert editor is not None

    # Esc aimed at the open editor must reach it untouched -- the navigation
    # handler only steps aside, and the delegate cancels the edit.
    QTest.keyClick(editor, Qt.Key_Escape)
    QApplication.processEvents()
    # Closed editors die via deleteLater; reap them before looking.
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    assert panel.table.findChild(QLineEdit) is None
    assert panel.table.state() != QAbstractItemView.State.EditingState


def test_status_column_color_matches_status(qtbot):
    from ui.main_window import MainWindow
    from ui.services_panel import _STATUS_COLORS

    app_config = make_app_config()
    controller = StubController()
    controller.poll_result = {
        "Spooler": ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210),
        "MyCustomSvc": ServiceInfo("MyCustomSvc", ServiceStatus.STOPPED, None),
    }
    window = MainWindow(app_config, controller, QtLogEmitter())
    qtbot.addWidget(window)

    window.services_panel.refresh_button.click()
    qtbot.waitUntil(lambda: window.services_panel.table.item(0, 2).text() == "Running", timeout=2000)

    running_color = window.services_panel.table.item(0, 2).foreground().color()
    stopped_color = window.services_panel.table.item(1, 2).foreground().color()

    assert running_color == _STATUS_COLORS[ServiceStatus.RUNNING]
    assert stopped_color == _STATUS_COLORS[ServiceStatus.STOPPED]


def write_config_file(tmp_path, service_names=("Spooler", "MyCustomSvc")):
    import json

    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "kill_timeout_seconds": 30,
        "log_file": "unused.log",
        "services": [{"name": name, "display_name": name} for name in service_names],
    }))
    return str(path)


def stub_dialog(monkeypatch, services_to_add, accepted=True):
    """Replaces the dialog MainWindow opens with a fake that returns a fixed
    outcome. The real dialog has its own tests; this covers the wiring around it."""
    from PySide6.QtWidgets import QDialog

    calls = []

    class FakeDialog:
        def __init__(self, controller, existing_names, refresh_seconds, parent=None):
            calls.append({
                "existing_names": set(existing_names),
                "refresh_seconds": refresh_seconds,
            })
            self.services_to_add = list(services_to_add)

        def exec(self):
            return QDialog.DialogCode.Accepted if accepted else QDialog.DialogCode.Rejected

    monkeypatch.setattr("ui.services_panel.AddServiceDialog", FakeDialog)
    return calls


def test_add_service_button_is_present_and_enabled(qtbot, tmp_path):
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)

    assert window.services_panel.add_service_button.isEnabled() is True


def test_adding_a_service_appends_a_table_row(qtbot, tmp_path, monkeypatch):
    from ui.main_window import MainWindow

    stub_dialog(monkeypatch, [ServiceConfig(name="W32Time", display_name="Windows Time")])
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)

    window.services_panel.add_service_button.click()

    assert window.services_panel.table.rowCount() == 3
    assert window.services_panel.table.item(2, 0).text() == "Windows Time"
    assert window.services_panel.table.item(2, 2).text() == "Unknown"


def test_adding_a_service_writes_it_to_the_config_file(qtbot, tmp_path, monkeypatch):
    import json
    from ui.main_window import MainWindow

    stub_dialog(monkeypatch, [ServiceConfig(name="W32Time", display_name="Windows Time")])
    config_path = write_config_file(tmp_path)
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(window)

    window.services_panel.add_service_button.click()

    raw = json.loads(open(config_path, encoding="utf-8").read())
    assert raw["services"][-1] == {"name": "W32Time", "display_name": "Windows Time"}


def test_added_service_is_included_in_the_next_poll(qtbot, tmp_path, monkeypatch):
    from ui.main_window import MainWindow

    stub_dialog(monkeypatch, [ServiceConfig(name="W32Time", display_name="Windows Time")])
    controller = StubController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)

    window.services_panel.add_service_button.click()

    qtbot.waitUntil(lambda: "W32Time" in controller.polled_names, timeout=2000)


def test_added_service_row_has_working_action_buttons(qtbot, tmp_path, monkeypatch):
    from ui.main_window import MainWindow

    stub_dialog(monkeypatch, [ServiceConfig(name="W32Time", display_name="Windows Time")])
    controller = StubController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)

    window.services_panel.add_service_button.click()
    window.services_panel.table.cellWidget(2, _ACTIONS_COL).findChild(object, "stop_button").click()

    qtbot.waitUntil(lambda: controller.stop_calls == ["W32Time"], timeout=2000)


def test_adding_multiple_services_appends_all_of_them(qtbot, tmp_path, monkeypatch):
    from ui.main_window import MainWindow

    stub_dialog(monkeypatch, [
        ServiceConfig(name="W32Time", display_name="Windows Time"),
        ServiceConfig(name="Dhcp", display_name="DHCP Client"),
    ])
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)

    window.services_panel.add_service_button.click()

    assert window.services_panel.table.rowCount() == 4
    assert window.services_panel.table.item(3, 0).text() == "DHCP Client"


def test_cancelled_dialog_adds_nothing(qtbot, tmp_path, monkeypatch):
    from ui.main_window import MainWindow

    stub_dialog(
        monkeypatch, [ServiceConfig(name="W32Time", display_name="Windows Time")], accepted=False
    )
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)

    window.services_panel.add_service_button.click()

    assert window.services_panel.table.rowCount() == 2


def test_dialog_is_told_which_services_are_already_controlled(qtbot, tmp_path, monkeypatch):
    from ui.main_window import MainWindow

    calls = stub_dialog(monkeypatch, [])
    app_config = make_app_config()
    app_config.add_service_window.refresh_interval_seconds = 7
    window = MainWindow(app_config, StubController(), QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)

    window.services_panel.add_service_button.click()

    assert calls[0]["existing_names"] == {"Spooler", "MyCustomSvc"}
    assert calls[0]["refresh_seconds"] == 7


def test_service_already_controlled_is_not_added_twice(qtbot, tmp_path, monkeypatch):
    from ui.main_window import MainWindow

    stub_dialog(monkeypatch, [ServiceConfig(name="Spooler", display_name="Print Spooler")])
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)

    window.services_panel.add_service_button.click()

    assert window.services_panel.table.rowCount() == 2


def test_config_write_failure_warns_but_keeps_the_service_for_this_session(
    qtbot, tmp_path, monkeypatch
):
    from ui.main_window import MainWindow
    from config import ConfigError

    stub_dialog(monkeypatch, [ServiceConfig(name="W32Time", display_name="Windows Time")])

    def boom(path, services):
        raise ConfigError("config.json is read-only")

    monkeypatch.setattr("ui.services_panel.append_services_to_config", boom)
    warnings = []
    monkeypatch.setattr(
        QMessageBox, "warning", staticmethod(lambda *a, **k: warnings.append(a[2]))
    )

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)

    window.services_panel.add_service_button.click()

    assert window.services_panel.table.rowCount() == 3
    assert "read-only" in warnings[0]


def test_add_service_button_is_disabled_while_a_row_action_runs(qtbot, tmp_path):
    from ui.main_window import MainWindow

    release = threading.Event()

    class BlockingController(StubController):
        def stop_service(self, svc, wait=None):
            release.wait(5)
            return super().stop_service(svc)

    window = MainWindow(
        make_app_config(), BlockingController(), QtLogEmitter(), write_config_file(tmp_path)
    )
    qtbot.addWidget(window)

    window.services_panel.table.cellWidget(0, _ACTIONS_COL).findChild(object, "stop_button").click()

    assert window.services_panel.add_service_button.isEnabled() is False

    release.set()
    qtbot.waitUntil(lambda: window.services_panel.add_service_button.isEnabled(), timeout=5000)


# --- removing a service -----------------------------------------------------

_REMOVE_COL = 5

_THREE_SERVICES = (
    ("Spooler", "Print Spooler"),
    ("MyCustomSvc", "My Custom Service"),
    ("W32Time", "Windows Time"),
)


def remove_button(window, row):
    return window.services_panel.table.cellWidget(row, _REMOVE_COL).findChild(object, "remove_button")


def confirm(monkeypatch, answer=True):
    button = QMessageBox.StandardButton.Yes if answer else QMessageBox.StandardButton.No
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: button))


def test_remove_button_removes_the_row_and_the_service(qtbot, tmp_path, monkeypatch):
    from ui.main_window import MainWindow

    confirm(monkeypatch)
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)

    remove_button(window, 0).click()

    assert window.services_panel.table.rowCount() == 1
    assert window.services_panel.table.item(0, 0).text() == "My Custom Service"
    assert [svc.name for svc in window.services_panel._services] == ["MyCustomSvc"]


def test_remove_button_cancelled_removes_nothing(qtbot, tmp_path, monkeypatch):
    from ui.main_window import MainWindow

    confirm(monkeypatch, answer=False)
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)

    remove_button(window, 0).click()

    assert window.services_panel.table.rowCount() == 2
    assert [svc.name for svc in window.services_panel._services] == ["Spooler", "MyCustomSvc"]


def test_remove_writes_the_config_file(qtbot, tmp_path, monkeypatch):
    import json
    from ui.main_window import MainWindow

    confirm(monkeypatch)
    config_path = write_config_file(tmp_path)
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(window)

    remove_button(window, 0).click()

    raw = json.loads(open(config_path, encoding="utf-8").read())
    assert [e["name"] for e in raw["services"]] == ["MyCustomSvc"]


def test_removing_a_middle_row_keeps_the_other_rows_actions_correct(qtbot, tmp_path, monkeypatch):
    """The row index is no longer what identifies a service: after a removal every
    row below shifts up, and its buttons must follow the service, not the index."""
    from ui.main_window import MainWindow

    confirm(monkeypatch)
    names = [name for name, _ in _THREE_SERVICES]
    controller = StubController()
    window = MainWindow(
        make_app_config(_THREE_SERVICES),
        controller,
        QtLogEmitter(),
        write_config_file(tmp_path, names),
    )
    qtbot.addWidget(window)

    remove_button(window, 1).click()

    assert [window.services_panel.table.item(r, 0).text() for r in range(2)] == ["Print Spooler", "Windows Time"]

    window.services_panel.table.cellWidget(1, _ACTIONS_COL).findChild(object, "stop_button").click()

    qtbot.waitUntil(lambda: controller.stop_calls == ["W32Time"], timeout=2000)


def test_removing_a_row_keeps_the_poll_updating_the_right_rows(qtbot, tmp_path, monkeypatch):
    from ui.main_window import MainWindow

    confirm(monkeypatch)
    names = [name for name, _ in _THREE_SERVICES]
    controller = StubController()
    controller.poll_result = {
        "Spooler": ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210),
        "W32Time": ServiceInfo("W32Time", ServiceStatus.STOPPED, None),
    }
    window = MainWindow(
        make_app_config(_THREE_SERVICES),
        controller,
        QtLogEmitter(),
        write_config_file(tmp_path, names),
    )
    qtbot.addWidget(window)

    remove_button(window, 1).click()
    window.services_panel.refresh_button.click()

    qtbot.waitUntil(lambda: window.services_panel.table.item(1, 2).text() == "Stopped", timeout=2000)
    assert pid_text(window, 0) == "4210"
    assert "MyCustomSvc" not in controller.polled_names


def test_removed_service_is_dropped_from_the_next_poll(qtbot, tmp_path, monkeypatch):
    from ui.main_window import MainWindow

    confirm(monkeypatch)
    controller = StubController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)

    remove_button(window, 0).click()
    window.services_panel.refresh_button.click()

    qtbot.waitUntil(lambda: controller.polled_names == ["MyCustomSvc"], timeout=2000)


def test_remove_button_is_disabled_while_a_row_action_runs(qtbot, tmp_path):
    """Removing a service whose stop is still in flight would leave a worker
    reporting back into a row that no longer exists."""
    from ui.main_window import MainWindow

    release = threading.Event()

    class BlockingController(StubController):
        def stop_service(self, svc, wait=None):
            release.wait(5)
            return super().stop_service(svc)

    window = MainWindow(
        make_app_config(), BlockingController(), QtLogEmitter(), write_config_file(tmp_path)
    )
    qtbot.addWidget(window)

    window.services_panel.table.cellWidget(0, _ACTIONS_COL).findChild(object, "stop_button").click()

    assert remove_button(window, 0).isEnabled() is False
    assert remove_button(window, 1).isEnabled() is False

    release.set()
    qtbot.waitUntil(lambda: remove_button(window, 0).isEnabled(), timeout=5000)


def test_removing_the_last_service_empties_the_table_and_disables_bulk(qtbot, tmp_path, monkeypatch):
    from ui.main_window import MainWindow

    confirm(monkeypatch)
    window = MainWindow(
        make_app_config((("Spooler", "Print Spooler"),)),
        StubController(),
        QtLogEmitter(),
        write_config_file(tmp_path, ["Spooler"]),
    )
    qtbot.addWidget(window)

    remove_button(window, 0).click()

    assert window.services_panel.table.rowCount() == 0
    assert window.services_panel._services == []
    assert window.services_panel.stop_all_button.isEnabled() is False
    assert window.services_panel.start_all_button.isEnabled() is False
    assert window.services_panel.restart_all_button.isEnabled() is False
    # Adding is the only way back out of an empty list, so it stays available.
    assert window.services_panel.add_service_button.isEnabled() is True


def test_adding_a_service_to_an_empty_list_re_enables_bulk(qtbot, tmp_path, monkeypatch):
    from ui.main_window import MainWindow

    confirm(monkeypatch)
    stub_dialog(monkeypatch, [ServiceConfig(name="W32Time", display_name="Windows Time")])
    window = MainWindow(
        make_app_config((("Spooler", "Print Spooler"),)),
        StubController(),
        QtLogEmitter(),
        write_config_file(tmp_path, ["Spooler"]),
    )
    qtbot.addWidget(window)

    remove_button(window, 0).click()
    window.services_panel.add_service_button.click()

    assert window.services_panel.table.rowCount() == 1
    assert window.services_panel.stop_all_button.isEnabled() is True


def test_remove_config_write_failure_warns_but_removes_for_this_session(
    qtbot, tmp_path, monkeypatch
):
    from ui.main_window import MainWindow
    from config import ConfigError

    confirm(monkeypatch)

    def boom(path, name):
        raise ConfigError("config.json is read-only")

    monkeypatch.setattr("ui.services_panel.remove_service_from_config", boom)
    warnings = []
    monkeypatch.setattr(
        QMessageBox, "warning", staticmethod(lambda *a, **k: warnings.append(a[2]))
    )

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)

    remove_button(window, 0).click()

    assert window.services_panel.table.rowCount() == 1
    assert "read-only" in warnings[0]


def test_remove_column_resizes_to_contents(qtbot):
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    assert window.services_panel.table.columnCount() == 6
    assert (
        window.services_panel.table.horizontalHeader().sectionResizeMode(_REMOVE_COL)
        == QHeaderView.ResizeMode.ResizeToContents
    )


def test_not_installed_service_still_allows_removal(qtbot, tmp_path):
    """A service that is not installed is exactly one you would want to remove, so
    the status-driven disabling must not reach the trash button."""
    from ui.main_window import MainWindow

    controller = StubController()
    controller.poll_result = {
        "Spooler": ServiceInfo("Spooler", ServiceStatus.NOT_INSTALLED, None),
        "MyCustomSvc": ServiceInfo("MyCustomSvc", ServiceStatus.RUNNING, 10),
    }
    window = MainWindow(make_app_config(), controller, QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)

    window.services_panel.refresh_button.click()
    qtbot.waitUntil(lambda: window.services_panel.table.item(0, 2).text() == "Not Installed", timeout=2000)

    assert remove_button(window, 0).isEnabled() is True


# --- splitter ---------------------------------------------------------------


def test_table_and_log_live_in_a_splitter(qtbot):
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    assert window.splitter.count() == 2
    assert window.splitter.widget(1).isAncestorOf(window.log_view)
    # The table pane carries the buttons that act on the table, so they travel
    # with it rather than staying pinned above the log.
    assert window.splitter.widget(0).isAncestorOf(window.services_panel.table)
    assert window.splitter.widget(0).isAncestorOf(window.services_panel.add_service_button)
    assert window.splitter.widget(0).isAncestorOf(window.services_panel.stop_all_button)
    # The Clear button acts on the log, so it travels with the log pane.
    assert window.splitter.widget(1).isAncestorOf(window.clear_log_button)


def test_splitter_sizes_restored_from_config(qtbot):
    """QSplitter rescales requested sizes to the height it actually has, so what
    survives a restore is the proportion between the panes, not the pixel counts."""
    from ui.main_window import MainWindow

    app_config = make_app_config()
    app_config.main_window.splitter_sizes = [430, 170]
    window = MainWindow(app_config, StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    top, bottom = window.splitter.sizes()
    assert top / (top + bottom) == pytest.approx(430 / 600, abs=0.01)


def test_splitter_defaults_to_a_taller_table_pane_without_saved_sizes(qtbot):
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    top, bottom = window.splitter.sizes()
    assert top > bottom


def test_splitter_sizes_saved_on_close(qtbot, tmp_path, monkeypatch):
    import json
    from ui.main_window import MainWindow

    config_path = write_config_file(tmp_path)
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(window)
    monkeypatch.setattr(window.splitter, "sizes", lambda: [444, 222])

    window.close()

    saved = json.loads(open(config_path, encoding="utf-8").read())
    assert saved["main_window"]["splitter_sizes"] == [444, 222]


def test_saved_splitter_sizes_can_be_loaded_again(qtbot, tmp_path, monkeypatch):
    from config import load_config
    from ui.main_window import MainWindow

    config_path = write_config_file(tmp_path)
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(window)
    monkeypatch.setattr(window.splitter, "sizes", lambda: [444, 222])

    window.close()

    assert load_config(config_path).main_window.splitter_sizes == [444, 222]


def test_degenerate_splitter_sizes_are_not_saved(qtbot, tmp_path, monkeypatch):
    """A window closed before it was ever laid out reports a zero-height pane.
    Writing that back would produce a config the app refuses to load."""
    import json
    from ui.main_window import MainWindow

    config_path = write_config_file(tmp_path)
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(window)
    monkeypatch.setattr(window.splitter, "sizes", lambda: [0, 0])

    window.close()

    saved = json.loads(open(config_path, encoding="utf-8").read())
    assert "splitter_sizes" not in saved.get("main_window", {})


def test_resized_columns_keep_their_width_across_a_close_and_reopen(qtbot, tmp_path):
    """The column widths are the one part of the table layout nothing else
    remembers: without this, every launch re-decides them from code."""
    import json
    from config import load_config
    from ui.main_window import MainWindow

    config_path = write_config_file(tmp_path)
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(window)
    window.services_panel.table.setColumnWidth(_SERVICE_STATUS_COL, 233)
    window.process_panel.table.setColumnWidth(_PROCESS_STATUS_COL, 171)

    window.close()

    saved = json.loads(open(config_path, encoding="utf-8").read())
    assert saved["services_table"]["column_widths"]["Status"] == 233
    assert saved["processes_table"]["column_widths"]["Status"] == 171

    restored = MainWindow(load_config(config_path), StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(restored)
    assert (
        restored.services_panel.table.horizontalHeader().sectionSize(_SERVICE_STATUS_COL) == 233
    )
    assert (
        restored.process_panel.table.horizontalHeader().sectionSize(_PROCESS_STATUS_COL) == 171
    )


def test_only_draggable_columns_have_their_widths_saved(qtbot, tmp_path):
    """The stretch name column refills with whatever the others leave and the
    button columns size themselves to their contents -- saving either would
    write a number that means nothing to the next session."""
    import json
    from ui.main_window import MainWindow

    config_path = write_config_file(tmp_path)
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(window)

    window.close()

    saved = json.loads(open(config_path, encoding="utf-8").read())
    assert set(saved["services_table"]["column_widths"]) == {"PID", "Status", "Startup"}
    assert set(saved["processes_table"]["column_widths"]) == {"PID", "Status"}


def test_saved_widths_for_unknown_columns_are_ignored(qtbot):
    """Entries naming no living column -- a heading renamed since, a hand edit --
    must not shift the columns this build does have, and a column with no saved
    entry keeps the start width chosen in code."""
    from ui.main_window import MainWindow

    app_config = make_app_config()
    app_config.services_table.column_widths = {"NoSuchColumn": 400}
    app_config.processes_table.column_widths = {"Status": 137}
    window = MainWindow(app_config, StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    # The one entry that names a real column is applied.
    assert (
        window.process_panel.table.horizontalHeader().sectionSize(_PROCESS_STATUS_COL) == 137
    )
    # The services table's Status has no saved entry: the default stands.
    assert window.services_panel.table.horizontalHeader().sectionSize(_SERVICE_STATUS_COL) == 110


def test_process_columns_start_as_wide_as_the_service_ones(qtbot):
    """The two tables sit one above the other; columns that start at different
    widths step sideways past each other and read as misalignment."""
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    services_header = window.services_panel.table.horizontalHeader()
    process_header = window.process_panel.table.horizontalHeader()

    assert process_header.sectionSize(_PROCESS_STATUS_COL) == (
        services_header.sectionSize(_SERVICE_STATUS_COL)
    )
    # PID is column 1 in both tables and both start it from the same shared
    # formula; pinned so it stays that way.
    assert process_header.sectionSize(1) == services_header.sectionSize(1)


def test_unchanged_column_widths_do_not_mark_the_layout_changed(qtbot):
    """Closing without touching anything must not rewrite the config -- the same
    courtesy the splitters and the window size get."""
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    # Seed exactly what the tables now report, the way a prior session's close
    # would have left each table's section.
    window._app_config.services_table.column_widths = window.services_panel.saved_column_widths()
    window._app_config.processes_table.column_widths = window.process_panel.saved_column_widths()

    # Scoped to the tables' own sections: whether the splitters have anything to
    # say is those specs' business, not this one's.
    sections = window._changed_layout_fields()
    assert "services_table" not in sections
    assert "processes_table" not in sections


def test_close_survives_an_unwritable_config(qtbot, tmp_path, monkeypatch):
    """Failing to save the layout must not block the window from closing."""
    from ui.main_window import MainWindow
    import ui.main_window as main_window_module
    from config import ConfigError

    def boom(path, sections):
        raise ConfigError("config.json is read-only")

    monkeypatch.setattr(main_window_module, "update_config_sections", boom)
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)
    window.show()

    window.close()

    assert window.isVisible() is False


# --- button icons and table selection ---------------------------------------


def test_row_action_buttons_show_icons_instead_of_text(qtbot):
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    actions_widget = window.services_panel.table.cellWidget(0, _ACTIONS_COL)
    for object_name, tooltip in (
        ("stop_button", "Stop"),
        ("start_button", "Start"),
        ("restart_button", "Restart"),
    ):
        button = actions_widget.findChild(object, object_name)
        assert button.text() == ""
        assert button.icon().isNull() is False
        assert button.toolTip() == tooltip


def test_bulk_buttons_keep_their_text_labels(qtbot):
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    assert window.services_panel.stop_all_button.text() == "Stop All"
    assert window.services_panel.start_all_button.text() == "Start All"
    assert window.services_panel.restart_all_button.text() == "Restart All"


def test_bulk_action_brackets_its_log_lines(qtbot, monkeypatch, caplog):
    """The point is being able to see which lines belong to the last command, so
    both ends are marked."""
    import logging

    from ui.main_window import MainWindow

    confirm(monkeypatch)

    controller = StubController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    with caplog.at_level(logging.INFO, logger="service_control"):
        window.services_panel.stop_all_button.click()
        # The run stops both services, so Stop All rightly stays dark; the
        # mirror direction is what comes back when it finishes.
        qtbot.waitUntil(lambda: window.services_panel.start_all_button.isEnabled(), timeout=5000)

    messages = [record.message for record in caplog.records]
    assert "--- Stop All: 2 services ---" in messages
    assert "Stop All: 2 succeeded, 0 failed" in messages


def test_bulk_summary_counts_failures(qtbot, monkeypatch, caplog):
    import logging

    from ui.main_window import MainWindow

    confirm(monkeypatch)

    class HalfFailingController(StubController):
        def stop_all(self, services, wait=None):
            return [
                ActionResult(svc.name, "stop", index == 0, "stopped" if index == 0 else "boom")
                for index, svc in enumerate(services)
            ]

    window = MainWindow(make_app_config(), HalfFailingController(), QtLogEmitter())
    qtbot.addWidget(window)

    with caplog.at_level(logging.INFO, logger="service_control"):
        window.services_panel.stop_all_button.click()
        qtbot.waitUntil(lambda: window.services_panel.stop_all_button.isEnabled(), timeout=5000)

    assert "Stop All: 1 succeeded, 1 failed" in [r.message for r in caplog.records]


def test_bulk_summary_reports_an_action_that_raised(qtbot, monkeypatch, caplog):
    """ActionWorker delivers an exception as the payload rather than a result list."""
    import logging

    from ui.main_window import MainWindow

    confirm(monkeypatch)

    class ExplodingController(StubController):
        def stop_all(self, services, wait=None):
            raise RuntimeError("rpc server unavailable")

    window = MainWindow(make_app_config(), ExplodingController(), QtLogEmitter())
    qtbot.addWidget(window)

    with caplog.at_level(logging.INFO, logger="service_control"):
        window.services_panel.stop_all_button.click()
        qtbot.waitUntil(lambda: window.services_panel.stop_all_button.isEnabled(), timeout=5000)

    assert any(
        r.message == "Stop All: failed: rpc server unavailable" for r in caplog.records
    )


def test_stop_all_leaves_already_stopped_services_alone(qtbot, monkeypatch):
    """An already-stopped service has no use for a stop command, so Stop All
    marches only the rows a stop would actually change."""
    confirm(monkeypatch)
    from ui.main_window import MainWindow

    controller = StubController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    poll_statuses(window.services_panel, {
        "Spooler": ServiceStatus.RUNNING,
        "MyCustomSvc": ServiceStatus.STOPPED,
    })

    window.services_panel.stop_all_button.click()

    qtbot.waitUntil(lambda: controller.stop_all_calls == [["Spooler"]], timeout=2000)


def test_start_all_leaves_already_running_services_alone(qtbot, monkeypatch):
    """The mirror rule: Start All skips whatever already runs."""
    confirm(monkeypatch)
    from ui.main_window import MainWindow

    controller = StubController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    poll_statuses(window.services_panel, {
        "Spooler": ServiceStatus.RUNNING,
        "MyCustomSvc": ServiceStatus.STOPPED,
    })

    window.services_panel.start_all_button.click()

    qtbot.waitUntil(lambda: controller.start_all_calls == [["MyCustomSvc"]], timeout=2000)


def test_restart_all_still_takes_every_service(qtbot, monkeypatch):
    """A restart is meaningful in either direction, so no service sits out."""
    from ui.main_window import MainWindow

    confirm(monkeypatch)

    class RecordingStub(StubController):
        def __init__(self):
            super().__init__()
            self.restart_batches = []

        def restart_all(self, services, wait=None):
            self.restart_batches.append([s.name for s in services])
            return super().restart_all(services, wait)

    controller = RecordingStub()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    poll_statuses(window.services_panel, {
        "Spooler": ServiceStatus.RUNNING,
        "MyCustomSvc": ServiceStatus.STOPPED,
    })

    window.services_panel.restart_all_button.click()

    qtbot.waitUntil(
        lambda: controller.restart_batches == [["Spooler", "MyCustomSvc"]], timeout=2000
    )


def test_bulk_confirmation_and_log_count_only_the_services_that_need_it(
    qtbot, monkeypatch, caplog
):
    """The dialog used to say the whole list would be acted on even when half of
    it was already in the target state."""
    import logging

    from PySide6.QtWidgets import QMessageBox

    from ui.main_window import MainWindow

    asked = {}

    def remember_text(parent, title, text, *args, **kwargs):
        asked["text"] = text
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", staticmethod(remember_text))

    controller = StubController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    poll_statuses(window.services_panel, {
        "Spooler": ServiceStatus.RUNNING,
        "MyCustomSvc": ServiceStatus.STOPPED,
    })

    with caplog.at_level(logging.INFO, logger="service_control"):
        window.services_panel.stop_all_button.click()
        qtbot.waitUntil(lambda: controller.stop_all_calls == [["Spooler"]], timeout=2000)

    assert asked["text"] == "This will stop 1 of 2 services. Continue?"
    assert "--- Stop All: 1 of 2 services ---" in [r.message for r in caplog.records]


def test_table_cells_cannot_be_selected(qtbot):
    """Selection stays off even though the name column is now editable — nothing
    in this table is worth selecting, and renaming does not need it."""
    from PySide6.QtWidgets import QAbstractItemView
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    assert window.services_panel.table.selectionMode() == QAbstractItemView.SelectionMode.NoSelection


def test_unchanged_splitter_position_does_not_rewrite_the_config(qtbot, tmp_path, monkeypatch):
    """Rewriting the config reformats it, so an untouched divider must leave the
    file byte-for-byte alone."""
    from ui.main_window import MainWindow

    config_path = write_config_file(tmp_path)
    app_config = make_app_config()
    app_config.main_window.splitter_sizes = [444, 222]
    app_config.main_window.tables_splitter_sizes = [300, 150]
    window = MainWindow(app_config, StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(window)
    monkeypatch.setattr(window.splitter, "sizes", lambda: [444, 222])
    monkeypatch.setattr(window.tables_splitter, "sizes", lambda: [300, 150])
    # Seeded with what the tables report, as a prior session's close would have
    # left each section -- otherwise this close records the widths and rewrites.
    app_config.services_table.column_widths = window.services_panel.saved_column_widths()
    app_config.processes_table.column_widths = window.process_panel.saved_column_widths()
    before = open(config_path, encoding="utf-8").read()

    window.close()

    assert open(config_path, encoding="utf-8").read() == before


def test_moved_splitter_position_does_rewrite_the_config(qtbot, tmp_path, monkeypatch):
    import json
    from ui.main_window import MainWindow

    config_path = write_config_file(tmp_path)
    app_config = make_app_config()
    app_config.main_window.splitter_sizes = [444, 222]
    window = MainWindow(app_config, StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(window)
    monkeypatch.setattr(window.splitter, "sizes", lambda: [300, 366])

    window.close()

    saved = json.loads(open(config_path, encoding="utf-8").read())
    assert saved["main_window"]["splitter_sizes"] == [300, 366]


# --- renaming, killing, and the header --------------------------------------

_NAME_COL, _PID_COL, _STATUS_COL = 0, 1, 2


def pid_label(window, row):
    from PySide6.QtWidgets import QLabel

    return window.services_panel.table.cellWidget(row, _PID_COL).findChild(QLabel, "pid_label")


def pid_text(window, row):
    return pid_label(window, row).text()


def kill_button(window, row):
    return window.services_panel.table.cellWidget(row, _PID_COL).findChild(object, "kill_button")


def poll_with_pids(qtbot, window, controller, pids):
    controller.poll_result = {
        name: ServiceInfo(name, ServiceStatus.RUNNING if pid else ServiceStatus.STOPPED, pid)
        for name, pid in pids.items()
    }
    window.services_panel.refresh_button.click()
    first = next(iter(pids))
    expected = str(pids[first]) if pids[first] else "—"
    qtbot.waitUntil(lambda: pid_text(window, 0) == expected, timeout=2000)


def test_service_name_column_is_editable_by_double_click(qtbot):
    from PySide6.QtWidgets import QAbstractItemView
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    assert window.services_panel.table.editTriggers() & QAbstractItemView.EditTrigger.DoubleClicked


def test_only_the_name_column_is_editable(qtbot):
    from PySide6.QtCore import Qt
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    assert window.services_panel.table.item(0, _NAME_COL).flags() & Qt.ItemFlag.ItemIsEditable
    assert not (window.services_panel.table.item(0, _STATUS_COL).flags() & Qt.ItemFlag.ItemIsEditable)


def test_editing_the_name_renames_the_service(qtbot, tmp_path):
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)

    window.services_panel.table.item(0, _NAME_COL).setText("Printing")

    assert window.services_panel._services[0].display_name == "Printing"
    assert window.services_panel._services[1].display_name == "My Custom Service"


def test_editing_the_name_writes_the_config(qtbot, tmp_path):
    import json
    from ui.main_window import MainWindow

    config_path = write_config_file(tmp_path)
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(window)

    window.services_panel.table.item(0, _NAME_COL).setText("Printing")

    entries = json.loads(open(config_path, encoding="utf-8").read())["services"]
    assert entries[0] == {"name": "Spooler", "display_name": "Printing"}


def test_a_blank_name_reverts_to_the_previous_one(qtbot, tmp_path):
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)

    window.services_panel.table.item(0, _NAME_COL).setText("   ")

    assert window.services_panel.table.item(0, _NAME_COL).text() == "Print Spooler"
    assert window.services_panel._services[0].display_name == "Print Spooler"


def test_surrounding_whitespace_is_trimmed_from_a_new_name(qtbot, tmp_path):
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)

    window.services_panel.table.item(0, _NAME_COL).setText("  Printing  ")

    assert window.services_panel.table.item(0, _NAME_COL).text() == "Printing"
    assert window.services_panel._services[0].display_name == "Printing"


def test_renaming_a_service_not_yet_in_the_config_still_renames_it(qtbot, tmp_path):
    """A service added but not persisted has no entry to rewrite; the rename must
    still take effect in the session rather than blowing up."""
    from ui.main_window import MainWindow

    config_path = write_config_file(tmp_path, service_names=("Spooler",))
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(window)

    window.services_panel.table.item(1, _NAME_COL).setText("Renamed")

    assert window.services_panel._services[1].display_name == "Renamed"


def test_rename_config_write_failure_warns_but_keeps_the_name(qtbot, tmp_path, monkeypatch):
    from config import ConfigError
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)

    def boom(*args, **kwargs):
        raise ConfigError("disk is full")

    monkeypatch.setattr("ui.services_panel.update_service_display_name", boom)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: warnings.append(a)))

    window.services_panel.table.item(0, _NAME_COL).setText("Printing")

    assert warnings, "the failed write was not reported"
    assert window.services_panel._services[0].display_name == "Printing"


def test_poll_updates_do_not_disturb_the_service_names(qtbot):
    from ui.main_window import MainWindow

    controller = StubController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    poll_with_pids(qtbot, window, controller, {"Spooler": 4210, "MyCustomSvc": None})

    assert window.services_panel.table.item(0, _NAME_COL).text() == "Print Spooler"
    assert window.services_panel._services[0].display_name == "Print Spooler"


def test_pid_column_shows_the_pid_next_to_a_kill_button(qtbot):
    from ui.main_window import MainWindow

    controller = StubController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    assert pid_text(window, 0) == "—"
    assert kill_button(window, 0) is not None

    poll_with_pids(qtbot, window, controller, {"Spooler": 4210, "MyCustomSvc": None})

    assert pid_text(window, 0) == "4210"


def test_kill_button_is_disabled_until_a_pid_is_known(qtbot):
    from ui.main_window import MainWindow

    controller = StubController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    assert kill_button(window, 0).isEnabled() is False

    poll_with_pids(qtbot, window, controller, {"Spooler": 4210, "MyCustomSvc": None})

    assert kill_button(window, 0).isEnabled() is True
    assert kill_button(window, 1).isEnabled() is False


def test_kill_button_confirms_then_kills_the_pid(qtbot, monkeypatch):
    from ui.main_window import MainWindow

    controller = StubController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    poll_with_pids(qtbot, window, controller, {"Spooler": 4210, "MyCustomSvc": None})
    confirm(monkeypatch)

    kill_button(window, 0).click()

    qtbot.waitUntil(lambda: controller.kill_calls == [("Spooler", 4210)], timeout=2000)


def test_removing_a_service_forgets_everything_keyed_by_its_name(qtbot, tmp_path, monkeypatch):
    """Five dicts are keyed by service name and populated from four places. A name
    left behind in any of them is never collected again."""
    from ui.main_window import MainWindow

    confirm(monkeypatch)
    controller = StubController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)
    poll_with_pids(qtbot, window, controller, {"Spooler": 4210, "MyCustomSvc": None})
    window.services_panel._last_status["Spooler"] = ServiceStatus.RUNNING
    window.services_panel._action_deadlines["Spooler"] = ("graceful", time.monotonic() + 30)
    window.services_panel._action_waits["Spooler"] = object()
    window.services_panel._busy_services.add("Spooler")

    remove_button(window, 0).click()

    panel = window.services_panel
    for state in (panel._pids, panel._last_status, panel._action_waits, panel._action_deadlines):
        assert "Spooler" not in state
    assert "Spooler" not in window.services_panel._busy_services


def test_a_pid_that_changes_under_the_confirmation_is_not_killed(qtbot, monkeypatch):
    """QMessageBox.question runs a nested event loop, so polls keep landing while
    the user reads it. Killing the PID they agreed to after the service died and
    came back would end whatever unrelated process now holds that number."""
    from ui.main_window import MainWindow

    controller = StubController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    poll_with_pids(qtbot, window, controller, {"Spooler": 4210, "MyCustomSvc": None})

    def answer_yes_after_a_poll_lands(*a, **k):
        window.services_panel._pids["Spooler"] = 9999
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", staticmethod(answer_yes_after_a_poll_lands))

    kill_button(window, 0).click()

    assert controller.kill_calls == []


def test_kill_button_cancelled_kills_nothing(qtbot, monkeypatch):
    from ui.main_window import MainWindow

    controller = StubController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    poll_with_pids(qtbot, window, controller, {"Spooler": 4210, "MyCustomSvc": None})
    confirm(monkeypatch, answer=False)

    kill_button(window, 0).click()

    assert controller.kill_calls == []


def test_kill_button_is_disabled_while_a_row_action_runs(qtbot):
    from ui.main_window import MainWindow

    controller = StubController()
    release = threading.Event()

    def slow_stop(svc):
        release.wait(timeout=5)
        return ActionResult(svc.name, "stop", True, "stopped")

    controller.stop_service = slow_stop
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    poll_with_pids(qtbot, window, controller, {"Spooler": 4210, "MyCustomSvc": None})

    window.services_panel.table.cellWidget(0, _ACTIONS_COL).findChild(object, "stop_button").click()

    assert kill_button(window, 0).isEnabled() is False
    release.set()
    qtbot.waitUntil(lambda: kill_button(window, 0).isEnabled(), timeout=5000)


def test_removing_a_service_keeps_the_kill_buttons_on_the_right_rows(qtbot, tmp_path, monkeypatch):
    from ui.main_window import MainWindow

    confirm(monkeypatch)
    controller = StubController()
    names = [name for name, _ in _THREE_SERVICES]
    window = MainWindow(
        make_app_config(_THREE_SERVICES),
        controller,
        QtLogEmitter(),
        write_config_file(tmp_path, names),
    )
    qtbot.addWidget(window)
    poll_with_pids(qtbot, window, controller, {"Spooler": 4210, "MyCustomSvc": 111, "W32Time": 222})

    remove_button(window, 1).click()
    kill_button(window, 1).click()

    qtbot.waitUntil(lambda: controller.kill_calls == [("W32Time", 222)], timeout=2000)


def test_both_tables_use_the_same_default_header(qtbot):
    """The services table once wore its own tinted header; the default one the
    process table uses is the look, and one look for both reads as one system."""
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    assert window.services_panel.table.horizontalHeader().styleSheet() == ""
    assert window.process_panel.table.horizontalHeader().styleSheet() == ""




def double_click_cell(qtbot, window, row, col):
    """Double-click a cell the way a mouse does.

    QTest.mouseDClick on its own does not open an editor: the view only treats a
    double-click as one when the index was already pressed, which a real click
    sequence does and the synthetic double-click alone does not."""
    from PySide6.QtCore import Qt

    table = window.services_panel.table
    pos = table.visualRect(table.model().index(row, col)).center()
    qtbot.mousePress(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    qtbot.mouseRelease(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    qtbot.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)


def test_double_clicking_a_name_opens_an_editor_in_place(qtbot):
    """The point of the feature: not just that the item is editable, but that a
    double-click on it actually starts an edit."""
    from PySide6.QtWidgets import QAbstractItemView
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)

    double_click_cell(qtbot, window, 0, _NAME_COL)

    assert window.services_panel.table.state() == QAbstractItemView.State.EditingState


def test_double_clicking_the_status_column_does_not_open_an_editor(qtbot):
    from PySide6.QtWidgets import QAbstractItemView
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)

    double_click_cell(qtbot, window, 0, _STATUS_COL)

    assert window.services_panel.table.state() != QAbstractItemView.State.EditingState


def test_an_edit_committed_through_the_editor_renames_the_service(qtbot, tmp_path):
    from PySide6.QtCore import Qt
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)

    double_click_cell(qtbot, window, 0, _NAME_COL)
    editor = window.services_panel.table.focusWidget()
    editor.setText("Printing")
    qtbot.keyClick(editor, Qt.Key.Key_Return)
    # The delegate commits the editor through a queued call, so the rename only
    # lands once the event loop has turned over.
    qtbot.waitUntil(lambda: window.services_panel.table.item(0, _NAME_COL).text() == "Printing", timeout=2000)

    assert window.services_panel._services[0].display_name == "Printing"


def test_an_edit_abandoned_with_escape_keeps_the_old_name(qtbot, tmp_path):
    from PySide6.QtCore import Qt
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), write_config_file(tmp_path))
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)

    double_click_cell(qtbot, window, 0, _NAME_COL)
    editor = window.services_panel.table.focusWidget()
    editor.setText("Printing")
    qtbot.keyClick(editor, Qt.Key.Key_Escape)
    qtbot.wait(50)

    assert window.services_panel._services[0].display_name == "Print Spooler"
    assert window.services_panel.table.item(0, _NAME_COL).text() == "Print Spooler"


# --- schematic buttons, PID width, remembered geometry ----------------------


def render_table(window):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage

    viewport = window.services_panel.table.viewport()
    image = QImage(viewport.size(), QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.white)
    viewport.render(image)
    return image


def cell_colors(window, image, row, col):
    rect = window.services_panel.table.visualRect(window.services_panel.table.model().index(row, col))
    y = rect.center().y()
    return [image.pixelColor(x, y).name() for x in range(rect.left(), rect.right() + 1)]


def background_color(colors):
    from collections import Counter

    return Counter(colors).most_common(1)[0][0]


def row_buttons(window, row):
    from PySide6.QtWidgets import QPushButton

    buttons = []
    for col in (_PID_COL, _ACTIONS_COL, _REMOVE_COL):
        widget = window.services_panel.table.cellWidget(row, col)
        buttons.extend(widget.findChildren(QPushButton))
    return buttons


def test_row_buttons_paint_no_button_face(qtbot):
    """Schematic means line art on the row, not a strip of raised buttons: the
    cells holding buttons must look like the cells that do not."""
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)

    image = render_table(window)
    plain = background_color(cell_colors(window, image, 0, _NAME_COL))

    for col in (3, _REMOVE_COL):
        assert background_color(cell_colors(window, image, 0, col)) == plain, \
            f"column {col} paints a button face behind its icons"


def test_row_button_icons_are_monochrome_line_art(qtbot):
    """One flat colour, and only a little of the box inked — no filled shapes."""
    from PySide6.QtCore import QSize
    from ui.icons import ICON_SIZE
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    for button in row_buttons(window, 0):
        image = button.icon().pixmap(QSize(ICON_SIZE, ICON_SIZE)).toImage()
        inked = [
            image.pixelColor(x, y)
            for y in range(image.height())
            for x in range(image.width())
            if image.pixelColor(x, y).alpha() > 150
        ]
        assert inked, f"{button.objectName()} has a blank icon"
        assert inked and len({(c.red(), c.green(), c.blue()) for c in inked}) <= 4, \
            f"{button.objectName()} is not monochrome"
        assert len(inked) < image.width() * image.height() / 3, \
            f"{button.objectName()} is a filled shape, not line art"


def test_every_row_button_carries_an_icon_and_no_text(qtbot):
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    for button in row_buttons(window, 0):
        assert button.text() == ""
        assert button.icon().isNull() is False
        assert button.toolTip() != ""


def test_pid_column_is_wide_enough_for_a_six_digit_pid(qtbot):
    """The PID cell holds a widget, so the column cannot size itself to its
    contents the way an item column does — it was clipping the number."""
    from ui.main_window import MainWindow

    controller = StubController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)

    poll_with_pids(qtbot, window, controller, {"Spooler": 482910, "MyCustomSvc": None})
    label = pid_label(window, 0)

    assert label.text() == "482910"
    # The label is only re-laid out once the event loop turns over, so measuring
    # it straight after the poll reads a stale width.
    qtbot.waitUntil(
        lambda: label.width() >= label.sizeHint().width(),
        timeout=2000,
    )


def test_window_size_is_saved_on_close(qtbot, tmp_path):
    import json
    from ui.main_window import MainWindow

    config_path = write_config_file(tmp_path)
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(window)
    window.resize(1000, 640)

    window.close()

    saved = json.loads(open(config_path, encoding="utf-8").read())
    assert (saved["main_window"]["width"], saved["main_window"]["height"]) == (1000, 640)


def test_saved_window_size_is_restored(qtbot, tmp_path):
    from config import load_config
    from ui.main_window import MainWindow

    config_path = write_config_file(tmp_path)
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(window)
    window.resize(1000, 640)
    window.close()

    restored = MainWindow(load_config(config_path), StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(restored)

    assert (restored.width(), restored.height()) == (1000, 640)


def test_unchanged_window_size_does_not_rewrite_the_config(qtbot, tmp_path, monkeypatch):
    from ui.main_window import MainWindow

    config_path = write_config_file(tmp_path)
    app_config = make_app_config()
    app_config.main_window.splitter_sizes = [444, 222]
    app_config.main_window.tables_splitter_sizes = [300, 150]
    window = MainWindow(app_config, StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(window)
    monkeypatch.setattr(window.splitter, "sizes", lambda: [444, 222])
    monkeypatch.setattr(window.tables_splitter, "sizes", lambda: [300, 150])
    # Seeded with what the tables report, as a prior session's close would have
    # left each section -- otherwise this close records the widths and rewrites.
    app_config.services_table.column_widths = window.services_panel.saved_column_widths()
    app_config.processes_table.column_widths = window.process_panel.saved_column_widths()
    before = open(config_path, encoding="utf-8").read()

    window.close()

    assert open(config_path, encoding="utf-8").read() == before


def test_a_window_smaller_than_the_minimum_is_not_saved(qtbot, tmp_path):
    """load_config rejects dimensions under the minimum, so saving one would
    leave a config the app then refuses to start from."""
    import json
    from config import MIN_WINDOW_DIMENSION
    from ui.main_window import MainWindow

    config_path = write_config_file(tmp_path)
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(window)
    window.setMinimumSize(1, 1)
    window.resize(MIN_WINDOW_DIMENSION - 100, MIN_WINDOW_DIMENSION - 100)

    window.close()

    saved = json.loads(open(config_path, encoding="utf-8").read())
    main_window_section = saved.get("main_window", {})
    assert main_window_section.get("width", 1100) >= MIN_WINDOW_DIMENSION
    assert main_window_section.get("height", 750) >= MIN_WINDOW_DIMENSION


def test_a_maximized_window_saves_the_size_it_would_restore_to(qtbot, tmp_path):
    """Saving the maximized size would reopen a window that fills the screen but
    is not maximized, which is not what was on screen when it closed."""
    import json
    from ui.main_window import MainWindow

    config_path = write_config_file(tmp_path)
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(window)
    window.resize(1000, 640)
    window.show()
    qtbot.waitExposed(window)
    window.showMaximized()
    qtbot.waitUntil(lambda: window.isMaximized(), timeout=2000)

    window.close()

    saved = json.loads(open(config_path, encoding="utf-8").read())
    assert (saved["main_window"]["width"], saved["main_window"]["height"]) == (1000, 640)


def test_closing_while_maximized_saves_that_it_was_maximized(qtbot, tmp_path):
    """The restored size alone reopens a window that is merely large. Saving the
    maximized flag beside it is what brings back the state that was on screen."""
    import json
    from ui.main_window import MainWindow

    config_path = write_config_file(tmp_path)
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)
    window.showMaximized()
    qtbot.waitUntil(lambda: window.isMaximized(), timeout=2000)

    window.close()

    saved = json.loads(open(config_path, encoding="utf-8").read())
    assert saved["main_window"]["maximized"] is True


def test_closing_unmaximized_clears_a_stale_maximized_flag(qtbot, tmp_path):
    """A session that ends un-maximized must not leave the previous session's
    maximized flag behind, or the next launch would maximize uninvited."""
    import json
    from ui.main_window import MainWindow

    config_path = write_config_file(tmp_path)
    app_config = make_app_config()
    app_config.main_window.maximized = True
    window = MainWindow(app_config, StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(window)

    # Constructing with the flag set maximizes the window; put it back down
    # before closing, the way a user un-maximizing before quitting would.
    window.showNormal()

    window.close()

    saved = json.loads(open(config_path, encoding="utf-8").read())
    assert saved["main_window"]["maximized"] is False


def test_a_session_saved_as_maximized_reopens_maximized(qtbot):
    from ui.main_window import MainWindow

    app_config = make_app_config()
    app_config.main_window.maximized = True

    window = MainWindow(app_config, StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    assert window.isMaximized() is True


def test_an_unmarked_session_opens_at_its_configured_size_not_maximized(qtbot):
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    assert window.isMaximized() is False


def test_splitter_and_window_size_are_written_in_one_go(qtbot, tmp_path, monkeypatch):
    """Both live in the same file; two writes would reformat it twice on close."""
    import config as config_module
    from ui.main_window import MainWindow

    config_path = write_config_file(tmp_path)
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(window)
    window.resize(1000, 640)
    monkeypatch.setattr(window.splitter, "sizes", lambda: [300, 366])

    writes = []
    real_write = config_module.update_config_sections
    monkeypatch.setattr(
        config_module, "update_config_sections",
        lambda path, sections: (writes.append(sections), real_write(path, sections))[1],
    )
    import ui.main_window as main_window_module
    monkeypatch.setattr(
        main_window_module, "update_config_sections", config_module.update_config_sections
    )

    window.close()

    assert len(writes) == 1, f"the config was written {len(writes)} times on close"
    # The window geometry and the tables' widths may move together, but they
    # still land in their own sections within that single rewrite.
    assert writes[0]["main_window"]["splitter_sizes"] == [300, 366]
    assert writes[0]["main_window"]["width"] == 1000
    assert set(writes[0]["services_table"]["column_widths"]) == {"PID", "Status", "Startup"}


def test_main_header_does_not_bold_its_sections(qtbot):
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    assert window.services_panel.table.horizontalHeader().highlightSections() is False


def test_hovering_a_row_does_not_change_its_background(qtbot):
    """Nothing in this table can be selected, so a hover highlight promises an
    interaction the row does not have."""
    from PySide6.QtCore import QEvent, QPoint
    from PySide6.QtGui import QHoverEvent
    from PySide6.QtWidgets import QApplication

    window = MainWindow_(qtbot)
    table = window.services_panel.table
    rect = table.visualRect(table.model().index(0, _NAME_COL))

    before = background_color(cell_colors(window, render_table(window), 0, _NAME_COL))

    QApplication.sendEvent(
        table.viewport(),
        QHoverEvent(QEvent.Type.HoverMove, rect.center(), QPoint(-1, -1), rect.center()),
    )
    qtbot.mouseMove(table.viewport(), rect.center())
    QApplication.processEvents()

    after = background_color(cell_colors(window, render_table(window), 0, _NAME_COL))

    assert after == before, "the row changed colour under the mouse"


def MainWindow_(qtbot):
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)
    return window


# --- refresh age --------------------------------------------------------


def test_refresh_age_starts_as_never(qtbot):
    from ui.main_window import MainWindow

    controller = StubController()
    controller.poll_result = {}
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    assert window.services_panel.refresh_age_label.text() == "not refreshed yet"


def test_refresh_age_resets_when_a_poll_lands(qtbot):
    from ui.main_window import MainWindow

    controller = StubController()
    controller.poll_result = {
        "Spooler": ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210),
        "MyCustomSvc": ServiceInfo("MyCustomSvc", ServiceStatus.STOPPED, None),
    }
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    # The constructor already polls, so age the label first -- otherwise it may
    # read "0s ago" before the click and the assertion proves nothing.
    window.services_panel._last_refresh = time.monotonic() - 5
    window.services_panel._update_refresh_age()
    assert window.services_panel.refresh_age_label.text() == "refreshed 5s ago"

    window.services_panel.refresh_button.click()
    qtbot.waitUntil(lambda: window.services_panel.refresh_age_label.text() == "refreshed 0s ago", timeout=2000)


def test_refresh_age_counts_up_from_the_last_poll(qtbot):
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    window.services_panel._last_refresh = time.monotonic() - 5
    window.services_panel._update_refresh_age()

    assert window.services_panel.refresh_age_label.text() == "refreshed 5s ago"


# --- the countdown and the interruptible kill button ------------------------


class WaitingController(StubController):
    """Stops by reporting a graceful wait and then polling for cancellation, the
    way the real controller does, so a test can look at the row mid-wait."""

    def __init__(self, phase=None, seconds=30):
        super().__init__()
        from controller import WaitPhase

        self.phase = phase or WaitPhase.GRACEFUL
        self.seconds = seconds
        self.was_cancelled = False
        self.finish = threading.Event()

    def stop_service(self, svc, wait=None):
        wait.started(svc.name, self.phase, self.seconds)
        try:
            for _ in range(500):
                if wait.cancelled():
                    self.was_cancelled = True
                    break
                if self.finish.wait(0.01):
                    break
        finally:
            wait.ended(svc.name)
        return super().stop_service(svc)


def start_stop_and_wait_for_countdown(qtbot, window, prefix):
    stop_button = window.services_panel.table.cellWidget(0, _ACTIONS_COL).findChild(object, "stop_button")
    stop_button.click()
    qtbot.waitUntil(
        lambda: window.services_panel.table.item(0, _STATUS_COL).text().startswith(prefix), timeout=5000
    )


def test_graceful_wait_counts_down_in_the_status_cell(qtbot):
    from ui.main_window import MainWindow

    controller = WaitingController(seconds=30)
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    start_stop_and_wait_for_countdown(qtbot, window, "Stopping…")

    # Rounded from the remaining time, so a slow machine can legitimately show 29s.
    assert re.fullmatch(r"Stopping… (30|29)s", window.services_panel.table.item(0, _STATUS_COL).text())
    controller.finish.set()


def test_the_kill_button_is_live_during_a_graceful_wait(qtbot):
    from ui.main_window import MainWindow

    controller = WaitingController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    start_stop_and_wait_for_countdown(qtbot, window, "Stopping…")

    assert kill_button(window, 0).isEnabled() is True
    controller.finish.set()


def test_pressing_kill_during_a_wait_cancels_it_and_starts_no_new_action(qtbot):
    """The wait was going to force-kill anyway; pressing kill only brings it
    forward, so there is nothing to confirm and no second worker to start."""
    from ui.main_window import MainWindow

    controller = WaitingController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    start_stop_and_wait_for_countdown(qtbot, window, "Stopping…")

    kill_button(window, 0).click()

    qtbot.waitUntil(lambda: controller.was_cancelled, timeout=5000)
    assert controller.kill_calls == []


def test_the_kill_button_is_dead_during_the_wait_after_a_kill(qtbot):
    from controller import WaitPhase
    from ui.main_window import MainWindow

    controller = WaitingController(phase=WaitPhase.AFTER_KILL, seconds=10)
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    start_stop_and_wait_for_countdown(qtbot, window, "Killed, waiting…")

    assert window.services_panel.table.item(0, _STATUS_COL).text() == "Killed, waiting… 10s"
    assert kill_button(window, 0).isEnabled() is False
    controller.finish.set()


def test_a_poll_landing_mid_countdown_does_not_clobber_it(qtbot):
    """During the wait after a kill the SCM has not caught up and still answers
    Running, which is the one thing the cell must not say."""
    from controller import WaitPhase
    from ui.main_window import MainWindow

    controller = WaitingController(phase=WaitPhase.AFTER_KILL, seconds=10)
    controller.poll_result = {
        "Spooler": ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210),
        "MyCustomSvc": ServiceInfo("MyCustomSvc", ServiceStatus.STOPPED, None),
    }
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    start_stop_and_wait_for_countdown(qtbot, window, "Killed, waiting…")

    window.services_panel.refresh_button.click()
    qtbot.waitUntil(lambda: pid_text(window, 0) == "4210", timeout=2000)

    assert window.services_panel.table.item(0, _STATUS_COL).text().startswith("Killed, waiting…")
    controller.finish.set()


def test_a_poll_landing_during_a_graceful_wait_does_not_clobber_it(qtbot):
    """The AFTER_KILL case above is the more wrong one, but this is the wait that
    runs on every single stop."""
    from ui.main_window import MainWindow

    controller = WaitingController(seconds=30)
    controller.poll_result = {
        "Spooler": ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210),
        "MyCustomSvc": ServiceInfo("MyCustomSvc", ServiceStatus.STOPPED, None),
    }
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    start_stop_and_wait_for_countdown(qtbot, window, "Stopping…")

    window.services_panel.refresh_button.click()
    qtbot.waitUntil(lambda: pid_text(window, 0) == "4210", timeout=2000)

    assert window.services_panel.table.item(0, _STATUS_COL).text().startswith("Stopping…")
    controller.finish.set()


def test_the_status_cell_returns_to_the_polled_status_after_the_wait(qtbot):
    from ui.main_window import MainWindow

    controller = WaitingController()
    controller.poll_result = {
        "Spooler": ServiceInfo("Spooler", ServiceStatus.STOPPED, None),
        "MyCustomSvc": ServiceInfo("MyCustomSvc", ServiceStatus.STOPPED, None),
    }
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    start_stop_and_wait_for_countdown(qtbot, window, "Stopping…")

    controller.finish.set()

    qtbot.waitUntil(
        lambda: window.services_panel.table.item(0, _STATUS_COL).text() == "Stopped", timeout=5000
    )
    assert kill_button(window, 0).isEnabled() is False


class NeverEndingWaitController(StubController):
    """Reports a wait start and then returns without ever reporting its end, the
    way a controller with a broken try/finally would."""

    def stop_service(self, svc, wait=None):
        from controller import WaitPhase

        wait.started(svc.name, WaitPhase.GRACEFUL, 30)
        return super().stop_service(svc)


def test_a_wait_that_never_ends_is_still_cleaned_up_when_the_action_finishes(qtbot):
    from ui.main_window import MainWindow

    controller = NeverEndingWaitController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    stop_button = window.services_panel.table.cellWidget(0, _ACTIONS_COL).findChild(object, "stop_button")
    stop_button.click()
    qtbot.waitUntil(lambda: not window.services_panel._busy_services, timeout=5000)

    # A stranded deadline would pin the row's status cell for the rest of the
    # session, since _on_tick keeps re-rendering every service it names.
    assert window.services_panel._action_deadlines == {}
    assert window.services_panel._action_waits == {}


class RestartingController(StubController):
    """Restarts the way the real controller does: a graceful stop wait, then a
    start wait opened straight after it, with the poll still answering Stopped in
    between — which is exactly the reading the row must not fall back to."""

    def __init__(self, seconds=30):
        super().__init__()
        self.seconds = seconds
        self.finish = threading.Event()

    def restart_service(self, svc, wait=None):
        from controller import WaitPhase

        wait.started(svc.name, WaitPhase.GRACEFUL, self.seconds)
        wait.ended(svc.name)
        wait.started(svc.name, WaitPhase.STARTING, self.seconds)
        try:
            self.finish.wait(5)
        finally:
            wait.ended(svc.name)
        return ActionResult(svc.name, "restart", True, "started")


def test_a_restart_shows_the_start_rather_than_the_stop_it_just_finished(qtbot):
    """The stop half leaves the polled status at Stopped. Reporting the start as
    its own wait is what keeps the row off it."""
    from ui.main_window import MainWindow

    controller = RestartingController(seconds=30)
    controller.poll_result = {
        "Spooler": ServiceInfo("Spooler", ServiceStatus.STOPPED, None),
        "MyCustomSvc": ServiceInfo("MyCustomSvc", ServiceStatus.STOPPED, None),
    }
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    restart_button = window.services_panel.table.cellWidget(0, _ACTIONS_COL).findChild(object, "restart_button")
    restart_button.click()
    qtbot.waitUntil(
        lambda: window.services_panel.table.item(0, _STATUS_COL).text().startswith("Starting…"), timeout=5000
    )

    # Rounded from the remaining time, so a slow machine can legitimately show 29s.
    assert re.fullmatch(r"Starting… (30|29)s", window.services_panel.table.item(0, _STATUS_COL).text())
    # The kill button belongs to the graceful stop alone; there is nothing to cut
    # short about a start.
    assert kill_button(window, 0).isEnabled() is False
    controller.finish.set()


class BatchRestartController(StubController):
    """Hands the first service's result over and then holds the batch open, the
    way the real controller does while it works through the remaining services."""

    def __init__(self):
        super().__init__()
        self.finish = threading.Event()

    def restart_all(self, services, wait=None):
        results = [ActionResult(svc.name, "restart", True, "started") for svc in services]
        wait.finished(results[0])
        self.finish.wait(5)
        for result in results[1:]:
            wait.finished(result)
        return results


def test_a_bulk_restart_puts_each_service_on_its_row_as_it_finishes(qtbot, monkeypatch):
    """Held back until the batch ends, a service restarted first reads Stopped
    while the rest of the batch works through."""
    from ui.main_window import MainWindow

    confirm(monkeypatch)
    controller = BatchRestartController()
    controller.poll_result = {
        "Spooler": ServiceInfo("Spooler", ServiceStatus.STOPPED, None),
        "MyCustomSvc": ServiceInfo("MyCustomSvc", ServiceStatus.STOPPED, None),
    }
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    window.services_panel.restart_all_button.click()

    qtbot.waitUntil(
        lambda: window.services_panel.table.item(0, _STATUS_COL).text() == "Running", timeout=5000
    )
    # The batch is still running, so the service it has not reached yet stands at
    # its last real reading.
    assert window.services_panel.table.item(1, _STATUS_COL).text() == "Stopped"
    controller.finish.set()


def test_every_row_button_is_square(qtbot):
    """The buttons are frameless, so their hover tint fills the whole widget. A
    button wider than it is tall paints that tint as a wide bar around a square
    glyph, which reads as a stray highlight rather than as the glyph lighting up."""
    from PySide6.QtWidgets import QPushButton
    from ui.main_window import MainWindow
    from ui.services_panel import _ACTIONS_COL, _PID_COL, _REMOVE_COL

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)

    buttons = []
    for column in (_PID_COL, _ACTIONS_COL, _REMOVE_COL):
        cell = window.services_panel.table.cellWidget(0, column)
        buttons.extend(cell.findChildren(QPushButton))

    assert [b.objectName() for b in buttons] == [
        "kill_button",
        "stop_button",
        "start_button",
        "restart_button",
        "remove_button",
    ]
    for button in buttons:
        assert button.size().width() == button.size().height(), button.objectName()
        # A tint taller than the row would bleed into its neighbours.
        assert button.size().height() <= window.services_panel.table.rowHeight(0)


def test_row_buttons_are_inset_from_the_cell_edges_by_the_gap_between_them(qtbot):
    """A button flush against the column boundary puts its hover tint hard up against
    the neighbouring cell, which makes the tint look like it belongs to the wrong
    column. The inset matches the gap between two buttons so the spacing reads evenly."""
    from PySide6.QtWidgets import QPushButton
    from ui.main_window import MainWindow
    from ui.services_panel import _ACTIONS_COL, _PID_COL, _REMOVE_COL
    from ui.tables import ROW_BUTTON_GAP

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)

    for column in (_PID_COL, _ACTIONS_COL, _REMOVE_COL):
        cell = window.services_panel.table.cellWidget(0, column)
        rects = [b.geometry() for b in cell.findChildren(QPushButton)]
        assert rects, column
        # The PID cell leads with its number, so only its trailing edge is a button.
        if column != _PID_COL:
            assert rects[0].left() == ROW_BUTTON_GAP, column
        assert cell.width() - rects[-1].right() - 1 == ROW_BUTTON_GAP, column

    actions = window.services_panel.table.cellWidget(0, _ACTIONS_COL).findChildren(QPushButton)
    gaps = [b.geometry().left() - a.geometry().right() - 1 for a, b in zip(actions, actions[1:])]
    assert gaps == [ROW_BUTTON_GAP] * 2


# --- status updates land without waiting for the next poll -------------------

class GatedPollController(StubController):
    """A controller whose polls finish only when the test says so.

    Each poll snapshots `poll_result` when it starts, the way a real one reads
    the machine at the moment it runs, and delivers that snapshot whenever the
    gate opens. That gap is where a poll goes stale: the answer on its way back
    describes the machine as it was before the action the user just took."""

    def __init__(self):
        super().__init__()
        self.gate = threading.Event()
        self.gate.set()
        self.poll_count = 0

    def poll_all(self, services):
        snapshot = dict(self.poll_result)
        self.poll_count += 1
        self.polled_names = [svc.name for svc in services]
        self.gate.wait(5)
        return snapshot


class FailingStopController(GatedPollController):
    def stop_service(self, svc, wait=None):
        self.stop_calls.append(svc.name)
        return ActionResult(svc.name, "stop", False, "access denied")


def make_quiet_config(services=_DEFAULT_SERVICES):
    """A config whose poll timer will not fire during a test, so the only polls
    are the ones the test or the window's own logic asks for."""
    app_config = make_app_config(services)
    app_config.main_window.poll_interval_seconds = 60
    return app_config


def running_everywhere():
    return {
        "Spooler": ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210),
        "MyCustomSvc": ServiceInfo("MyCustomSvc", ServiceStatus.RUNNING, 5120),
    }


def stopped_everywhere():
    return {
        "Spooler": ServiceInfo("Spooler", ServiceStatus.STOPPED, None),
        "MyCustomSvc": ServiceInfo("MyCustomSvc", ServiceStatus.STOPPED, None),
    }


def wait_for_status(qtbot, window, row, text, timeout=2000):
    qtbot.waitUntil(
        lambda: window.services_panel.table.item(row, _STATUS_COL).text() == text, timeout=timeout
    )


def row_action_button(window, row, name):
    return window.services_panel.table.cellWidget(row, _ACTIONS_COL).findChild(object, name)


def test_a_successful_stop_shows_stopped_before_any_poll_confirms_it(qtbot):
    """The status cell is what the user watches to know the stop worked. Waiting
    a whole poll interval to redraw it reads as the button having done nothing."""
    from ui.main_window import MainWindow

    controller = GatedPollController()
    controller.poll_result = running_everywhere()
    window = MainWindow(make_quiet_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    wait_for_status(qtbot, window, 0, "Running")

    # No poll may finish from here on, so anything that appears is the window's
    # own doing rather than a fresh reading.
    controller.gate.clear()
    row_action_button(window, 0, "stop_button").click()

    wait_for_status(qtbot, window, 0, "Stopped")
    controller.gate.set()


def test_a_successful_stop_clears_the_pid_before_any_poll_confirms_it(qtbot):
    from ui.main_window import MainWindow

    controller = GatedPollController()
    controller.poll_result = running_everywhere()
    window = MainWindow(make_quiet_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: pid_text(window, 0) == "4210", timeout=2000)

    controller.gate.clear()
    row_action_button(window, 0, "stop_button").click()

    qtbot.waitUntil(lambda: pid_text(window, 0) == "—", timeout=2000)
    controller.gate.set()


def test_a_successful_start_shows_running_before_any_poll_confirms_it(qtbot):
    from ui.main_window import MainWindow

    controller = GatedPollController()
    controller.poll_result = stopped_everywhere()
    window = MainWindow(make_quiet_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    wait_for_status(qtbot, window, 0, "Stopped")

    controller.gate.clear()
    row_action_button(window, 0, "start_button").click()

    wait_for_status(qtbot, window, 0, "Running")
    controller.gate.set()


class StartingController(GatedPollController):
    """Reports the PID its confirming query returned, the way the real
    controller does once the start has been confirmed."""

    def start_service(self, svc, wait=None):
        return ActionResult(svc.name, "start", True, "started", 7331)


def test_a_successful_start_shows_the_pid_before_any_poll_confirms_it(qtbot):
    """The status cell reads Running the moment the start lands. An empty PID
    column beside it reads as a service that came up without a process, and
    leaves the row's ✕ dead until a poll gets round to filling the gap in."""
    from ui.main_window import MainWindow

    controller = StartingController()
    controller.poll_result = stopped_everywhere()
    window = MainWindow(make_quiet_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    wait_for_status(qtbot, window, 0, "Stopped")

    # No poll may finish from here on, so anything that appears is the window's
    # own doing rather than a fresh reading.
    controller.gate.clear()
    row_action_button(window, 0, "start_button").click()

    qtbot.waitUntil(lambda: pid_text(window, 0) == "7331", timeout=2000)
    assert kill_button(window, 0).isEnabled() is True
    controller.gate.set()


def test_a_failed_stop_does_not_claim_the_service_stopped(qtbot):
    """The optimistic update is the window reporting what the action achieved.
    An action that achieved nothing has nothing to report, and the last real
    reading stands until a poll replaces it."""
    from ui.main_window import MainWindow

    controller = FailingStopController()
    controller.poll_result = running_everywhere()
    window = MainWindow(make_quiet_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    wait_for_status(qtbot, window, 0, "Running")

    # Held shut so nothing but the window itself can write to the status cell;
    # otherwise the poll that follows the action puts Running back regardless and
    # the test would pass even if the failed stop had claimed Stopped.
    controller.gate.clear()
    row_action_button(window, 0, "stop_button").click()
    qtbot.waitUntil(lambda: controller.stop_calls == ["Spooler"], timeout=2000)

    assert window.services_panel.table.item(0, _STATUS_COL).text() == "Running"
    controller.gate.set()


def test_a_bulk_stop_shows_every_row_stopped_before_any_poll_confirms_it(qtbot, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from ui.main_window import MainWindow

    controller = GatedPollController()
    controller.poll_result = running_everywhere()
    window = MainWindow(make_quiet_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    wait_for_status(qtbot, window, 0, "Running")
    wait_for_status(qtbot, window, 1, "Running")

    controller.gate.clear()
    monkeypatch.setattr(
        QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes
    )
    window.services_panel.stop_all_button.click()

    qtbot.waitUntil(
        lambda: [window.services_panel.table.item(row, _STATUS_COL).text() for row in (0, 1)]
        == ["Stopped", "Stopped"],
        timeout=2000,
    )
    controller.gate.set()


def test_a_poll_that_started_before_an_action_is_discarded_when_it_lands(qtbot):
    """A poll in flight when a stop completes read the service while it was still
    running. Letting its answer land would put Running back on screen and hold it
    there until the following poll."""
    from ui.main_window import MainWindow

    controller = GatedPollController()
    controller.poll_result = running_everywhere()
    window = MainWindow(make_quiet_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    wait_for_status(qtbot, window, 0, "Running")

    # Put a poll in flight and hold it there, so it is still unanswered when the
    # stop finishes. It snapshotted Running.
    controller.gate.clear()
    window.services_panel.refresh_button.click()
    qtbot.waitUntil(lambda: controller.poll_count == 2, timeout=2000)

    row_action_button(window, 0, "stop_button").click()
    qtbot.waitUntil(lambda: controller.stop_calls == ["Spooler"], timeout=2000)

    # The machine has moved on; the held poll's answer has not.
    controller.poll_result = stopped_everywhere()
    controller.gate.set()

    qtbot.waitUntil(lambda: controller.poll_count == 3, timeout=2000)
    wait_for_status(qtbot, window, 0, "Stopped")


def test_a_poll_requested_while_one_is_in_flight_still_runs(qtbot):
    """_start_poll cannot start a second worker, so a request arriving while one
    is running has to be remembered -- otherwise the refresh a finished action
    asks for is dropped exactly when it matters most."""
    from ui.main_window import MainWindow

    controller = GatedPollController()
    controller.poll_result = running_everywhere()
    window = MainWindow(make_quiet_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    qtbot.waitUntil(lambda: controller.poll_count == 1, timeout=2000)

    controller.gate.clear()
    window.services_panel.refresh_button.click()
    qtbot.waitUntil(lambda: controller.poll_count == 2, timeout=2000)
    # Asked for while the second one is still held.
    window.services_panel.refresh_button.click()
    controller.gate.set()

    qtbot.waitUntil(lambda: controller.poll_count == 3, timeout=2000)


def test_a_poll_started_after_an_action_is_not_discarded(qtbot):
    """The guard drops polls older than the last action, not polls in general."""
    from ui.main_window import MainWindow

    controller = GatedPollController()
    controller.poll_result = running_everywhere()
    window = MainWindow(make_quiet_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    wait_for_status(qtbot, window, 0, "Running")

    row_action_button(window, 0, "stop_button").click()
    qtbot.waitUntil(lambda: controller.stop_calls == ["Spooler"], timeout=2000)
    controller.poll_result = {
        "Spooler": ServiceInfo("Spooler", ServiceStatus.RUNNING, 9999),
        "MyCustomSvc": ServiceInfo("MyCustomSvc", ServiceStatus.RUNNING, 5120),
    }
    window.services_panel.refresh_button.click()

    # Started after the action, so it is the newest word on the subject and
    # replaces the optimistic "Stopped" even though it disagrees with it.
    qtbot.waitUntil(lambda: pid_text(window, 0) == "9999", timeout=2000)
    assert window.services_panel.table.item(0, _STATUS_COL).text() == "Running"


# --- the process panel -------------------------------------------------------
# Its column indices come from ui.process_panel at the top of this file.


_PROC_PATH = "C:\\Sim\\bin\\worker.exe"


class StubProcessController:
    def __init__(self, groups=None):
        self.groups = dict(groups or {})
        self.polled_paths = []
        self.killed = []

    def poll(self, processes):
        self.polled_paths.append([proc.path for proc in processes])
        return dict(self.groups)

    def kill(self, pid, label):
        self.killed.append((pid, label))
        return ActionResult(label, "kill", True, f"killed PID {pid}")

    def list_running_processes(self):
        return []


def make_window_with_process(qtbot, tmp_path, instances):
    from ui.main_window import MainWindow

    app_config = make_app_config()
    app_config.processes = [ProcessConfig(path=_PROC_PATH, display_name="Sim Worker")]
    key = normalized_path(_PROC_PATH)
    process_controller = StubProcessController({key: list(instances)})

    window = MainWindow(
        app_config,
        StubController(),
        QtLogEmitter(),
        write_config_file(tmp_path),
        process_controller,
    )
    qtbot.addWidget(window)
    return window, process_controller, key


def _worker_instance(pid, create_time=0.0):
    return ProcessInfo(
        pid=pid, name="worker.exe", path=_PROC_PATH, create_time=create_time
    )


def test_a_poll_fills_the_process_table_from_the_tracked_sources(qtbot, tmp_path):
    """Pins the whole wiring: without the process controller and tracked() being
    handed to the poll worker, every source would read Not exist forever."""
    window, process_controller, _ = make_window_with_process(
        qtbot, tmp_path, [_worker_instance(4812)]
    )

    # Waited on the status, not the row count: a source with nothing running
    # already renders one placeholder row, so rowCount() is 1 before the poll
    # has landed and would make this no wait at all.
    qtbot.waitUntil(
        lambda: window.process_panel.table.item(0, _PROCESS_STATUS_COL).text() == "Running",
        timeout=2000,
    )

    assert process_controller.polled_paths[0] == [_PROC_PATH]
    assert window.process_panel.table.item(0, _PROCESS_STATUS_COL).text() == "Running"


def test_process_table_is_left_alone_when_the_scan_failed(qtbot, tmp_path):
    window, _, _ = make_window_with_process(qtbot, tmp_path, [_worker_instance(4812)])
    # Waited on the status, not the row count: a source with nothing running
    # already renders one placeholder row, so rowCount() is 1 before the poll
    # has landed and would make this no wait at all.
    qtbot.waitUntil(
        lambda: window.process_panel.table.item(0, _PROCESS_STATUS_COL).text() == "Running",
        timeout=2000,
    )

    window._on_poll_finished(window._action_epoch, PollResult(services={}, processes=None))

    # A failed scan is not an answer: the row keeps what the last real poll said
    # rather than reporting the source gone.
    assert window.process_panel.table.item(0, _PROCESS_STATUS_COL).text() == "Running"


def test_a_superseded_poll_does_not_repaint_the_process_table(qtbot, tmp_path):
    """This is the poll that read the machine before a kill landed. Applying it
    would put the killed row back as Running."""
    window, _, key = make_window_with_process(qtbot, tmp_path, [_worker_instance(4812)])
    # Waited on the status, not the row count: a source with nothing running
    # already renders one placeholder row, so rowCount() is 1 before the poll
    # has landed and would make this no wait at all.
    qtbot.waitUntil(
        lambda: window.process_panel.table.item(0, _PROCESS_STATUS_COL).text() == "Running",
        timeout=2000,
    )

    stale_epoch = window._action_epoch
    window._action_epoch += 1
    window._on_poll_finished(stale_epoch, PollResult(services={}, processes={key: []}))

    assert window.process_panel.table.item(0, _PROCESS_STATUS_COL).text() == "Running"


def test_closing_drains_the_panels_kill_threads(qtbot, tmp_path):
    """Asserted as a call rather than by racing a real kill: the failure it
    prevents is Qt aborting the process on a QThread destroyed while running,
    which nothing inside that process is left to assert on."""
    from PySide6.QtGui import QCloseEvent

    window, _, _ = make_window_with_process(qtbot, tmp_path, [_worker_instance(4812)])
    waited = []
    window.process_panel.wait_for_workers = lambda ms: waited.append(ms)

    window.closeEvent(QCloseEvent())

    assert waited and waited[0] > 0


def test_a_panel_change_bumps_the_epoch(qtbot, tmp_path):
    """An add, a removal or a kill makes every poll already in flight stale."""
    window, _, _ = make_window_with_process(qtbot, tmp_path, [_worker_instance(4812)])
    before = window._action_epoch

    window.process_panel.changed.emit()

    assert window._action_epoch == before + 1


def test_tables_splitter_sizes_are_saved_on_close(qtbot, tmp_path, monkeypatch):
    """QSplitter rescales requested sizes to the height it actually has, so the
    fixed values are read back through a patched sizes() rather than via
    setSizes(), the same way the outer splitter's persistence tests do."""
    from ui.main_window import MainWindow

    window = MainWindow(
        make_app_config(), StubController(), QtLogEmitter(), write_config_file(tmp_path)
    )
    qtbot.addWidget(window)
    monkeypatch.setattr(window.tables_splitter, "sizes", lambda: [320, 180])

    fields = window._changed_layout_fields()

    assert fields["main_window"]["tables_splitter_sizes"] == [320, 180]


def test_unchanged_tables_splitter_is_not_written(qtbot, tmp_path):
    from ui.main_window import MainWindow

    window = MainWindow(
        make_app_config(), StubController(), QtLogEmitter(), write_config_file(tmp_path)
    )
    qtbot.addWidget(window)
    sizes = list(window.tables_splitter.sizes())
    window._app_config.main_window.tables_splitter_sizes = sizes

    assert "tables_splitter_sizes" not in window._changed_layout_fields().get("main_window", {})


def test_service_bulk_run_leaves_process_controls_enabled(qtbot):
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    window.services_panel._set_bulk_buttons_enabled(False)

    assert window.process_panel.add_process_button.isEnabled() is True


def test_the_services_section_is_captioned_above_its_table(qtbot, tmp_path):
    from PySide6.QtWidgets import QLabel

    window, _, _ = make_window_with_process(qtbot, tmp_path, [])

    services_pane = window.tables_splitter.widget(0)
    heading = services_pane.findChild(QLabel, "section_heading")
    assert heading.text() == "Services"
    layout = services_pane.layout()
    assert layout.indexOf(heading) < layout.indexOf(window.services_panel.table)


def test_the_handle_between_the_tables_is_wide_enough_to_carry_a_rule(qtbot, tmp_path):
    """Qt's default handle is a few pixels of empty space, which reads as padding
    inside one table rather than as the boundary between two."""
    from ui.main_window import _TABLES_RULE_GAP

    window, _, _ = make_window_with_process(qtbot, tmp_path, [])

    assert window.tables_splitter.handleWidth() == _TABLES_RULE_GAP
    # Margin, border and interior stack, so the band the user can grab is taller
    # than the handle width asked for.
    assert window.tables_splitter.handle(1).height() > _TABLES_RULE_GAP
    assert "QSplitter::handle:vertical" in window.tables_splitter.styleSheet()


def test_the_log_pane_is_separated_and_captioned_like_the_tables(qtbot, tmp_path):
    """The gap above the log must read as a boundary between sections, not as
    the bottom half of the process list -- so it gets the same rule and its own
    caption, not just empty space."""
    from ui.main_window import _TABLES_RULE_GAP

    window, _, _ = make_window_with_process(qtbot, tmp_path, [])

    assert window.splitter.handleWidth() == _TABLES_RULE_GAP
    # Width is empty space; the stylesheet paints the actual line.
    assert "QSplitter::handle:vertical" in window.splitter.styleSheet()
    log_layout = window.splitter.widget(1).layout()
    heading = log_layout.itemAt(0).widget()
    assert heading.text() == "Log"
    # The same caption widget the tables use, weight and all.
    assert heading.objectName() == "section_heading"


def test_the_rule_is_a_colour_the_theme_can_see(qtbot, tmp_path):
    """Pinned greys are the failure mode here: the same line that separates the
    tables in a light theme is invisible in a dark one."""
    from PySide6.QtGui import QColor, QPalette
    from ui.main_window import _splitter_style

    light = QPalette()
    light.setColor(QPalette.ColorRole.Base, QColor("white"))
    light.setColor(QPalette.ColorRole.Text, QColor("black"))
    dark = QPalette()
    dark.setColor(QPalette.ColorRole.Base, QColor("black"))
    dark.setColor(QPalette.ColorRole.Text, QColor("white"))

    assert _splitter_style(light) != _splitter_style(dark)


def test_the_walk_steps_over_the_buttons_an_expanded_group_hides(qtbot, tmp_path):
    """Continuation rows hide their source buttons without disabling them. A
    walk that filtered on enabled alone would take them as stops, and setFocus()
    on a hidden widget does nothing -- so Tab moved the index, focus stayed put,
    and the next Tab recomputed the same dead index. The walk stalled for good
    on the first expanded group."""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    window, _, key = make_window_with_process(
        qtbot, tmp_path, [_worker_instance(1, 1.0), _worker_instance(2, 2.0)]
    )
    window.show()
    qtbot.waitExposed(window)
    qtbot.waitUntil(
        lambda: len(window.process_panel._groups.get(key, [])) >= 2, timeout=2000
    )

    window.process_panel._on_toggle_group_clicked(key)
    QApplication.processEvents()
    # Forced rather than waited for, so this pins the filter itself and not
    # whichever event happens to retake the snapshot first.
    window._refresh_tab_stops()

    # The hidden source buttons of the continuation row are not stops.
    assert [w for w in window._tab_stops if w.isHidden()] == []

    # And the walk actually moves: from every stop, Tab lands somewhere else.
    stops = list(window._tab_stops)
    for stop in stops:
        stop.setFocus()
        QApplication.processEvents()
        QTest.keyClick(QApplication.focusWidget(), Qt.Key_Tab)
        QApplication.processEvents()
        assert QApplication.focusWidget() is not stop


def test_the_snapshot_is_taken_before_the_window_is_shown(qtbot, tmp_path):
    """isVisible() is False for every widget until the window is shown, and the
    first snapshot is taken at the end of _build_ui(). Filtering on it there
    would leave the walk empty; isHidden() is the predicate that separates
    "deliberately hidden" from "not on screen yet"."""
    window, _, _ = make_window_with_process(qtbot, tmp_path, [])

    assert not window.isVisible()
    assert window._tab_stops
    assert window.services_panel.stop_all_button in window._tab_stops


def test_a_pruned_walk_returns_the_stops_it_kept(qtbot, tmp_path):
    """_live_stops() built its filtered list and then returned the unfiltered
    field, so the pruning it advertised never reached the caller."""
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication, QPushButton

    window, _, _ = make_window_with_process(qtbot, tmp_path, [])
    window.show()
    qtbot.waitExposed(window)

    victim = QPushButton()
    window._tab_stops.insert(0, victim)
    victim.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    stops = window._live_stops()
    assert victim not in stops
    assert all(not w.isHidden() and w.isEnabled() for w in stops)
    QApplication.processEvents()


def test_unfolding_a_group_lays_the_new_rows_into_the_walk(qtbot, tmp_path):
    """Expanding is pure view state and deliberately emits no `changed`, so
    nothing else retakes the snapshot -- the new rows' buttons would sit outside
    the walk until the next poll happened to land."""
    from PySide6.QtWidgets import QApplication

    window, _, key = make_window_with_process(
        qtbot, tmp_path, [_worker_instance(1, 1.0), _worker_instance(2, 2.0)]
    )
    window.show()
    qtbot.waitExposed(window)
    qtbot.waitUntil(
        lambda: len(window.process_panel._groups.get(key, [])) >= 2, timeout=2000
    )

    before = len(window._tab_stops)
    window.process_panel._on_toggle_group_clicked(key)
    QApplication.processEvents()

    # The continuation row contributes its kill button straight away.
    assert len(window._tab_stops) > before


def test_a_lone_service_is_counted_in_the_singular_everywhere(qtbot, monkeypatch, caplog):
    """The dialog picked its noun off the total and the log line hardcoded the
    plural, so a one-service list was confirmed as "1 service" and then written
    down as "1 services"."""
    import logging

    from PySide6.QtWidgets import QMessageBox

    from ui.main_window import MainWindow

    asked = {}

    def remember_text(parent, title, text, *args, **kwargs):
        asked["text"] = text
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", staticmethod(remember_text))

    controller = StubController()
    window = MainWindow(make_app_config([("Spooler", "Print Spooler")]), controller, QtLogEmitter())
    qtbot.addWidget(window)
    poll_statuses(window.services_panel, {"Spooler": ServiceStatus.RUNNING})

    with caplog.at_level(logging.INFO, logger="service_control"):
        window.services_panel.stop_all_button.click()
        qtbot.waitUntil(lambda: controller.stop_all_calls == [["Spooler"]], timeout=2000)

    assert asked["text"] == "This will stop 1 service. Continue?"
    assert "--- Stop All: 1 service ---" in [r.message for r in caplog.records]


# -- the compact window form --


def make_compact_window(qtbot, controller=None, config_path="config.json"):
    """A window switched to the compact form, the way a user gets there."""
    from ui.main_window import MainWindow

    window = MainWindow(
        make_app_config(), controller or StubController(), QtLogEmitter(), config_path
    )
    qtbot.addWidget(window)
    window.compact_button.click()
    return window


def land_poll(qtbot, window, statuses):
    """Feed one poll through the window's real landing path.

    The compact bulk icons mirror the real buttons' enabled state, and that
    mirror is synced when a poll lands -- so the tests must land polls the way
    the window does, not straight onto the panel."""
    window._on_poll_finished(
        window._action_epoch,
        PollResult(
            services={
                name: ServiceInfo(name, status, 1 if status is ServiceStatus.RUNNING else None)
                for name, status in statuses.items()
            },
            processes=None,
        ),
    )
    QApplication.processEvents()


def test_switching_to_compact_hides_everything_the_small_window_omits(qtbot, tmp_path):
    """The small window is both lists as lamps and buttons and nothing else:
    no Add Service / Add Process, no Refresh or its age readout, no log, no
    Clear/Close -- the title bar's X is the way out."""
    window, _, _ = make_window_with_process(qtbot, tmp_path, [_worker_instance(4812)])
    qtbot.waitUntil(
        lambda: window.process_panel.table.item(0, _PROCESS_STATUS_COL).text() == "Running",
        timeout=2000,
    )

    window.compact_button.click()

    assert window._form == "compact"
    for widget in (
        window.log_view,
        window.clear_log_button,
        window.close_button,
        window.compact_button,
        window.services_panel.add_service_button,
        window.services_panel.refresh_age_label,
        window.services_panel.refresh_button,
        window.services_panel.stop_all_button,
        window.services_panel.start_all_button,
        window.services_panel.restart_all_button,
        window.process_panel.add_process_button,
    ):
        assert not widget.isVisibleTo(window), widget.text()

    # The row-level things the small window leaves out: the trash buttons, the
    # folder button and the PID readouts.
    from ui.process_panel import _ACTIONS_COL as _P_ACTIONS_COL
    from ui.process_panel import _REMOVE_COL as _P_REMOVE_COL

    assert not remove_button(window, 0).isVisibleTo(window)
    reveal = window.process_panel.table.cellWidget(0, _P_ACTIONS_COL).findChild(
        object, "reveal_button"
    )
    process_remove = window.process_panel.table.cellWidget(0, _P_REMOVE_COL).findChild(
        object, "remove_button"
    )
    assert not reveal.isVisibleTo(window)
    assert not process_remove.isVisibleTo(window)
    assert not pid_label(window, 0).isVisibleTo(window)

    # What the small window is for: both lists, their lamps' rows, the bulk
    # icons and the way back.
    for widget in (
        window.services_panel.table,
        window.process_panel.table,
        window.stop_all_mirror_button,
        window.start_all_mirror_button,
        window.restart_all_mirror_button,
        window.full_view_button,
    ):
        assert widget.isVisibleTo(window)


def test_the_compact_window_is_fixed_at_its_size(qtbot):
    """Width is a constant; the height hugs the lists -- but both are the
    window's own, nothing the user can drag out from under it."""
    from PySide6.QtWidgets import QApplication

    from ui.main_window import _COMPACT_WIDTH

    window = make_compact_window(qtbot)

    assert (window.minimumWidth(), window.maximumWidth()) == (
        _COMPACT_WIDTH,
        _COMPACT_WIDTH,
    )
    assert window.minimumHeight() == window.maximumHeight()

    # Back out and the ceiling lifts with the form: the full window resizes.
    window.full_view_button.click()
    QApplication.processEvents()
    assert window.maximumHeight() > 60000
    assert window._form == "full"


def test_compact_service_rows_are_name_lamp_and_buttons(qtbot):
    """The lamp is the status: a disc painted in the status colour by the
    column's delegate, with the word it stands for on hover. The kill button
    keeps its cell even though the PID number itself is gone."""
    from ui.main_window import MainWindow
    from ui.services_panel import _STATUS_COLORS
    from ui.tables import LampDelegate

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    poll_statuses(window.services_panel, {
        "Spooler": ServiceStatus.RUNNING,
        "MyCustomSvc": ServiceStatus.STOPPED,
    })
    window.compact_button.click()

    panel = window.services_panel
    assert isinstance(
        panel.table.itemDelegateForColumn(_SERVICE_STATUS_COL), LampDelegate
    )

    running = panel.table.item(0, _SERVICE_STATUS_COL)
    stopped = panel.table.item(1, _SERVICE_STATUS_COL)
    # No words are left in the cells for the delegate to draw over.
    assert running.text() == ""
    assert stopped.text() == ""
    assert running.foreground().color() == _STATUS_COLORS[ServiceStatus.RUNNING]
    assert stopped.foreground().color() == _STATUS_COLORS[ServiceStatus.STOPPED]
    assert running.toolTip() == "Running"
    assert stopped.toolTip() == "Stopped"

    # The kill button follows the PID even with the number hidden: live on the
    # running row, dead on the stopped one.
    assert kill_button(window, 0).isEnabled()
    assert not kill_button(window, 1).isEnabled()


def test_switching_back_restores_the_status_words(qtbot):
    """The word comes back and the lamp's hover text does not: nothing about
    the cell may still be describing a lamp once the word is on it. Alignment
    is left to Qt -- the lamp is painted at the delegate's own centre and never
    touches the item's, so there is nothing to undo."""
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    poll_statuses(window.services_panel, {"Spooler": ServiceStatus.RUNNING})
    window.compact_button.click()
    window.full_view_button.click()

    item = window.services_panel.table.item(0, _SERVICE_STATUS_COL)
    assert item.text() == "Running"
    assert item.toolTip() == ""


def test_switching_back_before_the_first_poll_leaves_no_lamp_tooltip(qtbot):
    """The unknown-lamp's tooltip is the compact form's, not the cell's. A
    session that opens compact and switches up before any reading has landed
    leaves the status cell blank -- and hovering a blank cell must not answer
    with the word the lamp stood for."""
    from ui.main_window import MainWindow

    app_config = make_app_config()
    app_config.main_window.form = "compact"
    window = MainWindow(app_config, StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    item = window.services_panel.table.item(0, _SERVICE_STATUS_COL)
    assert item.toolTip() == "Unknown"

    window.full_view_button.click()

    assert item.text() == ""
    assert item.toolTip() == ""


def test_switching_back_restores_the_geometry_it_left(qtbot):
    """The full form comes back the size and shape it left in: its own geometry
    is what the config preserves, so the trip down to compact must not bend it."""
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    window.resize(900, 650)
    window.show()
    qtbot.waitExposed(window)
    window.splitter.setSizes([400, 250])
    window.tables_splitter.setSizes([300, 150])
    outer_before = list(window.splitter.sizes())
    tables_before = list(window.tables_splitter.sizes())

    window.compact_button.click()
    window.full_view_button.click()

    assert (window.width(), window.height()) == (900, 650)
    assert list(window.splitter.sizes()) == outer_before
    assert list(window.tables_splitter.sizes()) == tables_before


def test_a_compact_session_hands_the_full_form_its_saved_proportions(qtbot):
    """Switching up out of a session that *opened* compact must land on the
    saved layout, not the default ratios.

    The capture the trip back reads from is taken as the compact form is
    entered -- and at startup that happens before the window is laid out, where
    both splitters report zeroes and there is nothing to capture. The config's
    own sizes have to be standing there already, so the full form arrives
    exactly as it would have if it had opened that way."""
    from ui.main_window import MainWindow

    def build(form):
        app_config = make_app_config()
        app_config.main_window.form = form
        # Proportions no default would land on, in both splitters.
        app_config.main_window.splitter_sizes = [700, 100]
        app_config.main_window.tables_splitter_sizes = [120, 560]
        window = MainWindow(app_config, StubController(), QtLogEmitter())
        qtbot.addWidget(window)
        window.show()
        qtbot.waitExposed(window)
        return window

    opened_full = build("full")
    opened_compact = build("compact")
    opened_compact.full_view_button.click()

    assert opened_compact._form == "full"
    assert list(opened_compact.splitter.sizes()) == list(opened_full.splitter.sizes())
    assert list(opened_compact.tables_splitter.sizes()) == list(
        opened_full.tables_splitter.sizes()
    )


def test_bulk_icons_run_the_same_confirmed_actions(qtbot, monkeypatch):
    """The compact window's Stop All is the full form's Stop All: same
    confirmation, same guards, same call."""
    from ui.main_window import MainWindow

    confirm(monkeypatch)
    controller = StubController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    poll_statuses(window.services_panel, {
        "Spooler": ServiceStatus.RUNNING,
        "MyCustomSvc": ServiceStatus.STOPPED,
    })
    window.compact_button.click()

    window.stop_all_mirror_button.click()
    qtbot.waitUntil(lambda: bool(controller.stop_all_calls), timeout=2000)

    # Stop All skips the already-stopped service.
    assert controller.stop_all_calls == [["Spooler"]]


def test_a_declined_confirmation_from_a_mirror_does_nothing(qtbot, monkeypatch):
    confirm(monkeypatch, answer=False)
    controller = StubController()
    window = make_compact_window(qtbot, controller)

    window.start_all_mirror_button.click()
    QApplication.processEvents()

    assert controller.start_all_calls == []


def test_the_bulk_mirrors_grey_out_with_the_full_forms_buttons(qtbot):
    """The icons sit outside the panel that owns the greying rules, so they copy
    its state every time a poll lands: Start All has nothing to do over an
    all-running list, Stop All over an all-stopped one."""
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    land_poll(qtbot, window, {"Spooler": ServiceStatus.RUNNING, "MyCustomSvc": ServiceStatus.RUNNING})
    window.compact_button.click()

    assert not window.start_all_mirror_button.isEnabled()
    assert window.stop_all_mirror_button.isEnabled()
    assert window.restart_all_mirror_button.isEnabled()

    land_poll(qtbot, window, {"Spooler": ServiceStatus.STOPPED, "MyCustomSvc": ServiceStatus.STOPPED})

    assert not window.stop_all_mirror_button.isEnabled()
    assert window.start_all_mirror_button.isEnabled()


def test_switching_writes_the_form_choice_through_at_once(qtbot, tmp_path):
    """The choice survives a crash, so it is written the moment it switches --
    not parked until closeEvent like the rest of the layout."""
    import json

    from ui.main_window import MainWindow

    config_path = write_config_file(tmp_path)
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(window)

    window.compact_button.click()
    saved = json.loads(open(config_path, encoding="utf-8").read())
    assert saved["main_window"]["form"] == "compact"

    window.full_view_button.click()
    saved = json.loads(open(config_path, encoding="utf-8").read())
    assert saved["main_window"]["form"] == "full"


def test_a_session_saved_as_compact_reopens_compact(qtbot):
    from ui.main_window import MainWindow, _COMPACT_WIDTH

    app_config = make_app_config()
    app_config.main_window.form = "compact"
    window = MainWindow(app_config, StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    assert window._form == "compact"
    assert not window.log_view.isVisibleTo(window)
    assert (window.minimumWidth(), window.maximumWidth()) == (
        _COMPACT_WIDTH,
        _COMPACT_WIDTH,
    )
    assert window.minimumHeight() == window.maximumHeight()


def test_maximized_waits_for_the_full_form_to_come_back(qtbot):
    """The stored maximized flag belongs to the full form; the compact window is
    fixed-size and opens un-maximized, but honours the flag on the way back."""
    from ui.main_window import MainWindow

    app_config = make_app_config()
    app_config.main_window.form = "compact"
    app_config.main_window.maximized = True
    window = MainWindow(app_config, StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    assert not window.isMaximized()

    window.show()
    qtbot.waitExposed(window)
    window.full_view_button.click()
    qtbot.waitUntil(lambda: window.isMaximized(), timeout=2000)


def test_closing_in_compact_keeps_the_saved_full_form_geometry(qtbot, tmp_path):
    """The compact window's own size would clobber exactly what the close-time
    write exists to preserve, so a compact session writes nothing at close."""
    import json

    from ui.main_window import MainWindow

    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "kill_timeout_seconds": 30,
        "log_file": "unused.log",
        "main_window": {
            "width": 1100,
            "height": 750,
            "splitter_sizes": [500, 200],
        },
        "services": [{"name": name} for name in ("Spooler", "MyCustomSvc")],
    }))
    config_path = str(path)
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter(), config_path)
    qtbot.addWidget(window)

    window.compact_button.click()
    before = json.loads(open(config_path, encoding="utf-8").read())
    window.close()
    after = json.loads(open(config_path, encoding="utf-8").read())

    assert after["main_window"]["width"] == before["main_window"]["width"] == 1100
    assert after["main_window"]["height"] == before["main_window"]["height"] == 750
    assert after["main_window"]["splitter_sizes"] == [500, 200]
    assert after["main_window"]["form"] == "compact"


def test_a_waiting_lamp_flashes_until_its_action_settles(qtbot):
    """Mid-wait there is no countdown in the compact window: the lamp flashes
    between its target colour and a faded version of it, and settles to the
    plain colour of the state the action reached."""
    from ui.main_window import MainWindow
    from ui.services_panel import _STATUS_COLORS

    controller = WaitingController(seconds=30)
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    stop_button = window.services_panel.table.cellWidget(0, _ACTIONS_COL).findChild(
        object, "stop_button"
    )
    stop_button.click()
    qtbot.waitUntil(
        lambda: window.services_panel.table.item(0, _SERVICE_STATUS_COL).text().startswith(
            "Stopping…"
        ),
        timeout=5000,
    )

    window.compact_button.click()
    panel = window.services_panel
    item = panel.table.item(0, _SERVICE_STATUS_COL)
    assert item.text() == ""

    bright_then = item.foreground().color()
    panel.tick()  # the flash phase flips once a second, off the window's tick
    dimmed_now = item.foreground().color()

    bright, dim = sorted(
        (bright_then, dimmed_now), key=lambda color: color.alpha(), reverse=True
    )
    assert bright.alpha() == 255
    assert dim.alpha() < 255
    assert bright.rgb() == _STATUS_COLORS[ServiceStatus.STOP_PENDING].rgb()
    assert dim.rgb() == bright.rgb()
    assert item.toolTip().startswith("Stopping…")

    controller.finish.set()
    qtbot.waitUntil(lambda: not panel._action_deadlines, timeout=5000)
    settled = panel.table.item(0, _SERVICE_STATUS_COL)
    assert settled.text() == ""
    assert settled.foreground().color() == _STATUS_COLORS[ServiceStatus.STOPPED]
    assert settled.foreground().color().alpha() == 255


def test_compact_process_rows_keep_grouping_and_kill_only(qtbot, tmp_path):
    """Unfolding works exactly as in the full form; each instance row is name,
    lamp and kill, and nothing source-level shows."""
    from process_manager import ProcessStatus

    from ui.process_panel import _ACTIONS_COL as _P_ACTIONS_COL
    from ui.process_panel import _PID_COL as _P_PID_COL
    from ui.process_panel import _STATUS_COL as _P_STATUS_COL
    from ui.process_panel import _STATUS_COLORS as _PROCESS_COLORS
    from ui.tables import LampDelegate

    window, _, key = make_window_with_process(
        qtbot, tmp_path, [_worker_instance(4812), _worker_instance(4813, create_time=1.0)]
    )
    qtbot.waitUntil(
        lambda: window.process_panel.table.item(0, _P_STATUS_COL).text() == "Running",
        timeout=2000,
    )

    window.process_panel._on_toggle_group_clicked(key)  # unfold to both instances
    window.compact_button.click()
    panel = window.process_panel
    assert isinstance(panel.table.itemDelegateForColumn(_P_STATUS_COL), LampDelegate)

    assert panel.table.rowCount() == 2
    for row in range(2):
        item = panel.table.item(row, _P_STATUS_COL)
        assert item.text() == ""
        assert item.foreground().color() == _PROCESS_COLORS[ProcessStatus.RUNNING]
        kill = panel.table.cellWidget(row, _P_PID_COL).findChild(object, "kill_button")
        assert kill.isVisibleTo(window) and kill.isEnabled()

    reveal = panel.table.cellWidget(0, _P_ACTIONS_COL).findChild(object, "reveal_button")
    assert not reveal.isVisibleTo(window)

    # Folding again still folds, one row back.
    panel._on_toggle_group_clicked(key)
    assert panel.table.rowCount() == 1


def test_the_walk_in_compact_runs_rows_mirrors_full_view(qtbot):
    """The compact ring skips everything hidden outright -- including the whole
    stacked-away full form's controls, which are not hidden individually but by
    their page."""
    from ui.main_window import MainWindow
    from ui.services_panel import _ACTIONS_COL as _S_ACTIONS_COL

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    window.compact_button.click()

    panel = window.services_panel

    # Two service rows, each contributing stop, start and restart -- kill stays
    # disabled until a poll reports a PID, and the trash is compact-hidden.
    expected = [
        button
        for row in range(panel.table.rowCount())
        for button in (
            panel.table.cellWidget(row, _S_ACTIONS_COL).findChild(object, "stop_button"),
            panel.table.cellWidget(row, _S_ACTIONS_COL).findChild(object, "start_button"),
            panel.table.cellWidget(row, _S_ACTIONS_COL).findChild(object, "restart_button"),
        )
    ]
    expected += [
        window.stop_all_mirror_button,
        window.start_all_mirror_button,
        window.restart_all_mirror_button,
        window.full_view_button,
    ]

    assert window._tab_stops == expected
    for gone in (
        window.services_panel.add_service_button,
        window.services_panel.refresh_button,
        window.clear_log_button,
        window.close_button,
        window.compact_button,
        window.process_panel.add_process_button,
    ):
        assert gone not in window._tab_stops


def test_the_full_form_keeps_air_between_controls_and_border(qtbot):
    """The central layout's default margins are the frame of air between the
    controls and the window edge; zeroing them left the bottom row touching the
    border, which read as a window losing its skin."""
    from PySide6.QtCore import QPoint

    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)

    corner = window.close_button.mapTo(window, QPoint(0, 0))
    assert corner.x() + window.close_button.width() <= window.width() - 2
    assert corner.y() + window.close_button.height() <= window.height() - 2


def test_compact_lamps_are_painted_discs_of_a_fixed_size(qtbot):
    """The lamp is drawn, not typed: a disc whose diameter is its own constant,
    so it can be seen without a giant glyph -- and a giant glyph's row height --
    dragging the whole list taller. Words come back with the full form."""
    from ui.main_window import MainWindow
    from ui.services_panel import _STATUS_COLORS
    from ui.tables import LAMP_DOT_SIZE, LampDelegate

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    poll_statuses(window.services_panel, {"Spooler": ServiceStatus.RUNNING})
    window.compact_button.click()
    window.show()
    qtbot.waitExposed(window)

    assert isinstance(
        window.services_panel.table.itemDelegateForColumn(_SERVICE_STATUS_COL),
        LampDelegate,
    )
    image = render_table(window)
    colors = cell_colors(window, image, 0, _SERVICE_STATUS_COL)
    plain = background_color(colors)

    # The lamp is the only thing on the cell, no wider than its constant: the
    # disc's anti-aliased rim blends towards the background, so the run is
    # counted rather than matched colour-for-colour -- but the pure centre must
    # be there.
    lit = [c for c in colors if c != plain]
    assert lit, "no lamp painted in the status cell"
    assert _STATUS_COLORS[ServiceStatus.RUNNING].name() in lit
    assert len(lit) <= LAMP_DOT_SIZE + 2

    window.full_view_button.click()
    item = window.services_panel.table.item(0, _SERVICE_STATUS_COL)
    assert item.text() == "Running"
    delegate = window.services_panel.table.itemDelegateForColumn(_SERVICE_STATUS_COL)
    assert not isinstance(delegate, LampDelegate)


def test_a_lamp_is_painted_on_its_cell_not_instead_of_it(qtbot):
    """The disc goes on top of the cell's own background, not in place of it.

    These tables tint an item under the pointer (`QTableWidget::item:hover`),
    and a status cell that drew the disc alone would stay flat while every
    other cell in its row lit up. Proven through the background brush the cell
    is handed, which is the same paint the tint arrives as."""
    from PySide6.QtCore import QRect, Qt
    from PySide6.QtGui import QBrush, QColor, QImage, QPainter
    from PySide6.QtWidgets import QStyle, QStyleOptionViewItem

    from ui.services_panel import _STATUS_COLORS
    from ui.tables import LAMP_COLUMN_WIDTH

    window = make_compact_window(qtbot)
    poll_statuses(window.services_panel, {"Spooler": ServiceStatus.RUNNING})
    table = window.services_panel.table
    delegate = table.itemDelegateForColumn(_SERVICE_STATUS_COL)

    # A colour no lamp and no palette uses, handed to the cell the way a tint
    # arrives: so whichever pixel carries it can only have come from the cell's
    # own background being drawn.
    table.item(0, _SERVICE_STATUS_COL).setBackground(QBrush(QColor("#123456")))

    height = table.rowHeight(0)
    image = QImage(LAMP_COLUMN_WIDTH, height, QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.white)
    option = QStyleOptionViewItem()
    option.rect = QRect(0, 0, LAMP_COLUMN_WIDTH, height)
    option.state = QStyle.StateFlag.State_Enabled
    option.palette = table.palette()
    painter = QPainter(image)
    delegate.paint(painter, option, table.model().index(0, _SERVICE_STATUS_COL))
    painter.end()

    # The corner is well clear of a disc centred in the cell.
    assert image.pixelColor(0, 0).name() == "#123456"
    # ...and the lamp is still the thing in the middle of it.
    centre = image.pixelColor(LAMP_COLUMN_WIDTH // 2, height // 2)
    assert centre.name() == _STATUS_COLORS[ServiceStatus.RUNNING].name()


def test_the_compact_lists_carry_no_captions_at_all(qtbot):
    """Two lists, one above the other, name themselves: in the compact window
    neither panel shows its caption -- and the compact page adds none of its
    own, which once made every list appear twice-named. The captions are back
    the moment the full form is."""
    from PySide6.QtWidgets import QLabel

    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    window.compact_button.click()

    for label in window.compact_page.findChildren(QLabel):
        if label.objectName() == "section_heading":
            assert not label.isVisibleTo(window), label.text()

    window.full_view_button.click()
    assert window.services_panel.caption.isVisibleTo(window)
    assert window.process_panel.caption.isVisibleTo(window)


def test_the_compact_window_hugs_its_lists(qtbot, tmp_path):
    """No constant height with dead space under short lists: collapsed content
    sets the height, an unfolded group grows it, folding it back returns it.

    The fit lands on the next pass of the event loop -- a synchronous read
    would catch layouts reporting cached minima -- so each step waits until
    the height it expects has actually arrived."""
    window, _, key = make_window_with_process(
        qtbot, tmp_path, [_worker_instance(4812), _worker_instance(4813, create_time=1.0)]
    )
    qtbot.waitUntil(
        lambda: window.process_panel.table.item(0, _PROCESS_STATUS_COL).text() == "Running",
        timeout=2000,
    )
    window.show()
    qtbot.waitExposed(window)

    window.compact_button.click()
    QApplication.processEvents()
    hugged = window.height()

    window.process_panel._on_toggle_group_clicked(key)
    qtbot.waitUntil(lambda: window.height() > hugged, timeout=2000)

    window.process_panel._on_toggle_group_clicked(key)
    qtbot.waitUntil(lambda: window.height() == hugged, timeout=2000)


def test_the_compact_height_stops_at_the_configured_row_caps(qtbot):
    """compact_max_services / compact_max_processes bound how much collapsed
    content shapes the window. Past them the list scrolls instead of the window
    growing into a second full form; every row is still in it."""
    from ui.main_window import MainWindow

    app_config = make_app_config(
        services=[(f"Svc{i}", f"Service {i}") for i in range(6)]
    )
    app_config.main_window.compact_max_services = 2
    app_config.main_window.compact_max_processes = 3
    window = MainWindow(app_config, StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)

    window.compact_button.click()
    QApplication.processEvents()

    table = window.services_panel.table
    assert table.rowCount() == 6
    assert table.minimumHeight() == 2 * table.rowHeight(0) + 2 * table.frameWidth()
    assert table.minimumHeight() == table.maximumHeight()
