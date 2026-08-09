from typing import Callable, List

from PySide6.QtCore import QThread, Signal

from config import ServiceConfig
from controller import ServiceController


class PollWorker(QThread):
    poll_finished = Signal(dict)

    def __init__(self, controller: ServiceController, services: List[ServiceConfig], parent=None):
        super().__init__(parent)
        self._controller = controller
        self._services = services

    def run(self) -> None:
        result = self._controller.poll_all(self._services)
        self.poll_finished.emit(result)


class ActionWorker(QThread):
    action_finished = Signal(object)

    def __init__(self, action_func: Callable[[], object], parent=None):
        super().__init__(parent)
        self._action_func = action_func

    def run(self) -> None:
        # Fail closed: an uncaught exception here would kill the thread without ever
        # emitting, leaving the UI's buttons permanently disabled.
        try:
            result = self._action_func()
        except Exception as exc:
            result = exc
        self.action_finished.emit(result)
