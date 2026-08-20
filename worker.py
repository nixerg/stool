import threading
from typing import Callable, List

from PySide6.QtCore import QObject, QThread, Signal

from config import ServiceConfig
from controller import ServiceController, WaitPhase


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


class ActionWaitBridge(QObject):
    """Carries an action's waits and per-service results across the thread boundary.

    ServiceController calls started/ended/cancelled/finished from the worker
    thread. This object is built on the UI thread, so Qt queues the signals onto
    it and the window's slots may touch widgets. Cancellation travels the other
    way as a flag rather than a signal: ActionWorker.run() never starts an event
    loop, so a queued slot would not be delivered until the wait it was meant to
    interrupt had already finished."""

    wait_started = Signal(str, str, float)  # service name, WaitPhase value, seconds
    wait_ended = Signal(str)
    service_finished = Signal(object)  # ActionResult

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cancel = threading.Event()

    # -- called on the worker thread, by ServiceController --

    def started(self, service_name: str, phase: WaitPhase, seconds: float) -> None:
        # One bridge serves a whole bulk action, and those run service by service:
        # a cancellation left set would skip every remaining service's wait and
        # force-kill the lot of them.
        self._cancel.clear()
        self.wait_started.emit(service_name, phase.value, seconds)

    def ended(self, service_name: str) -> None:
        self.wait_ended.emit(service_name)

    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def finished(self, result) -> None:
        self.service_finished.emit(result)

    # -- called on the UI thread --

    def cancel(self) -> None:
        self._cancel.set()
