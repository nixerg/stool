
import pytest

QT_AVAILABLE = True
try:
    from PySide6.QtGui import QColor, QPalette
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


def _record_confirmations(monkeypatch, answer=None):
    """Confirm every prompt, and record that it was asked. A guard that refuses
    the action never gets as far as asking, so the record is what separates
    'refused' from 'ran anyway'."""
    asked = []
    answer = answer if answer is not None else QMessageBox.StandardButton.Yes

    def question(*args, **kwargs):
        asked.append(args[2] if len(args) > 2 else "")
        return answer

    monkeypatch.setattr(QMessageBox, "question", staticmethod(question))
    return asked


def test_tray_bulk_is_refused_while_a_row_action_is_in_flight(qtbot, tmp_path, monkeypatch):
    """Row and bulk actions are mutually exclusive, and the buttons enforce that
    by disabling themselves. A tray entry that ignored the same state would drive
    a service concurrently with the row action already running against it, and
    whichever finished first would clear the busy set out from under the other."""
    window = make_window(qtbot, tmp_path)
    tray = ServicesTrayIcon(window)
    asked = _record_confirmations(monkeypatch)
    window.services_panel._set_bulk_buttons_enabled(False)

    menu_action(tray, "Stop All").trigger()

    assert asked == []
    assert window._controller.stop_all_calls == []


def test_tray_bulk_is_refused_when_there_are_no_services(qtbot, tmp_path, monkeypatch):
    """An empty list has nothing to act on -- the buttons stay disabled for it,
    and 'This will stop 0 services' is not a question worth asking."""
    window = make_window(qtbot, tmp_path)
    window.services_panel._services = []
    window.services_panel._set_bulk_buttons_enabled(True)
    tray = ServicesTrayIcon(window)
    asked = _record_confirmations(monkeypatch)

    menu_action(tray, "Stop All").trigger()

    assert asked == []
    assert window._controller.stop_all_calls == []


def test_show_restores_a_minimized_window(qtbot, tmp_path):
    """A minimized window is still visible as far as Qt is concerned, so show()
    returns early and raise_/activateWindow leave it minimized -- exactly the
    buried-window case the tray icon exists to rescue."""
    window = make_window(qtbot, tmp_path)
    window.show()
    window.showMinimized()
    assert window.isMinimized() is True
    tray = ServicesTrayIcon(window)

    tray._on_activated(QSystemTrayIcon.ActivationReason.Trigger)

    assert window.isMinimized() is False
    assert window.isVisible() is True


def test_show_leaves_a_maximized_window_maximized(qtbot, tmp_path):
    """Un-minimizing must not un-maximize: the window remembers being maximized
    across a restart, and the tray must not quietly undo that."""
    window = make_window(qtbot, tmp_path)
    window.showMaximized()
    window.showMinimized()
    tray = ServicesTrayIcon(window)

    tray._on_activated(QSystemTrayIcon.ActivationReason.Trigger)

    assert window.isMinimized() is False
    assert window.isMaximized() is True


def _tint(window, color):
    palette = window.palette()
    palette.setColor(QPalette.ColorRole.Text, QColor(color))
    window.setPalette(palette)


def test_tray_colour_is_light_on_a_dark_shell(qtbot, tmp_path, monkeypatch):
    """The notification area follows the Windows mode, which is a separate
    setting from the app mode the window palette follows. 'Dark Windows, light
    apps' would paint a black glyph onto a dark taskbar and lose it."""
    from ui import tray_icon as tray_module

    window = make_window(qtbot, tmp_path)
    _tint(window, "black")
    monkeypatch.setattr(tray_module, "system_uses_light_theme", lambda: False)

    assert tray_module.tray_icon_color(window) == QColor("white")


def test_tray_colour_is_dark_on_a_light_shell(qtbot, tmp_path, monkeypatch):
    from ui import tray_icon as tray_module

    window = make_window(qtbot, tmp_path)
    _tint(window, "white")
    monkeypatch.setattr(tray_module, "system_uses_light_theme", lambda: True)

    assert tray_module.tray_icon_color(window) == QColor("black")


def test_tray_colour_falls_back_to_the_palette_when_the_shell_will_not_say(
    qtbot, tmp_path, monkeypatch
):
    """Off Windows, or with the key missing, the window palette is the best
    guess left -- which is what the icon used unconditionally before."""
    from ui import tray_icon as tray_module

    window = make_window(qtbot, tmp_path)
    _tint(window, "#336699")
    monkeypatch.setattr(tray_module, "system_uses_light_theme", lambda: None)

    assert tray_module.tray_icon_color(window) == QColor("#336699")
