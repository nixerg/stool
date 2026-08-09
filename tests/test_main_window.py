import os
import threading

import pytest

QT_AVAILABLE = True
try:
    from PySide6.QtWidgets import QApplication, QHeaderView, QMessageBox
except Exception:
    QT_AVAILABLE = False

from config import AppConfig, ServiceConfig
from service_manager import ServiceInfo, ServiceStatus
from controller import ActionResult
from logger import QtLogEmitter


@pytest.fixture(autouse=True)
def _qapp():
    if not QT_AVAILABLE:
        pytest.skip("PySide6 not importable in this environment")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    yield app


class StubController:
    def __init__(self):
        self.poll_result = {}
        self.stop_calls = []
        self.stop_all_calls = []

    def poll_all(self, services):
        return dict(self.poll_result)

    def stop_service(self, svc):
        self.stop_calls.append(svc.name)
        return ActionResult(svc.name, "stop", True, "stopped")

    def start_service(self, svc):
        return ActionResult(svc.name, "start", True, "started")

    def restart_service(self, svc):
        return ActionResult(svc.name, "restart", True, "started")

    def stop_all(self, services):
        self.stop_all_calls.append([s.name for s in services])
        return [ActionResult(s.name, "stop", True, "stopped") for s in services]

    def start_all(self, services):
        return [ActionResult(s.name, "start", True, "started") for s in services]

    def restart_all(self, services):
        return [ActionResult(s.name, "restart", True, "started") for s in services]


def make_app_config():
    return AppConfig(
        kill_timeout_seconds=30,
        poll_interval_seconds=2,
        log_file="unused.log",
        services=[
            ServiceConfig(name="Spooler", display_name="Print Spooler"),
            ServiceConfig(name="MyCustomSvc", display_name="My Custom Service"),
        ],
    )


def test_table_populated_from_config(qtbot):
    from ui.main_window import MainWindow

    app_config = make_app_config()
    window = MainWindow(app_config, StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    assert window.table.rowCount() == 2
    assert window.table.item(0, 0).text() == "Print Spooler"
    assert window.table.item(1, 0).text() == "My Custom Service"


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

    window.refresh_button.click()
    qtbot.waitUntil(lambda: window.table.item(0, 1).text() == "4210", timeout=2000)

    assert window.table.item(0, 2).text() == "Running"
    assert window.table.item(1, 1).text() == "—"
    assert window.table.item(1, 2).text() == "Stopped"


def test_log_emitter_appends_to_log_view(qtbot):
    from ui.main_window import MainWindow

    app_config = make_app_config()
    emitter = QtLogEmitter()
    window = MainWindow(app_config, StubController(), emitter)
    qtbot.addWidget(window)

    emitter.log_emitted.emit("12:00:00  Spooler: stop requested")

    assert "Spooler: stop requested" in window.log_view.toPlainText()


def test_row_stop_button_calls_controller_and_refreshes(qtbot):
    from ui.main_window import MainWindow

    app_config = make_app_config()
    controller = StubController()
    window = MainWindow(app_config, controller, QtLogEmitter())
    qtbot.addWidget(window)

    stop_button = window.table.cellWidget(0, 3).findChild(object, "stop_button")
    stop_button.click()

    qtbot.waitUntil(lambda: controller.stop_calls == ["Spooler"], timeout=2000)


def test_stop_all_button_shows_confirmation_and_calls_controller(qtbot, monkeypatch):
    from ui.main_window import MainWindow

    app_config = make_app_config()
    controller = StubController()
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    window = MainWindow(app_config, controller, QtLogEmitter())
    qtbot.addWidget(window)

    window.stop_all_button.click()

    qtbot.waitUntil(lambda: controller.stop_all_calls == [["Spooler", "MyCustomSvc"]], timeout=2000)


def test_stop_all_button_cancelled_does_not_call_controller(qtbot, monkeypatch):
    from ui.main_window import MainWindow

    app_config = make_app_config()
    controller = StubController()
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.No))
    window = MainWindow(app_config, controller, QtLogEmitter())
    qtbot.addWidget(window)

    window.stop_all_button.click()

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

    window.refresh_button.click()
    qtbot.waitUntil(lambda: window.table.item(1, 2).text() == "Not Installed", timeout=2000)

    actions_widget = window.table.cellWidget(1, 3)
    for object_name in ("stop_button", "start_button", "restart_button"):
        button = actions_widget.findChild(object, object_name)
        assert button.isEnabled() is False


def test_row_action_disables_bulk_buttons_until_it_finishes(qtbot):
    """Row actions and bulk actions must be mutually exclusive in both directions,
    otherwise two workers can drive the same service concurrently."""
    from ui.main_window import MainWindow

    release = threading.Event()

    class BlockingController(StubController):
        def stop_service(self, svc):
            release.wait(5)
            return super().stop_service(svc)

    controller = BlockingController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    stop_button = window.table.cellWidget(0, 3).findChild(object, "stop_button")
    stop_button.click()

    assert window.stop_all_button.isEnabled() is False
    assert window.start_all_button.isEnabled() is False
    assert window.restart_all_button.isEnabled() is False

    release.set()

    qtbot.waitUntil(lambda: window.stop_all_button.isEnabled(), timeout=5000)
    assert window.start_all_button.isEnabled() is True
    assert window.restart_all_button.isEnabled() is True


def test_bulk_buttons_stay_disabled_while_another_row_action_is_in_flight(qtbot):
    from ui.main_window import MainWindow

    release = threading.Event()

    class BlockingController(StubController):
        def stop_service(self, svc):
            if svc.name == "MyCustomSvc":
                release.wait(5)
            return super().stop_service(svc)

    controller = BlockingController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    window.table.cellWidget(1, 3).findChild(object, "stop_button").click()
    window.table.cellWidget(0, 3).findChild(object, "stop_button").click()

    # Row 0 finishes immediately, but row 1 is still running: bulk stays disabled.
    qtbot.waitUntil(lambda: "Spooler" not in window._busy_services, timeout=5000)
    assert window.stop_all_button.isEnabled() is False

    release.set()
    qtbot.waitUntil(lambda: window.stop_all_button.isEnabled(), timeout=5000)


def test_close_event_does_not_crash_with_workers_running(qtbot):
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)
    window.show()

    window.table.cellWidget(0, 3).findChild(object, "stop_button").click()
    window.close()

    assert window.isVisible() is False


def test_actions_column_resizes_to_contents(qtbot):
    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    assert window.table.horizontalHeader().sectionResizeMode(3) == QHeaderView.ResizeMode.ResizeToContents


def test_status_column_color_matches_status(qtbot):
    from ui.main_window import MainWindow
    from ui.main_window import _STATUS_COLORS

    app_config = make_app_config()
    controller = StubController()
    controller.poll_result = {
        "Spooler": ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210),
        "MyCustomSvc": ServiceInfo("MyCustomSvc", ServiceStatus.STOPPED, None),
    }
    window = MainWindow(app_config, controller, QtLogEmitter())
    qtbot.addWidget(window)

    window.refresh_button.click()
    qtbot.waitUntil(lambda: window.table.item(0, 2).text() == "Running", timeout=2000)

    running_color = window.table.item(0, 2).foreground().color()
    stopped_color = window.table.item(1, 2).foreground().color()

    assert running_color == _STATUS_COLORS[ServiceStatus.RUNNING]
    assert stopped_color == _STATUS_COLORS[ServiceStatus.STOPPED]
