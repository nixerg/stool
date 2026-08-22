"""The system tray icon: a way back to a buried window, and Start All / Stop All
without hunting for it.

The menu reuses the panels' own bulk actions, confirmation included -- a tray
entry is as easy to hit by accident as it is convenient to hit on purpose."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QPalette
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from ui.icons import line_icon


class ServicesTrayIcon(QSystemTrayIcon):
    def __init__(self, window, parent=None):
        # The row-button glyph, tinted like every other icon: no second art asset
        # to keep in step, and it follows a dark theme for free.
        super().__init__(
            line_icon(
                "start",
                window.palette().color(QPalette.ColorRole.Text),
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
