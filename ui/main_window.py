from typing import Dict, List

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from config import AppConfig, ServiceConfig
from controller import ActionResult, ServiceController
from logger import QtLogEmitter
from service_manager import ServiceInfo, ServiceStatus
from worker import ActionWorker, PollWorker

_STATUS_COLORS = {
    ServiceStatus.RUNNING: QColor("green"),
    ServiceStatus.STOPPED: QColor("red"),
    ServiceStatus.START_PENDING: QColor("orange"),
    ServiceStatus.STOP_PENDING: QColor("orange"),
    ServiceStatus.NOT_INSTALLED: QColor("gray"),
    ServiceStatus.UNKNOWN: QColor("gray"),
}

_NAME_COL, _PID_COL, _STATUS_COL, _ACTIONS_COL = 0, 1, 2, 3


class MainWindow(QMainWindow):
    def __init__(self, app_config: AppConfig, controller: ServiceController, log_emitter: QtLogEmitter, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Windows Services Control")

        self._app_config = app_config
        self._controller = controller
        self._services = app_config.services
        self._busy_services: set = set()
        self._workers: list = []  # keep strong refs so QThreads aren't GC'd mid-run

        self._build_ui()
        self._populate_table()

        log_emitter.log_emitted.connect(self._append_log)

        self._poll_worker = None
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(int(app_config.poll_interval_seconds * 1000))
        self._poll_timer.timeout.connect(self._start_poll)
        self._poll_timer.start()
        self._start_poll()

    def _build_ui(self) -> None:
        central = QWidget()
        layout = QVBoxLayout(central)

        self.table = QTableWidget(len(self._services), 4)
        self.table.setHorizontalHeaderLabels(["Service Name", "PID", "Status", "Actions"])
        self.table.horizontalHeader().setSectionResizeMode(_NAME_COL, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        layout.addWidget(self.table)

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
        layout.addLayout(bulk_row)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        layout.addWidget(self.log_view)

        self.setCentralWidget(central)

    def _populate_table(self) -> None:
        for row, svc in enumerate(self._services):
            self.table.setItem(row, _NAME_COL, QTableWidgetItem(svc.display_name))
            self.table.setItem(row, _PID_COL, QTableWidgetItem("—"))
            self.table.setItem(row, _STATUS_COL, QTableWidgetItem(ServiceStatus.UNKNOWN.value))

            actions_widget = QWidget()
            actions_layout = QHBoxLayout(actions_widget)
            actions_layout.setContentsMargins(0, 0, 0, 0)

            stop_button = QPushButton("Stop")
            stop_button.setObjectName("stop_button")
            start_button = QPushButton("Start")
            start_button.setObjectName("start_button")
            restart_button = QPushButton("Restart")
            restart_button.setObjectName("restart_button")

            stop_button.clicked.connect(lambda _, r=row: self._on_row_action_clicked(r, "stop"))
            start_button.clicked.connect(lambda _, r=row: self._on_row_action_clicked(r, "start"))
            restart_button.clicked.connect(lambda _, r=row: self._on_row_action_clicked(r, "restart"))

            for button in (stop_button, start_button, restart_button):
                actions_layout.addWidget(button)
            self.table.setCellWidget(row, _ACTIONS_COL, actions_widget)

    def _append_log(self, line: str) -> None:
        self.log_view.appendPlainText(line)

    def _start_poll(self) -> None:
        if self._poll_worker is not None and self._poll_worker.isRunning():
            return
        self._poll_worker = PollWorker(self._controller, self._services)
        self._poll_worker.poll_finished.connect(self._on_poll_finished)
        self._poll_worker.start()

    def _on_poll_finished(self, results: Dict[str, ServiceInfo]) -> None:
        for row, svc in enumerate(self._services):
            info = results.get(svc.name)
            if info is None:
                continue
            self.table.item(row, _PID_COL).setText(str(info.pid) if info.pid else "—")
            status_item = self.table.item(row, _STATUS_COL)
            status_item.setText(info.status.value)
            status_item.setForeground(_STATUS_COLORS[info.status])

            if svc.name not in self._busy_services:
                self._set_row_buttons_enabled(row, info.status != ServiceStatus.NOT_INSTALLED)

    def _set_row_buttons_enabled(self, row: int, enabled: bool) -> None:
        actions_widget = self.table.cellWidget(row, _ACTIONS_COL)
        for button in actions_widget.findChildren(QPushButton):
            button.setEnabled(enabled)

    def _on_row_action_clicked(self, row: int, action: str) -> None:
        svc = self._services[row]
        self._busy_services.add(svc.name)
        self._set_row_buttons_enabled(row, False)

        action_func = {
            "stop": lambda: self._controller.stop_service(svc),
            "start": lambda: self._controller.start_service(svc),
            "restart": lambda: self._controller.restart_service(svc),
        }[action]

        worker = ActionWorker(action_func)
        worker.action_finished.connect(lambda result: self._on_row_action_finished(row, svc, result))
        self._workers.append(worker)
        worker.finished.connect(lambda w=worker: self._workers.remove(w) if w in self._workers else None)
        worker.start()

    def _on_row_action_finished(self, row: int, svc: ServiceConfig, result: ActionResult) -> None:
        self._busy_services.discard(svc.name)
        self._set_row_buttons_enabled(row, True)
        self._start_poll()

    def _on_bulk_clicked(self, action: str) -> None:
        verb = {"stop": "stop", "start": "start", "restart": "restart"}[action]
        reply = QMessageBox.question(
            self,
            "Confirm",
            f"This will {verb} {len(self._services)} services. Continue?",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        for row in range(len(self._services)):
            self._busy_services.add(self._services[row].name)
            self._set_row_buttons_enabled(row, False)

        self._set_bulk_buttons_enabled(False)

        action_func = {
            "stop": lambda: self._controller.stop_all(self._services),
            "start": lambda: self._controller.start_all(self._services),
            "restart": lambda: self._controller.restart_all(self._services),
        }[action]

        worker = ActionWorker(action_func)
        worker.action_finished.connect(self._on_bulk_action_finished)
        self._workers.append(worker)
        worker.finished.connect(lambda w=worker: self._workers.remove(w) if w in self._workers else None)
        worker.start()

    def _set_bulk_buttons_enabled(self, enabled: bool) -> None:
        for button in (self.stop_all_button, self.start_all_button, self.restart_all_button):
            button.setEnabled(enabled)

    def _on_bulk_action_finished(self, results: List[ActionResult]) -> None:
        self._busy_services.clear()
        self._set_bulk_buttons_enabled(True)
        self._start_poll()
