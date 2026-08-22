import threading
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from PySide6.QtCore import QObject, QThread, Signal

from config import ProcessConfig, ServiceConfig
from controller import ServiceController, WaitPhase
from process_manager import ProcessInfo
from service_manager import ServiceInfo


@dataclass
class PollResult:
    """One tick's reading of both tables.

    A dataclass rather than a second signal argument: the payload can gain a
    field later without another signature change rippling through the window and
    its tests."""

    services: Dict[str, ServiceInfo]
    # None means the process scan failed and the table should be left alone. An
    # empty dict is a real answer -- "these sources have nothing running".
    processes: Optional[Dict[str, List[ProcessInfo]]] = None


class PollWorker(QThread):
    poll_finished = Signal(object)

    def __init__(
        self,
        controller: ServiceController,
        services: List[ServiceConfig],
        process_controller=None,
        processes: List[ProcessConfig] = (),
        parent=None,
    ):
        super().__init__(parent)
        self._controller = controller
        # Both lists are snapshotted. The window hands over its own live lists,
        # and a removal landing on the UI thread while this poll is in flight
        # would otherwise reshape what run() iterates mid-iteration.
        self._services = list(services)
        self._process_controller = process_controller
        self._processes = list(processes)

    def run(self) -> None:
        services = self._controller.poll_all(self._services)

        processes = None
        if self._process_controller is not None:
            try:
                processes = self._process_controller.poll(self._processes)
            except Exception:
                # Already logged by the controller. Caught here rather than
                # there because only this end knows the service half of the tick
                # must still land.
                processes = None

        self.poll_finished.emit(PollResult(services=services, processes=processes))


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
