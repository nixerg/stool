import os
import pytest

QT_AVAILABLE = True
try:
    from PySide6.QtWidgets import QApplication
except Exception:
    QT_AVAILABLE = False

from config import ServiceConfig
from service_manager import ServiceInfo, ServiceStatus
from controller import ActionResult, WaitPhase
from worker import PollWorker, ActionWorker, ActionWaitBridge


@pytest.fixture(autouse=True)
def _qapp():
    if not QT_AVAILABLE:
        pytest.skip("PySide6 not importable in this environment")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    yield app


class StubController:
    def __init__(self, poll_result):
        self._poll_result = poll_result
        self.poll_all_calls = []

    def poll_all(self, services):
        self.poll_all_calls.append(services)
        return self._poll_result


def test_poll_worker_emits_poll_finished_with_controller_result():
    svc = ServiceConfig(name="Spooler", display_name="Print Spooler")
    expected = {"Spooler": ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210)}
    controller = StubController(expected)
    worker = PollWorker(controller, [svc])

    received = []
    worker.poll_finished.connect(received.append)
    worker.run()  # call synchronously; threading itself is Qt's responsibility, not ours to test

    assert received == [expected]
    assert controller.poll_all_calls == [[svc]]


def test_action_worker_emits_action_finished_with_callable_result():
    expected = ActionResult("Spooler", "stop", True, "stopped")
    worker = ActionWorker(lambda: expected)

    received = []
    worker.action_finished.connect(received.append)
    worker.run()

    assert received == [expected]


def test_action_worker_emits_even_when_action_raises():
    """A worker whose action raises must still emit action_finished (with the
    exception as the payload); otherwise the UI never re-enables its buttons."""
    boom = RuntimeError("unexpected backend explosion")

    def raising_action():
        raise boom

    worker = ActionWorker(raising_action)

    received = []
    worker.action_finished.connect(received.append)
    worker.run()

    assert received == [boom]


def test_action_worker_supports_bulk_list_result():
    expected = [ActionResult("A", "stop", True, "stopped"), ActionResult("B", "stop", True, "stopped")]
    worker = ActionWorker(lambda: expected)

    received = []
    worker.action_finished.connect(received.append)
    worker.run()

    assert received == [expected]


def test_bridge_is_not_cancelled_until_cancel_is_called():
    bridge = ActionWaitBridge()

    assert bridge.cancelled() is False

    bridge.cancel()

    assert bridge.cancelled() is True


def test_a_new_wait_clears_a_previous_cancellation():
    """One bridge serves a whole Stop All, and stop_all is sequential. Without
    this, cancelling one service's wait would leave the flag set and force-kill
    every service after it."""
    bridge = ActionWaitBridge()
    bridge.started("Spooler", WaitPhase.GRACEFUL, 30)
    bridge.cancel()
    bridge.ended("Spooler")

    bridge.started("MyCustomSvc", WaitPhase.GRACEFUL, 30)

    assert bridge.cancelled() is False


def test_started_emits_the_phase_value_and_the_seconds():
    bridge = ActionWaitBridge()
    received = []
    bridge.wait_started.connect(lambda *args: received.append(args))

    bridge.started("Spooler", WaitPhase.AFTER_KILL, 12.5)

    assert received == [("Spooler", "after_kill", 12.5)]


def test_ended_emits_the_service_name():
    bridge = ActionWaitBridge()
    received = []
    bridge.wait_ended.connect(received.append)

    bridge.ended("Spooler")

    assert received == ["Spooler"]
