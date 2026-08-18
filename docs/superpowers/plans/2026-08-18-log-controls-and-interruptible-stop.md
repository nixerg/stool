# Log Controls, Refresh Age, and Interruptible Stop — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a Clear-log button, per-command bulk log markers, a
seconds-since-refresh readout, a live interruptible countdown during a service
stop, and replace the hand-drawn row icons with the PNG assets in `res/`.

**Architecture:** `ServiceController` gains a duck-typed `StopWait`
collaborator, passed per call with a do-nothing default, that it reports both of
its stop waits to and polls for cancellation. `worker.py` supplies the Qt-aware
implementation: a `QObject` whose signals queue worker-thread events onto the UI
thread, and a `threading.Event` carrying cancellation the other way (a signal
cannot go that direction — `ActionWorker.run()` never starts an event loop).
`controller.py` stays free of Qt imports.

**Tech Stack:** Python 3.11+, PySide6 (Qt6), pytest + pytest-qt, PyInstaller.

**Spec:** `docs/superpowers/specs/2026-08-18-log-controls-and-interruptible-stop-design.md`

## Global Constraints

- `controller.py` must not import PySide6. Its tests run with a fake clock and
  no `QApplication`; keep that true.
- The baseline suite is **313 passing** (`QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest -q`).
  Every task ends with the full suite green.
- Run pytest with `QT_QPA_PLATFORM=offscreen`; the Qt tests need it.
- There is uncommitted work in `controller.py` and `tests/test_controller.py`
  (start confirmation, post-kill wait). Build on it; do not revert or rewrite it.
- The status cell text during a wait is exactly `Stopping… N s` / `Killed, waiting… N s`
  with a U+2026 ellipsis and no space before `s` — i.e. `f"{label}… {n}s"`.
- Comments explain *why*, not *what*, matching the surrounding code's style.
- Do not commit `config.json`; `MainWindow` rewrites the CWD's copy on close, and
  the window tests already `chdir` to a tmp dir to avoid it.

## File Structure

| File | Responsibility | Change |
|---|---|---|
| `controller.py` | Service actions, Qt-free | Add `StopPhase`, `StopWait`; report and poll both stop waits |
| `worker.py` | QThread wrappers | Add `StopWaitBridge` |
| `ui/main_window.py` | The window | Clear button, bulk log lines, refresh age, countdown + ✕ |
| `ui/icons.py` | Row-button glyphs | Rewritten: load PNGs from `res/` and tint |
| `stool.spec` | PyInstaller build | Bundle `res/` |
| `tests/test_controller.py` | | New wait-protocol tests |
| `tests/test_worker.py` | | New bridge tests |
| `tests/test_main_window.py` | | New UI tests; fix `StubController` signatures and the splitter test |
| `tests/test_icons.py` | | **Deleted** |
| `README.md` | | Document the three visible behaviours |

---

### Task 1: The stop-wait protocol in the controller

**Files:**
- Modify: `controller.py`
- Test: `tests/test_controller.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `controller.StopPhase` (`.GRACEFUL`, `.AFTER_KILL`; a `str` Enum, so
  `.value` is `"graceful"` / `"after_kill"`); `controller.StopWait` with
  `started(service_name: str, phase: StopPhase, seconds: float) -> None`,
  `ended(service_name: str) -> None`, `cancelled() -> bool`;
  `stop_service(svc, wait=_NO_WAIT)`, `restart_service(svc, wait=_NO_WAIT)`,
  `stop_all(services, wait=_NO_WAIT)`, `restart_all(services, wait=_NO_WAIT)`.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_controller.py`. Put `RecordingWait` next to `FakeClock`, and
the tests after the existing stop-service tests.

```python
class RecordingWait:
    """Records the waits stop_service reports, and can cut one short.

    `cancel_after` is how many cancellation checks to answer False before
    answering True; None never cancels."""

    def __init__(self, cancel_after=None):
        self.events = []          # ("started", name, phase, seconds) | ("ended", name)
        self.checked_phases = []  # the phase in progress at each cancelled() call
        self._cancel_after = cancel_after
        self._checks = 0
        self._phase = None

    def started(self, service_name, phase, seconds):
        self._phase = phase
        self.events.append(("started", service_name, phase, seconds))

    def ended(self, service_name):
        self._phase = None
        self.events.append(("ended", service_name))

    def cancelled(self):
        self.checked_phases.append(self._phase)
        self._checks += 1
        return self._cancel_after is not None and self._checks > self._cancel_after

    def phases(self):
        return [event[2] for event in self.events if event[0] == "started"]


def test_stop_service_reports_the_graceful_wait():
    from controller import StopPhase

    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [
        ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210),
        ServiceInfo("Spooler", ServiceStatus.STOPPED, None),
    ]
    controller = make_controller(backend, default_kill_timeout=30)
    wait = RecordingWait()

    controller.stop_service(SVC, wait)

    assert wait.events[0] == ("started", "Spooler", StopPhase.GRACEFUL, 30)
    assert wait.events[-1] == ("ended", "Spooler")


def test_stop_service_reports_no_wait_when_the_service_is_already_stopped():
    """A countdown flashed onto a row for a stop that never had to wait is noise."""
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.STOPPED, None)]
    controller = make_controller(backend)
    wait = RecordingWait()

    controller.stop_service(SVC, wait)

    assert wait.events == []


def test_stop_service_ends_the_wait_when_the_backend_starts_erroring():
    """The loop breaks out early here; a countdown left running on a row whose
    action has finished is worse than no countdown."""
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [
        ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210),
        RuntimeError("rpc server unavailable"),
    ]
    controller = make_controller(backend, default_kill_timeout=30)
    wait = RecordingWait()

    controller.stop_service(SVC, wait)

    assert ("ended", "Spooler") in wait.events


def test_cancelling_the_graceful_wait_kills_without_waiting_out_the_timeout():
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210)]
    clock = FakeClock(step=1.0)
    controller = make_controller(backend, default_kill_timeout=300, clock=clock)
    _stop_reporting_running_when_killed(backend)
    wait = RecordingWait(cancel_after=0)

    result = controller.stop_service(SVC, wait)

    assert backend.killed_pids == [4210]
    assert result.success is True
    # A 300s timeout waited out at one second per query would leave the clock far
    # past this; the cancel short-circuited it after a single poll.
    assert clock.value < 20


def test_the_post_kill_wait_is_reported_as_its_own_phase():
    """The SCM still answers Running here, so the UI needs to know not to show it."""
    from controller import StopPhase

    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210)]
    clock = FakeClock(step=5.0)
    controller = make_controller(backend, default_kill_timeout=10, clock=clock)
    _stop_reporting_running_when_killed(backend)
    wait = RecordingWait()

    controller.stop_service(SVC, wait)

    assert wait.phases() == [StopPhase.GRACEFUL, StopPhase.AFTER_KILL]


def test_the_post_kill_wait_is_not_cancellable():
    """Once the process is killed there is nothing left to skip ahead to, so the
    wait for the SCM to catch up must run regardless of the cancel flag."""
    from controller import StopPhase

    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210)]
    clock = FakeClock(step=5.0)
    controller = make_controller(backend, default_kill_timeout=10, clock=clock)
    _stop_reporting_running_when_killed(backend)
    wait = RecordingWait(cancel_after=0)

    result = controller.stop_service(SVC, wait)

    assert result.success is True
    assert StopPhase.AFTER_KILL not in wait.checked_phases


def test_stop_all_reports_a_wait_for_each_service():
    from controller import StopPhase

    other = ServiceConfig(name="MyCustomSvc", display_name="My Custom Service")
    backend = FakeBackend()
    for name in ("Spooler", "MyCustomSvc"):
        backend.status_sequence[name] = [
            ServiceInfo(name, ServiceStatus.RUNNING, 4210),
            ServiceInfo(name, ServiceStatus.STOPPED, None),
        ]
    controller = make_controller(backend)
    wait = RecordingWait()

    controller.stop_all([SVC, other], wait)

    assert wait.phases() == [StopPhase.GRACEFUL, StopPhase.GRACEFUL]
    assert [e[1] for e in wait.events if e[0] == "started"] == ["Spooler", "MyCustomSvc"]
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest tests/test_controller.py -q -k "wait or cancel or post_kill"`
Expected: FAIL — `ImportError: cannot import name 'StopPhase' from 'controller'`, and
`TypeError: stop_service() takes 2 positional arguments but 3 were given`.

- [ ] **Step 3: Add the protocol to `controller.py`**

Add `from enum import Enum` to the imports, then above `class ServiceController`:

```python
class StopPhase(str, Enum):
    """Which of stop_service's two waits is running."""

    # Waiting for the service to stop of its own accord. Can be cut short.
    GRACEFUL = "graceful"
    # Process killed; waiting for the SCM to notice and report it stopped.
    AFTER_KILL = "after_kill"


class StopWait:
    """What stop_service reports, and asks about, while it waits during a stop.

    This default does nothing. Only the UI needs to watch a wait; the controller's
    own tests and any other caller want a stop that simply runs, and a null object
    keeps the wait loop free of "is anyone listening" branches."""

    def started(self, service_name: str, phase: StopPhase, seconds: float) -> None:
        pass

    def ended(self, service_name: str) -> None:
        pass

    def cancelled(self) -> bool:
        return False


_NO_WAIT = StopWait()
```

- [ ] **Step 4: Report and poll the waits in `stop_service`**

Change the signature to:

```python
    def stop_service(self, svc: ServiceConfig, wait: StopWait = _NO_WAIT) -> ActionResult:
```

Replace the graceful wait block — currently the `deadline = ...` through the
`while` loop — with:

```python
        deadline = self._time() + timeout
        info = self._query_while_waiting(svc)
        if info is None:
            # The very first query failed: nothing is known, so no PID to fall back on.
            info = ServiceInfo(name=svc.name, status=ServiceStatus.UNKNOWN, pid=None)
        elif info.status != ServiceStatus.STOPPED:
            # Reported only when there is actually a wait: a service already stopped
            # by the first query would otherwise flash a countdown onto its row.
            wait.started(svc.name, StopPhase.GRACEFUL, timeout)
            try:
                while info.status != ServiceStatus.STOPPED and self._time() < deadline:
                    self._sleep(self._wait_poll_interval)
                    if wait.cancelled():
                        self._logger.info(
                            f"{svc.display_name}: not waiting out the rest of the stop "
                            f"timeout, killing now"
                        )
                        break
                    next_info = self._query_while_waiting(svc)
                    if next_info is None:
                        # Backend is erroring; stop waiting and act on the last known info.
                        break
                    info = next_info
            finally:
                # An erroring backend leaves the loop early, and a countdown still
                # running on a finished row is worse than no countdown.
                wait.ended(svc.name)
```

Wrap the post-kill wait — the `stopped = self._wait_for_status(...)` line — as:

```python
            wait.started(svc.name, StopPhase.AFTER_KILL, timeout)
            try:
                stopped = self._wait_for_status(svc, ServiceStatus.STOPPED, self._time() + timeout)
            finally:
                wait.ended(svc.name)
```

`cancelled()` is deliberately not consulted here: the kill has already happened,
so there is nothing left to skip ahead to.

- [ ] **Step 5: Thread the parameter through the callers**

```python
    def restart_service(self, svc: ServiceConfig, wait: StopWait = _NO_WAIT) -> ActionResult:
        stop_result = self.stop_service(svc, wait)
        if not stop_result.success:
            return ActionResult(svc.name, "restart", False, f"stop failed: {stop_result.message}")
        start_result = self.start_service(svc)
        return ActionResult(svc.name, "restart", start_result.success, start_result.message)

    def start_all(self, services: List[ServiceConfig]) -> List[ActionResult]:
        return [self.start_service(svc) for svc in services]

    def stop_all(self, services: List[ServiceConfig], wait: StopWait = _NO_WAIT) -> List[ActionResult]:
        return [self.stop_service(svc, wait) for svc in services]

    def restart_all(self, services: List[ServiceConfig], wait: StopWait = _NO_WAIT) -> List[ActionResult]:
        return [self.restart_service(svc, wait) for svc in services]
```

`start_all` is unchanged — starting has no interruptible wait.

- [ ] **Step 6: Run the tests**

Run: `QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest tests/test_controller.py -q`
Expected: PASS, all of them.

- [ ] **Step 7: Run the full suite**

Run: `QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest -q`
Expected: 320 passed (313 baseline + 7 new).

- [ ] **Step 8: Commit**

```bash
git add controller.py tests/test_controller.py
git commit -m "feat: report and allow cancelling the stop waits"
```

---

### Task 2: The Qt bridge

**Files:**
- Modify: `worker.py`
- Test: `tests/test_worker.py`

**Interfaces:**
- Consumes: `controller.StopPhase` from Task 1.
- Produces: `worker.StopWaitBridge(parent=None)` — a `QObject` implementing the
  `StopWait` protocol, with `wait_started = Signal(str, str, float)` (service
  name, `StopPhase` *value*, seconds), `wait_ended = Signal(str)`, and a
  `cancel()` method called from the UI thread.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_worker.py`, and add `StopPhase` and `StopWaitBridge` to the
imports at the top:

```python
from controller import ActionResult, StopPhase
from worker import PollWorker, ActionWorker, StopWaitBridge
```

```python
def test_bridge_is_not_cancelled_until_cancel_is_called():
    bridge = StopWaitBridge()

    assert bridge.cancelled() is False

    bridge.cancel()

    assert bridge.cancelled() is True


def test_a_new_wait_clears_a_previous_cancellation():
    """One bridge serves a whole Stop All, and stop_all is sequential. Without
    this, cancelling one service's wait would leave the flag set and force-kill
    every service after it."""
    bridge = StopWaitBridge()
    bridge.started("Spooler", StopPhase.GRACEFUL, 30)
    bridge.cancel()
    bridge.ended("Spooler")

    bridge.started("MyCustomSvc", StopPhase.GRACEFUL, 30)

    assert bridge.cancelled() is False


def test_started_emits_the_phase_value_and_the_seconds():
    bridge = StopWaitBridge()
    received = []
    bridge.wait_started.connect(lambda *args: received.append(args))

    bridge.started("Spooler", StopPhase.AFTER_KILL, 12.5)

    assert received == [("Spooler", "after_kill", 12.5)]


def test_ended_emits_the_service_name():
    bridge = StopWaitBridge()
    received = []
    bridge.wait_ended.connect(received.append)

    bridge.ended("Spooler")

    assert received == ["Spooler"]
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest tests/test_worker.py -q`
Expected: FAIL — `ImportError: cannot import name 'StopWaitBridge' from 'worker'`.

- [ ] **Step 3: Implement the bridge**

In `worker.py`, extend the imports and add the class:

```python
import threading
from typing import Callable, List

from PySide6.QtCore import QObject, QThread, Signal

from config import ServiceConfig
from controller import ServiceController, StopPhase


class StopWaitBridge(QObject):
    """Carries a stop's waits across the thread boundary.

    ServiceController calls started/ended/cancelled from the worker thread. This
    object is built on the UI thread, so Qt queues the signals onto it and the
    window's slots may touch widgets. Cancellation travels the other way as a
    flag rather than a signal: ActionWorker.run() never starts an event loop, so
    a queued slot would not be delivered until the wait it was meant to
    interrupt had already finished."""

    wait_started = Signal(str, str, float)  # service name, StopPhase value, seconds
    wait_ended = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cancel = threading.Event()

    # -- called on the worker thread, by ServiceController --

    def started(self, service_name: str, phase: StopPhase, seconds: float) -> None:
        # One bridge serves a whole bulk action, and those run service by service:
        # a cancellation left set would skip every remaining service's wait and
        # force-kill the lot of them.
        self._cancel.clear()
        self.wait_started.emit(service_name, phase.value, seconds)

    def ended(self, service_name: str) -> None:
        self.wait_ended.emit(service_name)

    def cancelled(self) -> bool:
        return self._cancel.is_set()

    # -- called on the UI thread --

    def cancel(self) -> None:
        self._cancel.set()
```

- [ ] **Step 4: Run the tests**

Run: `QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest tests/test_worker.py -q`
Expected: PASS.

- [ ] **Step 5: Run the full suite**

Run: `QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest -q`
Expected: 324 passed.

- [ ] **Step 6: Commit**

```bash
git add worker.py tests/test_worker.py
git commit -m "feat: add the Qt bridge for stop waits"
```

---

### Task 3: Clear log button

**Files:**
- Modify: `ui/main_window.py` (`_build_ui`)
- Test: `tests/test_main_window.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `window.clear_log_button` (a `QPushButton`). The splitter's second
  widget becomes a pane containing `window.log_view` rather than the log view
  itself.

- [ ] **Step 1: Write the failing test**

Add near `test_log_emitter_appends_to_log_view` in `tests/test_main_window.py`:

```python
def test_clear_button_empties_the_log_view(qtbot):
    from ui.main_window import MainWindow

    emitter = QtLogEmitter()
    window = MainWindow(make_app_config(), StubController(), emitter)
    qtbot.addWidget(window)
    emitter.log_emitted.emit("12:00:00  Spooler: stop requested")

    window.clear_log_button.click()

    assert window.log_view.toPlainText() == ""


def test_clearing_the_log_view_leaves_the_log_file_alone(qtbot, tmp_path):
    """The file is the record. A button that quietly truncated it would be a trap."""
    from ui.main_window import MainWindow

    log_file = tmp_path / "service_control.log"
    log_file.write_text("12:00:00  Spooler: stop requested\n", encoding="utf-8")
    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    window.clear_log_button.click()

    assert log_file.read_text(encoding="utf-8") != ""
```

- [ ] **Step 2: Fix the existing splitter test**

`test_table_and_log_live_in_a_splitter` asserts
`window.splitter.indexOf(window.log_view) == 1`. `indexOf` only finds direct
children, so wrapping the log view breaks it. Change that line to:

```python
    assert window.splitter.widget(1).isAncestorOf(window.log_view)
```

and add, below the existing table-pane assertions:

```python
    # The Clear button acts on the log, so it travels with the log pane.
    assert window.splitter.widget(1).isAncestorOf(window.clear_log_button)
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest tests/test_main_window.py -q -k "clear or splitter"`
Expected: FAIL — `AttributeError: 'MainWindow' object has no attribute 'clear_log_button'`.

- [ ] **Step 4: Build the log pane**

In `_build_ui`, replace:

```python
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)

        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.addWidget(table_pane)
        self.splitter.addWidget(self.log_view)
```

with:

```python
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)

        # Clears the view only. The log file is the record, and a button that
        # quietly truncated it would be a trap.
        log_row = QHBoxLayout()
        self.clear_log_button = QPushButton("Clear")
        self.clear_log_button.setToolTip("Clear the log shown here; the log file is not touched")
        self.clear_log_button.clicked.connect(self.log_view.clear)
        log_row.addWidget(self.clear_log_button)
        log_row.addStretch()

        # Mirrors the table pane: the buttons that act on a pane live in it, so
        # they move with it when the split is dragged.
        log_pane = QWidget()
        log_layout = QVBoxLayout(log_pane)
        log_layout.setContentsMargins(0, 0, 0, 0)
        log_layout.addWidget(self.log_view)
        log_layout.addLayout(log_row)

        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.addWidget(table_pane)
        self.splitter.addWidget(log_pane)
```

- [ ] **Step 5: Run the full suite**

Run: `QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest -q`
Expected: 326 passed. The splitter still holds exactly two widgets, so
`splitter_sizes` persistence is unaffected — confirm
`test_splitter_sizes_restored_from_config` and
`test_close_writes_the_splitter_sizes` are among the passes.

- [ ] **Step 6: Commit**

```bash
git add ui/main_window.py tests/test_main_window.py
git commit -m "feat: add a Clear button under the log view"
```

---

### Task 4: Bulk command log lines

**Files:**
- Modify: `ui/main_window.py` (`_on_bulk_clicked`, `_on_bulk_action_finished`)
- Test: `tests/test_main_window.py`

**Interfaces:**
- Consumes: nothing.
- Produces: nothing later tasks depend on.

- [ ] **Step 1: Write the failing test**

Add after the bulk-button tests in `tests/test_main_window.py`:

```python
def test_bulk_action_brackets_its_log_lines(qtbot, monkeypatch, caplog):
    """The point is being able to see which lines belong to the last command, so
    both ends are marked."""
    import logging

    from ui.main_window import MainWindow

    confirm(monkeypatch)
    controller = StubController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    with caplog.at_level(logging.INFO, logger="service_control"):
        window.stop_all_button.click()
        qtbot.waitUntil(lambda: window.stop_all_button.isEnabled(), timeout=5000)

    messages = [record.message for record in caplog.records]
    assert "--- Stop All: 2 services ---" in messages
    assert "Stop All: 2 succeeded, 0 failed" in messages


def test_bulk_summary_counts_failures(qtbot, monkeypatch, caplog):
    import logging

    from ui.main_window import MainWindow

    confirm(monkeypatch)

    class HalfFailingController(StubController):
        def stop_all(self, services, wait=None):
            return [
                ActionResult(svc.name, "stop", index == 0, "stopped" if index == 0 else "boom")
                for index, svc in enumerate(services)
            ]

    window = MainWindow(make_app_config(), HalfFailingController(), QtLogEmitter())
    qtbot.addWidget(window)

    with caplog.at_level(logging.INFO, logger="service_control"):
        window.stop_all_button.click()
        qtbot.waitUntil(lambda: window.stop_all_button.isEnabled(), timeout=5000)

    assert "Stop All: 1 succeeded, 1 failed" in [r.message for r in caplog.records]


def test_bulk_summary_reports_an_action_that_raised(qtbot, monkeypatch, caplog):
    """ActionWorker delivers an exception as the payload rather than a result list."""
    import logging

    from ui.main_window import MainWindow

    confirm(monkeypatch)

    class ExplodingController(StubController):
        def stop_all(self, services, wait=None):
            raise RuntimeError("rpc server unavailable")

    window = MainWindow(make_app_config(), ExplodingController(), QtLogEmitter())
    qtbot.addWidget(window)

    with caplog.at_level(logging.INFO, logger="service_control"):
        window.stop_all_button.click()
        qtbot.waitUntil(lambda: window.stop_all_button.isEnabled(), timeout=5000)

    assert any(
        r.message == "Stop All: failed: rpc server unavailable" for r in caplog.records
    )
```

`confirm` is the existing helper at line ~530; if these tests are placed above
it, move the two new tests below its definition instead of redefining it.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest tests/test_main_window.py -q -k "bulk_action_brackets or bulk_summary"`
Expected: FAIL — the assertions find no such messages.

- [ ] **Step 3: Implement**

Add near the other module constants in `ui/main_window.py`:

```python
_BULK_LABELS = {"stop": "Stop All", "start": "Start All", "restart": "Restart All"}
```

In `__init__`, alongside the other state:

```python
        self._bulk_label = ""
```

In `_on_bulk_clicked`, after the confirmation is accepted and before the rows are
marked busy:

```python
        # The log is a running stream from several services at once; marking both
        # ends of a bulk run is what makes its lines findable as a block.
        self._bulk_label = _BULK_LABELS[action]
        self._logger.info(f"--- {self._bulk_label}: {len(self._services)} services ---")
```

Replace `_on_bulk_action_finished` with:

```python
    def _on_bulk_action_finished(self, results) -> None:
        if isinstance(results, Exception):
            # ActionWorker fails closed and delivers the exception as the payload.
            self._logger.error(f"{self._bulk_label}: failed: {results}")
        else:
            succeeded = sum(1 for result in results if result.success)
            self._logger.info(
                f"{self._bulk_label}: {succeeded} succeeded, {len(results) - succeeded} failed"
            )
        self._busy_services.clear()
        self._set_bulk_buttons_enabled(True)
        self._start_poll()
```

Note the `List[ActionResult]` annotation is dropped: the payload may be an
exception, and the old annotation was already a lie.

- [ ] **Step 4: Run the tests**

Run: `QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest tests/test_main_window.py -q -k "bulk"`
Expected: PASS.

- [ ] **Step 5: Run the full suite**

Run: `QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest -q`
Expected: 329 passed.

- [ ] **Step 6: Commit**

```bash
git add ui/main_window.py tests/test_main_window.py
git commit -m "feat: mark each bulk command's block in the log"
```

---

### Task 5: Seconds since last refresh

**Files:**
- Modify: `ui/main_window.py`
- Test: `tests/test_main_window.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `window.refresh_age_label` (`QLabel`), `window._last_refresh`
  (`Optional[float]`, a `time.monotonic()` reading), `window._update_refresh_age()`,
  `window._tick_timer` (a 1Hz `QTimer`) and `window._on_tick()` — **Task 6 hangs
  the countdown redraw off `_on_tick`.**

- [ ] **Step 1: Write the failing test**

```python
def test_refresh_age_starts_as_never(qtbot):
    from ui.main_window import MainWindow

    controller = StubController()
    controller.poll_result = {}
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    assert window.refresh_age_label.text() == "not refreshed yet"


def test_refresh_age_resets_when_a_poll_lands(qtbot):
    from ui.main_window import MainWindow

    controller = StubController()
    controller.poll_result = {
        "Spooler": ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210),
        "MyCustomSvc": ServiceInfo("MyCustomSvc", ServiceStatus.STOPPED, None),
    }
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    window.refresh_button.click()
    qtbot.waitUntil(lambda: window.refresh_age_label.text() == "refreshed 0s ago", timeout=2000)


def test_refresh_age_counts_up_from_the_last_poll(qtbot):
    import time

    from ui.main_window import MainWindow

    window = MainWindow(make_app_config(), StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    window._last_refresh = time.monotonic() - 5
    window._update_refresh_age()

    assert window.refresh_age_label.text() == "refreshed 5s ago"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest tests/test_main_window.py -q -k refresh_age`
Expected: FAIL — `AttributeError: 'MainWindow' object has no attribute 'refresh_age_label'`.

- [ ] **Step 3: Implement**

Add `import time` at the top of `ui/main_window.py`, and near the other module
constants:

```python
_REFRESH_AGE_NEVER = "not refreshed yet"

# The countdown and the refresh age both change once a second.
_TICK_INTERVAL_MS = 1000
```

In `_build_ui`, after `add_row.addStretch()`:

```python
        # Sits after the stretch, so it stays pinned to the right edge of the row.
        self.refresh_age_label = QLabel(_REFRESH_AGE_NEVER)
        self.refresh_age_label.setToolTip("How old the status and PID readings are")
        add_row.addWidget(self.refresh_age_label)
```

In `__init__`, alongside the other state:

```python
        self._last_refresh: Optional[float] = None
```

and, next to where `_poll_timer` is started:

```python
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(_TICK_INTERVAL_MS)
        self._tick_timer.timeout.connect(self._on_tick)
        self._tick_timer.start()
```

Add the methods:

```python
    def _on_tick(self) -> None:
        self._update_refresh_age()

    def _update_refresh_age(self) -> None:
        if self._last_refresh is None:
            self.refresh_age_label.setText(_REFRESH_AGE_NEVER)
            return
        seconds = int(time.monotonic() - self._last_refresh)
        self.refresh_age_label.setText(f"refreshed {seconds}s ago")
```

At the top of `_on_poll_finished`:

```python
        # Measures the age of the data on screen, so the automatic poll resets it
        # too: the number normally sits near zero and climbs only when polling
        # stalls, which is the condition worth seeing.
        self._last_refresh = time.monotonic()
        self._update_refresh_age()
```

In `closeEvent`, alongside `self._poll_timer.stop()`:

```python
        self._tick_timer.stop()
```

- [ ] **Step 4: Run the tests**

Run: `QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest tests/test_main_window.py -q -k refresh_age`
Expected: PASS.

- [ ] **Step 5: Run the full suite**

Run: `QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest -q`
Expected: 332 passed.

- [ ] **Step 6: Commit**

```bash
git add ui/main_window.py tests/test_main_window.py
git commit -m "feat: show how old the status readings are"
```

---

### Task 6: The countdown and the interruptible kill button

**Files:**
- Modify: `ui/main_window.py`
- Test: `tests/test_main_window.py`

**Interfaces:**
- Consumes: `controller.StopPhase` (Task 1), `worker.StopWaitBridge` (Task 2),
  `window._on_tick` (Task 5).
- Produces: nothing later tasks depend on.

- [ ] **Step 1: Update `StubController` for the new signatures**

`MainWindow` now passes a wait into three controller methods. In
`tests/test_main_window.py`, change `StubController`:

```python
    def stop_service(self, svc, wait=None):
        self.stop_calls.append(svc.name)
        return ActionResult(svc.name, "stop", True, "stopped")

    def restart_service(self, svc, wait=None):
        return ActionResult(svc.name, "restart", True, "started")

    def stop_all(self, services, wait=None):
        self.stop_all_calls.append([s.name for s in services])
        return [ActionResult(s.name, "stop", True, "stopped") for s in services]

    def restart_all(self, services, wait=None):
        return [ActionResult(s.name, "restart", True, "started") for s in services]
```

Also update `BlockingController.stop_service` inside
`test_row_action_disables_bulk_buttons_until_it_finishes` and any other
`stop_service` override in the file to take `wait=None` — grep for
`def stop_service` and `def stop_all` to find them all.

- [ ] **Step 2: Write the failing tests**

Add at the end of `tests/test_main_window.py`:

```python
class WaitingController(StubController):
    """Stops by reporting a graceful wait and then polling for cancellation, the
    way the real controller does, so a test can look at the row mid-wait."""

    def __init__(self, phase=None, seconds=30):
        super().__init__()
        from controller import StopPhase

        self.phase = phase or StopPhase.GRACEFUL
        self.seconds = seconds
        self.was_cancelled = False
        self.finish = threading.Event()

    def stop_service(self, svc, wait=None):
        wait.started(svc.name, self.phase, self.seconds)
        try:
            for _ in range(500):
                if wait.cancelled():
                    self.was_cancelled = True
                    break
                if self.finish.wait(0.01):
                    break
        finally:
            wait.ended(svc.name)
        return super().stop_service(svc)


def start_stop_and_wait_for_countdown(qtbot, window, prefix):
    stop_button = window.table.cellWidget(0, 3).findChild(object, "stop_button")
    stop_button.click()
    qtbot.waitUntil(
        lambda: window.table.item(0, _STATUS_COL).text().startswith(prefix), timeout=5000
    )


def test_graceful_wait_counts_down_in_the_status_cell(qtbot):
    from ui.main_window import MainWindow

    controller = WaitingController(seconds=30)
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    start_stop_and_wait_for_countdown(qtbot, window, "Stopping…")

    assert window.table.item(0, _STATUS_COL).text() == "Stopping… 30s"
    controller.finish.set()


def test_the_kill_button_is_live_during_a_graceful_wait(qtbot):
    from ui.main_window import MainWindow

    controller = WaitingController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    start_stop_and_wait_for_countdown(qtbot, window, "Stopping…")

    assert kill_button(window, 0).isEnabled() is True
    controller.finish.set()


def test_pressing_kill_during_a_wait_cancels_it_and_starts_no_new_action(qtbot):
    """The wait was going to force-kill anyway; pressing kill only brings it
    forward, so there is nothing to confirm and no second worker to start."""
    from ui.main_window import MainWindow

    controller = WaitingController()
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    start_stop_and_wait_for_countdown(qtbot, window, "Stopping…")

    kill_button(window, 0).click()

    qtbot.waitUntil(lambda: controller.was_cancelled, timeout=5000)
    assert controller.kill_calls == []


def test_the_kill_button_is_dead_during_the_wait_after_a_kill(qtbot):
    from controller import StopPhase
    from ui.main_window import MainWindow

    controller = WaitingController(phase=StopPhase.AFTER_KILL, seconds=10)
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)

    start_stop_and_wait_for_countdown(qtbot, window, "Killed, waiting…")

    assert window.table.item(0, _STATUS_COL).text() == "Killed, waiting… 10s"
    assert kill_button(window, 0).isEnabled() is False
    controller.finish.set()


def test_a_poll_landing_mid_countdown_does_not_clobber_it(qtbot):
    """During the wait after a kill the SCM has not caught up and still answers
    Running, which is the one thing the cell must not say."""
    from controller import StopPhase
    from ui.main_window import MainWindow

    controller = WaitingController(phase=StopPhase.AFTER_KILL, seconds=10)
    controller.poll_result = {
        "Spooler": ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210),
        "MyCustomSvc": ServiceInfo("MyCustomSvc", ServiceStatus.STOPPED, None),
    }
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    start_stop_and_wait_for_countdown(qtbot, window, "Killed, waiting…")

    window.refresh_button.click()
    qtbot.waitUntil(lambda: pid_text(window, 0) == "4210", timeout=2000)

    assert window.table.item(0, _STATUS_COL).text().startswith("Killed, waiting…")
    controller.finish.set()


def test_the_status_cell_returns_to_the_polled_status_after_the_wait(qtbot):
    from ui.main_window import MainWindow

    controller = WaitingController()
    controller.poll_result = {
        "Spooler": ServiceInfo("Spooler", ServiceStatus.STOPPED, None),
        "MyCustomSvc": ServiceInfo("MyCustomSvc", ServiceStatus.STOPPED, None),
    }
    window = MainWindow(make_app_config(), controller, QtLogEmitter())
    qtbot.addWidget(window)
    start_stop_and_wait_for_countdown(qtbot, window, "Stopping…")

    controller.finish.set()

    qtbot.waitUntil(
        lambda: window.table.item(0, _STATUS_COL).text() == "Stopped", timeout=5000
    )
    assert kill_button(window, 0).isEnabled() is False
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest tests/test_main_window.py -q -k "countdown or kill_button_is or after_the_wait or clobber"`
Expected: FAIL — timeouts waiting for a status cell that never says `Stopping…`.

- [ ] **Step 4: Add the wait state and the renderer**

In `ui/main_window.py`, extend the imports:

```python
from controller import ActionResult, ServiceController, StopPhase
from worker import ActionWorker, PollWorker, StopWaitBridge
```

Add near the other module constants:

```python
_WAIT_LABELS = {
    StopPhase.GRACEFUL.value: "Stopping",
    StopPhase.AFTER_KILL.value: "Killed, waiting",
}

_KILL_TOOLTIP = "Kill this service's process"
_KILL_NOW_TOOLTIP = "Kill now, don't wait for the timeout"
```

In `_append_table_row`, use the constant for the kill button's tooltip:

```python
        kill_button = self._icon_button("kill_button", "kill", _KILL_TOOLTIP)
```

In `__init__`, alongside the other state:

```python
        # Service name to the bridge carrying its action's waits, and to the
        # (phase, deadline) of any wait currently running on it.
        self._stop_waits: Dict[str, StopWaitBridge] = {}
        self._stop_deadlines: Dict[str, tuple] = {}
        self._last_status: Dict[str, ServiceStatus] = {}
```

Add the renderer:

```python
    def _render_status(self, row: int) -> None:
        """Write the status cell from the last poll, or from a wait in progress.

        A live wait replaces the polled status rather than decorating it: during
        the wait that follows a kill the SCM has not caught up and still answers
        Running, which is the one thing this cell must not say."""
        if row >= len(self._services):
            return
        item = self.table.item(row, _STATUS_COL)
        if item is None:
            return
        name = self._services[row].name

        pending = self._stop_deadlines.get(name)
        if pending is not None:
            phase, deadline = pending
            remaining = max(0, int(round(deadline - time.monotonic())))
            item.setText(f"{_WAIT_LABELS[phase]}… {remaining}s")
            item.setForeground(_STATUS_COLORS[ServiceStatus.STOP_PENDING])
            return

        status = self._last_status.get(name)
        if status is not None:
            item.setText(status.value)
            item.setForeground(_STATUS_COLORS[status])
```

In `_on_poll_finished`, replace the two status-item lines:

```python
            status_item = self.table.item(row, _STATUS_COL)
            status_item.setText(info.status.value)
            status_item.setForeground(_STATUS_COLORS[info.status])
```

with:

```python
            self._last_status[svc.name] = info.status
            self._render_status(row)
```

Extend `_on_tick`:

```python
    def _on_tick(self) -> None:
        self._update_refresh_age()
        for name in list(self._stop_deadlines):
            row = self._row_of(name)
            if row is not None:
                self._render_status(row)
```

- [ ] **Step 5: Wire the bridge into the actions**

Add:

```python
    def _new_stop_wait(self, service_names: List[str]) -> StopWaitBridge:
        """One bridge per action, registered against every service that action
        may wait on, so the kill button can find it from the row."""
        bridge = StopWaitBridge(self)
        bridge.wait_started.connect(self._on_wait_started)
        bridge.wait_ended.connect(self._on_wait_ended)
        for name in service_names:
            self._stop_waits[name] = bridge
        return bridge

    def _on_wait_started(self, service_name: str, phase: str, seconds: float) -> None:
        self._stop_deadlines[service_name] = (phase, time.monotonic() + seconds)
        row = self._row_of(service_name)
        if row is None:
            return
        self._render_status(row)
        button = self._kill_button(row)
        if button is None:
            return
        # Only the graceful wait can be cut short: once the process is killed
        # there is nothing left to skip ahead to.
        interruptible = phase == StopPhase.GRACEFUL.value
        button.setEnabled(interruptible)
        button.setToolTip(_KILL_NOW_TOOLTIP if interruptible else _KILL_TOOLTIP)

    def _on_wait_ended(self, service_name: str) -> None:
        self._stop_deadlines.pop(service_name, None)
        row = self._row_of(service_name)
        if row is None:
            return
        self._render_status(row)
        button = self._kill_button(row)
        if button is not None:
            # The row is still busy until its action finishes.
            button.setEnabled(False)
            button.setToolTip(_KILL_TOOLTIP)
```

Change `_on_row_action_clicked`:

```python
    def _on_row_action_clicked(self, svc: ServiceConfig, action: str) -> None:
        wait = self._new_stop_wait([svc.name])
        action_func = {
            "stop": lambda: self._controller.stop_service(svc, wait),
            "start": lambda: self._controller.start_service(svc),
            "restart": lambda: self._controller.restart_service(svc, wait),
        }[action]
        self._start_row_action(svc, action_func)
```

Change the bulk action lambdas in `_on_bulk_clicked`:

```python
        wait = self._new_stop_wait([svc.name for svc in self._services])
        action_func = {
            "stop": lambda: self._controller.stop_all(self._services, wait),
            "start": lambda: self._controller.start_all(self._services),
            "restart": lambda: self._controller.restart_all(self._services, wait),
        }[action]
```

Drop the bridge when the action ends. In `_on_row_action_finished`, after
`self._busy_services.discard(svc.name)`:

```python
        self._stop_waits.pop(svc.name, None)
```

and in `_on_bulk_action_finished`, alongside `self._busy_services.clear()`:

```python
        self._stop_waits.clear()
```

- [ ] **Step 6: Make the kill button cancel instead of killing**

At the top of `_on_kill_clicked`:

```python
        pending = self._stop_deadlines.get(svc.name)
        if pending is not None and pending[0] == StopPhase.GRACEFUL.value:
            # A stop is already waiting this service out and will force-kill it
            # when the timeout expires. This only brings that forward, so there
            # is nothing to confirm and no second action to start.
            bridge = self._stop_waits.get(svc.name)
            if bridge is not None:
                bridge.cancel()
            return
```

- [ ] **Step 7: Run the tests**

Run: `QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest tests/test_main_window.py -q`
Expected: PASS.

- [ ] **Step 8: Run the full suite**

Run: `QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest -q`
Expected: 338 passed.

- [ ] **Step 9: Commit**

```bash
git add ui/main_window.py tests/test_main_window.py
git commit -m "feat: count down the stop wait and let the kill button cut it short"
```

---

### Task 7: PNG row icons

**Files:**
- Rewrite: `ui/icons.py`
- Modify: `stool.spec`
- Delete: `tests/test_icons.py`
- Add to git: `res/` (currently untracked; not covered by `.gitignore`)

**Interfaces:**
- Consumes: nothing.
- Produces: `ui.icons.line_icon(name, color, size=ICON_SIZE, ratio=1.0) -> QIcon`
  and `ui.icons.ICON_SIZE`, `ui.icons.ICON_BUTTON_STYLE` — all unchanged
  signatures, so no call site in `ui/main_window.py` or
  `ui/add_service_dialog.py` changes.

- [ ] **Step 1: Delete the icon tests**

```bash
git rm tests/test_icons.py
```

These asserted rib counts and ink density — properties of the artwork, not of
our code. The PNGs are ready-made assets.

- [ ] **Step 2: Rewrite `ui/icons.py`**

Replace the whole file with:

```python
"""The row-button glyphs, loaded from the PNGs in res/.

They are tinted to a colour the caller passes in rather than used as they are:
the assets are black on transparent, and would disappear if the system switched
to a dark theme. Tinting keeps them following the palette the way the drawn
icons they replaced did.
"""

import os
import sys
from functools import lru_cache

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap

ICON_SIZE = 16

# The buttons these glyphs sit on. A raised button frame around every icon turns
# a row into a strip of chrome; drawing only the glyph keeps the row as line art,
# and the hover tint is what says it can be clicked.
ICON_BUTTON_STYLE = """
QPushButton {
    border: none;
    background: transparent;
}
QPushButton:hover:enabled {
    background: rgba(127, 127, 127, 60);
    border-radius: 4px;
}
QPushButton:pressed:enabled {
    background: rgba(127, 127, 127, 110);
    border-radius: 4px;
}
"""

_FILES = {
    "stop": "stop.png",
    "start": "start.png",
    "restart": "refresh.png",
    "kill": "close.png",
    "dismiss": "close.png",
    "remove": "trash.png",
}


def _res_dir() -> str:
    """Where the icon files live.

    PyInstaller unpacks bundled data to a temporary directory and points
    sys._MEIPASS at it; from source they sit in res/ at the project root."""
    bundled = getattr(sys, "_MEIPASS", None)
    if bundled is not None:
        return os.path.join(bundled, "res")
    package_dir = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(package_dir), "res")


@lru_cache(maxsize=None)
def _tinted(path: str, rgba: int, size: int, ratio: float) -> QPixmap:
    """Cached because every row asks for the same handful of glyphs, and each one
    costs a file read and a rescale."""
    pixels = max(1, int(size * ratio))
    scaled = QPixmap(path).scaled(
        pixels,
        pixels,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )

    tinted = QPixmap(scaled.size())
    tinted.setDevicePixelRatio(ratio)
    tinted.fill(Qt.GlobalColor.transparent)
    painter = QPainter(tinted)
    painter.drawPixmap(0, 0, scaled)
    # Keeps the glyph's shape and replaces its colour.
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    painter.fillRect(tinted.rect(), QColor.fromRgba(rgba))
    painter.end()
    return tinted


def line_icon(name: str, color: QColor, size: int = ICON_SIZE, ratio: float = 1.0) -> QIcon:
    """One of the named glyphs, tinted `color`.

    `ratio` is the device pixel ratio to render at, so the glyph stays crisp on
    a scaled display."""
    path = os.path.join(_res_dir(), _FILES[name])
    return QIcon(_tinted(path, color.rgba(), size, ratio))
```

An unknown name still raises `KeyError` from `_FILES[name]`, matching the old
`_DRAWERS[name]`.

- [ ] **Step 3: Bundle `res/` in the build**

In `stool.spec`, change `datas=[]` to:

```python
    # The row-button glyphs. Without this the packaged exe has blank buttons.
    datas=[("res", "res")],
```

- [ ] **Step 4: Run the full suite**

Run: `QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest -q`
Expected: 312 passed (338 minus the 26 deleted icon tests).

`test_row_button_icons_are_monochrome_line_art` in `test_main_window.py` must be
among the passes — it checks the row buttons carry monochrome, sparsely-inked
icons, and the tinted PNGs satisfy it (measured: at most 4 distinct colours
among pixels above alpha 150, and well under a third of the box inked).

- [ ] **Step 5: Verify the icons resolve, including the frozen path**

Run:

```bash
QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -c "
import os, sys
from ui.icons import _FILES, _res_dir
missing = [f for f in set(_FILES.values()) if not os.path.isfile(os.path.join(_res_dir(), f))]
print('res dir:', _res_dir())
print('missing:', missing)
sys.exit(1 if missing else 0)
"
```

Expected: `missing: []` and exit 0.

- [ ] **Step 6: Build the exe and look at it**

This is the only check that catches a wrong `_MEIPASS` path, and there is no
test for it.

```bash
.venv/Scripts/python.exe -m PyInstaller stool.spec --noconfirm
```

Then launch `dist/ServiceControl.exe` and confirm the row buttons show glyphs
rather than blanks. Takes a couple of minutes. If the buttons are blank, the
`res/` entry in `datas` or the `_MEIPASS` branch in `_res_dir()` is wrong.

- [ ] **Step 7: Commit**

```bash
git add res ui/icons.py stool.spec
git commit -m "feat: use the PNG glyphs from res for the row buttons"
```

---

### Task 8: Documentation

**Files:**
- Modify: `README.md`

**Interfaces:**
- Consumes: everything above.
- Produces: nothing.

- [ ] **Step 1: Update the feature paragraph**

In the intro, after the "Each row carries thin-line icon buttons…" paragraph,
replace "thin-line icon buttons" with "icon buttons" (they are no longer drawn
as thin lines by us) and add:

```markdown
Under the table, a readout shows how old the status and PID readings are. Under
the log, **Clear** empties the view — the log file itself is never touched.
```

- [ ] **Step 2: Document the stop countdown**

Add a section after "Adding services from the app":

```markdown
## Stopping a service

**Stop** asks the service to stop and then waits up to `kill_timeout_seconds`
for it to do so, force-killing the process if it does not. The row counts the
wait down in its Status column, and the ✕ next to the PID is live while it does:
press it to stop waiting and kill the process now. That only brings the
force-kill forward — the wait was going to end in one anyway — so it asks for no
confirmation.

Once the process has been killed, the row shows `Killed, waiting…` while the
Service Control Manager catches up. The SCM still reports the service as running
during that window, which is why the row says otherwise. There is nothing left
to skip at that point, so ✕ is disabled until the stop finishes.

Each of **Stop All**, **Start All** and **Restart All** brackets its log lines
with a header and a summary, so you can see which lines belong to the last
command.
```

- [ ] **Step 3: Commit**

```bash
git add README.md
git commit -m "docs: describe the log controls, refresh age, and stop countdown"
```

---

## Self-Review

**Spec coverage:**

| Spec section | Task |
|---|---|
| 1 — `StopPhase`/`StopWait`, both waits reported, graceful-only cancel | 1 |
| 1 — `StopWaitBridge`, flag-not-signal, clearing on `started` | 2 |
| 1 — UI state, `_render_status`, ✕ enablement, cancel branch | 6 |
| 2 — Clear log button, splitter unchanged | 3 |
| 3 — bulk header and summary | 4 |
| 4 — refresh age readout | 5 |
| 5 — PNG icons, tinting, `datas`, `test_icons.py` deleted | 7 |
| Testing — controller | 1 |
| Testing — bridge | 2 |
| Testing — window | 3, 4, 5, 6 |
| Documentation | 8 |

**Type consistency:** `StopPhase` is a `str` Enum throughout. The controller and
its tests pass the *enum member* to `started`; the bridge converts to `.value`
when emitting, so `MainWindow._on_wait_started` receives a `str` and compares
against `StopPhase.GRACEFUL.value` and indexes `_WAIT_LABELS` by string. The
`WaitingController` test double in Task 6 calls `wait.started(...)` with an enum
member, matching what the real controller does.

**Known ripples in existing tests**, all handled in the tasks that cause them:
`StubController` signatures (Task 6 Step 1), `test_table_and_log_live_in_a_splitter`
(Task 3 Step 2), and the 26 deleted icon tests (Task 7 Step 1).

**Running test count:** 313 → 320 → 324 → 326 → 329 → 332 → 338 → 312 (Task 7
deletes 26) → 312.
