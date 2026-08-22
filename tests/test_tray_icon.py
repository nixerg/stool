
import pytest

QT_AVAILABLE = True
try:
    from PySide6.QtWidgets import QApplication, QMessageBox, QSystemTrayIcon
except Exception:
    QT_AVAILABLE = False

from config import AppConfig, ServiceConfig
from controller import ActionResult
from logger import QtLogEmitter
from ui.tray_icon import ServicesTrayIcon


@pytest.fixture(autouse=True)
def _qapp():
    if not QT_AVAILABLE:
        pytest.skip("PySide6 not importable in this environment")
    app = QApplication.instance() or QApplication([])
    yield app


class StubController:
    def __init__(self):
        self.start_all_calls = []
        self.stop_all_calls = []

    def poll_all(self, services):
        return {}

    def start_all(self, services, wait=None):
        self.start_all_calls.append([s.name for s in services])
        return [ActionResult(s.name, "start", True, "started") for s in services]

    def stop_all(self, services, wait=None):
        self.stop_all_calls.append([s.name for s in services])
        return [ActionResult(s.name, "stop", True, "stopped") for s in services]


def make_window(qtbot, tmp_path):
    from ui.main_window import MainWindow

    config_path = tmp_path / "config.json"
    config_path.write_text("{}")
    app_config = AppConfig(
        kill_timeout_seconds=30,
        log_file=str(tmp_path / "log"),
        services=[ServiceConfig(name="Spooler", display_name="Print Spooler")],
    )
    window = MainWindow(app_config, StubController(), QtLogEmitter(), str(config_path))
    qtbot.addWidget(window)
    return window


def menu_action(tray, label):
    matches = [a for a in tray.contextMenu().actions() if a.text() == label]
    assert matches, label
    return matches[0]


def test_tray_menu_carries_show_bulk_and_exit(qtbot, tmp_path):
    window = make_window(qtbot, tmp_path)
    tray = ServicesTrayIcon(window)

    labels = [a.text() for a in tray.contextMenu().actions()]
    assert "Show Windows Services Control" in labels
    assert "Start All" in labels
    assert "Stop All" in labels
    assert "Exit" in labels


def test_tray_start_all_runs_the_panel_action_after_confirmation(qtbot, tmp_path, monkeypatch):
    """The tray entry is as easy to hit by accident as it is convenient, so it
    goes through the same confirmation the buttons use."""
    window = make_window(qtbot, tmp_path)
    tray = ServicesTrayIcon(window)
    monkeypatch.setattr(
        QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    )

    menu_action(tray, "Start All").trigger()
    qtbot.waitUntil(lambda: bool(window._controller.start_all_calls), timeout=2000)

    assert window._controller.start_all_calls == [["Spooler"]]


def test_left_click_brings_the_window_back(qtbot, tmp_path):
    window = make_window(qtbot, tmp_path)
    window.hide()
    tray = ServicesTrayIcon(window)

    tray._on_activated(QSystemTrayIcon.ActivationReason.Trigger)

    assert window.isVisible() is True


def test_exit_closes_the_window(qtbot, tmp_path):
    window = make_window(qtbot, tmp_path)
    window.show()
    tray = ServicesTrayIcon(window)

    menu_action(tray, "Exit").trigger()

    assert window.isVisible() is False
