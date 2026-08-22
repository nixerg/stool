"""The system tray icon: a way back to a buried window, and Start All / Stop All
without hunting for it.

The menu reuses the panels' own bulk actions, confirmation included -- a tray
entry is as easy to hit by accident as it is convenient to hit on purpose."""

import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QColor, QPalette
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from ui.icons import line_icon

_PERSONALIZE_KEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"


def system_uses_light_theme() -> bool | None:
    """Is the Windows shell -- the taskbar the tray icon sits on -- light?

    None when there is no answer: not Windows, or the value missing. This is
    deliberately not the app theme. Windows keeps 'Windows mode' and 'app mode'
    as separate settings, and the mismatched pair -- dark shell, light apps --
    is exactly the case that loses a tray icon tinted from a window palette."""
    if sys.platform != "win32":
        return None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _PERSONALIZE_KEY) as key:
            value, _ = winreg.QueryValueEx(key, "SystemUsesLightTheme")
    except OSError:
        return None
    return bool(value)


def tray_icon_color(window) -> QColor:
    """The colour to tint the tray glyph.

    Unlike the row buttons, the tray icon does not sit on a surface this app
    paints, so it cannot take its colour from the window palette -- that only
    happens to be right when the shell and the app agree. Black on light,
    white on dark, and the palette as the fallback when the shell will not say."""
    light = system_uses_light_theme()
    if light is None:
        return window.palette().color(QPalette.ColorRole.Text)
    return QColor(Qt.GlobalColor.black) if light else QColor(Qt.GlobalColor.white)


class ServicesTrayIcon(QSystemTrayIcon):
    def __init__(self, window, parent=None):
        # The row-button glyph, so there is no second art asset to keep in step --
        # but tinted for the shell it sits on rather than for this window.
        super().__init__(
            line_icon(
                "start",
                tray_icon_color(window),
                ratio=window.devicePixelRatio(),
            ),
            parent,
        )
        self._window = window
        self.setToolTip("Windows Services Control")

        menu = QMenu()
        show_action = QAction("Show Windows Services Control", menu)
        show_action.triggered.connect(self._show_window)
        menu.addAction(show_action)
        menu.addSeparator()

        panel = window.services_panel
        for label, verb in (("Start All", "start"), ("Stop All", "stop")):
            action = QAction(label, menu)
            # Through the panel's public entry point, not straight at the handler:
            # a menu entry is never greyed out, so the guards the buttons carry have
            # to be re-checked on the way in.
            action.triggered.connect(lambda _, v=verb: panel.request_bulk_action(v))
            menu.addAction(action)

        menu.addSeparator()
        exit_action = QAction("Exit", menu)
        # A real close, not a hide: the same path as the window's X, so the
        # config write-back and worker drain both happen.
        exit_action.triggered.connect(window.close)
        menu.addAction(exit_action)

        self.setContextMenu(menu)
        self.activated.connect(self._on_activated)

    def _show_window(self) -> None:
        window = self._window
        # A minimized window is still visible as far as Qt is concerned, so show()
        # returns early and raise_/activateWindow leave it minimized. The bit has
        # to come off by hand -- and by hand rather than via showNormal(), which
        # would also drop a maximized window back to its restored size.
        window.setWindowState(
            (window.windowState() & ~Qt.WindowState.WindowMinimized)
            | Qt.WindowState.WindowActive
        )
        window.show()
        window.raise_()
        window.activateWindow()

    def _on_activated(self, reason) -> None:
        # Left-click brings the window back; the context menu owns right-click.
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._show_window()
