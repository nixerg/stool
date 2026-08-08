# Windows Services Control Application Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a PySide6 desktop app that shows configured Windows services in a table (name, PID, status, per-row Stop/Start/Restart), offers bulk Stop All/Start All/Restart All with confirmation, auto-refreshes status on a timer plus manual refresh, force-kills a hung service by PID after a timeout, and logs every action to an in-app pane and a log file.

**Architecture:** Layered design — a `ServiceBackend` abstraction wraps the Windows-specific SCM/PID calls (`pywin32`/`psutil`) behind a small interface so the orchestration logic is testable without Windows; a `ServiceController` holds all business logic (stop-then-kill timeout, sequential bulk actions, "not installed" handling) independent of Qt; `QThread` workers run controller calls off the UI thread; `MainWindow` wires table/buttons/log pane to workers via Qt signals. Dependency injection (backend, controller, config all passed into constructors) keeps every layer unit-testable in isolation.

**Tech Stack:** Python 3.11+, PySide6 (Qt6), pywin32, psutil, pytest, pytest-qt.

## Global Constraints

- Config file format: JSON (see `docs/superpowers/specs/2026-08-08-windows-service-control-design.md` for schema).
- Elevation: app self-elevates via UAC relaunch on startup if not already admin (Windows only).
- Bulk actions (Stop All/Start All/Restart All) require a confirmation dialog; individual per-row actions do not.
- Bulk actions process services sequentially in config order.
- Kill-by-PID timeout defaults from `kill_timeout_seconds` (global), overridable per-service.
- Logs go to both the in-app log pane and an append-only log file (`log_file` from config).
- `pywin32` and Windows-only APIs (`ctypes.windll`) must be **lazily imported inside functions**, never at module top level, so the rest of the codebase remains importable and testable on non-Windows machines.
- GUI tests (`pytest-qt`) run headless: set `QT_QPA_PLATFORM=offscreen` before running any test file that imports `PySide6.QtWidgets`. If the execution environment lacks Qt runtime libraries entirely (import of `PySide6` fails outright), stop and flag this rather than skipping the TDD steps — do not write untested GUI code as a workaround.
- All new Python modules live at the project root or under `ui/`/`tests/` as laid out in the file structure below; no other locations.

---

## File Structure

```
stool/
  config.json               # sample/default config (Task 8)
  requirements.txt          # Task 8
  requirements-dev.txt      # Task 8
  README.md                 # Task 8
  conftest.py                # empty, ensures project root on sys.path for tests (Task 1)
  main.py                    # entry point: elevation, bootstrap (Task 7)
  config.py                  # config loading/validation (Task 1)
  service_manager.py         # ServiceBackend abstraction + Windows impl (Task 2)
  logger.py                  # logging setup + Qt log emitter (Task 3)
  controller.py               # ServiceController: business logic (Task 4)
  worker.py                   # QThread workers wrapping controller calls (Task 5)
  ui/
    __init__.py
    main_window.py            # MainWindow: table, buttons, log pane (Task 6)
  tests/
    __init__.py
    test_config.py
    test_service_manager.py
    test_logger.py
    test_controller.py
    test_worker.py
    test_main_window.py
    test_main.py
```

---

### Task 1: Configuration loader

**Files:**
- Create: `conftest.py`
- Create: `config.py`
- Test: `tests/__init__.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces: `config.ConfigError(Exception)`; `config.ServiceConfig` dataclass (`name: str`, `display_name: str`, `kill_timeout_seconds: Optional[int] = None`); `config.AppConfig` dataclass (`kill_timeout_seconds: int`, `poll_interval_seconds: int`, `log_file: str`, `services: List[ServiceConfig]`); `config.load_config(path: str) -> AppConfig`.

- [ ] **Step 1: Create empty root conftest.py and tests package**

`conftest.py` (repo root, empty file — its presence plus `tests/__init__.py` makes pytest add the project root to `sys.path` so test modules can `import config` etc.):

```python
```

`tests/__init__.py`:

```python
```

- [ ] **Step 2: Write the failing tests**

`tests/test_config.py`:

```python
import json
import pytest

from config import load_config, ConfigError, AppConfig, ServiceConfig


def write_config(tmp_path, data):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(data))
    return str(path)


def test_load_config_valid(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [
            {"name": "Spooler", "display_name": "Print Spooler"},
            {"name": "MyCustomSvc", "display_name": "My Custom Service", "kill_timeout_seconds": 10},
        ],
    })

    result = load_config(path)

    assert result == AppConfig(
        kill_timeout_seconds=30,
        poll_interval_seconds=2,
        log_file="service_control.log",
        services=[
            ServiceConfig(name="Spooler", display_name="Print Spooler", kill_timeout_seconds=None),
            ServiceConfig(name="MyCustomSvc", display_name="My Custom Service", kill_timeout_seconds=10),
        ],
    )


def test_load_config_display_name_defaults_to_name(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
    })

    result = load_config(path)

    assert result.services[0].display_name == "Spooler"


def test_load_config_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(str(tmp_path / "does_not_exist.json"))


def test_load_config_invalid_json(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{not valid json")

    with pytest.raises(ConfigError, match="invalid JSON"):
        load_config(str(path))


def test_load_config_missing_required_top_level_field(tmp_path):
    path = write_config(tmp_path, {
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
    })

    with pytest.raises(ConfigError, match="kill_timeout_seconds"):
        load_config(path)


def test_load_config_empty_services_list(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [],
    })

    with pytest.raises(ConfigError, match="services"):
        load_config(path)


def test_load_config_service_missing_name(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [{"display_name": "No Name Here"}],
    })

    with pytest.raises(ConfigError, match="name"):
        load_config(path)
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `pytest tests/test_config.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'config'` (or import error), since `config.py` doesn't exist yet.

- [ ] **Step 4: Write minimal implementation**

`config.py`:

```python
import json
import os
from dataclasses import dataclass
from typing import List, Optional


class ConfigError(Exception):
    pass


@dataclass
class ServiceConfig:
    name: str
    display_name: str
    kill_timeout_seconds: Optional[int] = None


@dataclass
class AppConfig:
    kill_timeout_seconds: int
    poll_interval_seconds: int
    log_file: str
    services: List[ServiceConfig]


_REQUIRED_TOP_LEVEL_FIELDS = ("kill_timeout_seconds", "poll_interval_seconds", "log_file", "services")


def load_config(path: str) -> AppConfig:
    if not os.path.isfile(path):
        raise ConfigError(f"Config file not found: {path}")

    with open(path, "r", encoding="utf-8") as f:
        try:
            raw = json.load(f)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"Config file contains invalid JSON: {exc}") from exc

    for field in _REQUIRED_TOP_LEVEL_FIELDS:
        if field not in raw:
            raise ConfigError(f"Config is missing required field: {field}")

    if not raw["services"]:
        raise ConfigError("Config 'services' list must not be empty")

    services = []
    for i, entry in enumerate(raw["services"]):
        if "name" not in entry:
            raise ConfigError(f"Service at index {i} is missing required field: name")
        services.append(ServiceConfig(
            name=entry["name"],
            display_name=entry.get("display_name", entry["name"]),
            kill_timeout_seconds=entry.get("kill_timeout_seconds"),
        ))

    return AppConfig(
        kill_timeout_seconds=raw["kill_timeout_seconds"],
        poll_interval_seconds=raw["poll_interval_seconds"],
        log_file=raw["log_file"],
        services=services,
    )
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `pytest tests/test_config.py -v`
Expected: PASS (7 tests)

- [ ] **Step 6: Commit**

```bash
git add conftest.py config.py tests/__init__.py tests/test_config.py
git commit -m "feat: add JSON config loader with validation"
```

---

### Task 2: Service backend abstraction

**Files:**
- Create: `service_manager.py`
- Test: `tests/test_service_manager.py`

**Interfaces:**
- Consumes: nothing from earlier tasks.
- Produces: `service_manager.ServiceStatus(str, Enum)` with values `RUNNING`, `STOPPED`, `START_PENDING`, `STOP_PENDING`, `NOT_INSTALLED`, `UNKNOWN`; `service_manager.ServiceInfo` dataclass (`name: str`, `status: ServiceStatus`, `pid: Optional[int]`); `service_manager.ServiceBackend` base class with `query_status(name) -> ServiceInfo`, `start(name) -> None`, `stop(name) -> None`, `kill_pid(pid) -> None`; `service_manager.WindowsServiceBackend(ServiceBackend)`.

- [ ] **Step 1: Write the failing tests**

`tests/test_service_manager.py`:

```python
import sys
import types
import pytest

from service_manager import ServiceInfo, ServiceStatus, WindowsServiceBackend


class FakePywintypesError(Exception):
    def __init__(self, winerror, funcname="", strerror=""):
        super().__init__(strerror or funcname)
        self.winerror = winerror


@pytest.fixture
def fake_win32(monkeypatch):
    """Installs fake win32serviceutil/win32service/pywintypes modules into sys.modules
    so WindowsServiceBackend (which imports them lazily) can be exercised without
    pywin32 actually being installed."""
    fake_win32service = types.SimpleNamespace(
        SERVICE_STOPPED=1,
        SERVICE_START_PENDING=2,
        SERVICE_STOP_PENDING=3,
        SERVICE_RUNNING=4,
    )
    fake_pywintypes = types.SimpleNamespace(error=FakePywintypesError)
    fake_win32serviceutil = types.SimpleNamespace(
        QueryServiceStatusEx=None,  # set per-test
        StartService=None,
        StopService=None,
    )
    monkeypatch.setitem(sys.modules, "win32service", fake_win32service)
    monkeypatch.setitem(sys.modules, "pywintypes", fake_pywintypes)
    monkeypatch.setitem(sys.modules, "win32serviceutil", fake_win32serviceutil)
    return types.SimpleNamespace(
        win32service=fake_win32service,
        pywintypes=fake_pywintypes,
        win32serviceutil=fake_win32serviceutil,
    )


def test_query_status_running(fake_win32):
    fake_win32.win32serviceutil.QueryServiceStatusEx = lambda name: {
        "CurrentState": fake_win32.win32service.SERVICE_RUNNING,
        "ProcessId": 4210,
    }

    backend = WindowsServiceBackend()
    info = backend.query_status("Spooler")

    assert info == ServiceInfo(name="Spooler", status=ServiceStatus.RUNNING, pid=4210)


def test_query_status_stopped_has_no_pid(fake_win32):
    fake_win32.win32serviceutil.QueryServiceStatusEx = lambda name: {
        "CurrentState": fake_win32.win32service.SERVICE_STOPPED,
        "ProcessId": 0,
    }

    backend = WindowsServiceBackend()
    info = backend.query_status("Spooler")

    assert info == ServiceInfo(name="Spooler", status=ServiceStatus.STOPPED, pid=None)


def test_query_status_pending_states(fake_win32):
    fake_win32.win32serviceutil.QueryServiceStatusEx = lambda name: {
        "CurrentState": fake_win32.win32service.SERVICE_STOP_PENDING,
        "ProcessId": 4210,
    }

    backend = WindowsServiceBackend()
    info = backend.query_status("Spooler")

    assert info.status == ServiceStatus.STOP_PENDING


def test_query_status_not_installed(fake_win32):
    def raise_not_found(name):
        raise fake_win32.pywintypes.error(1060, "OpenService", "service does not exist")

    fake_win32.win32serviceutil.QueryServiceStatusEx = raise_not_found

    backend = WindowsServiceBackend()
    info = backend.query_status("NoSuchService")

    assert info == ServiceInfo(name="NoSuchService", status=ServiceStatus.NOT_INSTALLED, pid=None)


def test_query_status_reraises_other_errors(fake_win32):
    def raise_other(name):
        raise fake_win32.pywintypes.error(5, "OpenService", "access denied")

    fake_win32.win32serviceutil.QueryServiceStatusEx = raise_other

    backend = WindowsServiceBackend()
    with pytest.raises(fake_win32.pywintypes.error):
        backend.query_status("Spooler")


def test_start_calls_win32_start_service(fake_win32):
    calls = []
    fake_win32.win32serviceutil.StartService = lambda name: calls.append(name)

    backend = WindowsServiceBackend()
    backend.start("Spooler")

    assert calls == ["Spooler"]


def test_stop_calls_win32_stop_service(fake_win32):
    calls = []
    fake_win32.win32serviceutil.StopService = lambda name: calls.append(name)

    backend = WindowsServiceBackend()
    backend.stop("Spooler")

    assert calls == ["Spooler"]


def test_kill_pid_calls_psutil(monkeypatch):
    killed = []

    class FakeProcess:
        def __init__(self, pid):
            killed.append(pid)

        def kill(self):
            killed.append("killed")

    fake_psutil = types.SimpleNamespace(Process=FakeProcess)
    monkeypatch.setitem(sys.modules, "psutil", fake_psutil)

    backend = WindowsServiceBackend()
    backend.kill_pid(4210)

    assert killed == [4210, "killed"]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_service_manager.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'service_manager'`.

- [ ] **Step 3: Write minimal implementation**

`service_manager.py`:

```python
from dataclasses import dataclass
from enum import Enum
from typing import Optional


class ServiceStatus(str, Enum):
    RUNNING = "Running"
    STOPPED = "Stopped"
    START_PENDING = "Starting"
    STOP_PENDING = "Stopping"
    NOT_INSTALLED = "Not Installed"
    UNKNOWN = "Unknown"


@dataclass
class ServiceInfo:
    name: str
    status: ServiceStatus
    pid: Optional[int]


class ServiceBackend:
    def query_status(self, name: str) -> ServiceInfo:
        raise NotImplementedError

    def start(self, name: str) -> None:
        raise NotImplementedError

    def stop(self, name: str) -> None:
        raise NotImplementedError

    def kill_pid(self, pid: int) -> None:
        raise NotImplementedError


_SERVICE_NOT_FOUND_WINERROR = 1060


class WindowsServiceBackend(ServiceBackend):
    def query_status(self, name: str) -> ServiceInfo:
        import win32serviceutil
        import win32service
        import pywintypes

        try:
            status = win32serviceutil.QueryServiceStatusEx(name)
        except pywintypes.error as exc:
            if exc.winerror == _SERVICE_NOT_FOUND_WINERROR:
                return ServiceInfo(name=name, status=ServiceStatus.NOT_INSTALLED, pid=None)
            raise

        state = status["CurrentState"]
        state_map = {
            win32service.SERVICE_RUNNING: ServiceStatus.RUNNING,
            win32service.SERVICE_STOPPED: ServiceStatus.STOPPED,
            win32service.SERVICE_START_PENDING: ServiceStatus.START_PENDING,
            win32service.SERVICE_STOP_PENDING: ServiceStatus.STOP_PENDING,
        }
        mapped_status = state_map.get(state, ServiceStatus.UNKNOWN)
        pid = status.get("ProcessId") or None
        if mapped_status != ServiceStatus.RUNNING:
            pid = None
        return ServiceInfo(name=name, status=mapped_status, pid=pid)

    def start(self, name: str) -> None:
        import win32serviceutil
        win32serviceutil.StartService(name)

    def stop(self, name: str) -> None:
        import win32serviceutil
        win32serviceutil.StopService(name)

    def kill_pid(self, pid: int) -> None:
        import psutil
        psutil.Process(pid).kill()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_service_manager.py -v`
Expected: PASS (8 tests)

- [ ] **Step 5: Commit**

```bash
git add service_manager.py tests/test_service_manager.py
git commit -m "feat: add ServiceBackend abstraction and Windows SCM implementation"
```

---

### Task 3: Logging setup

**Files:**
- Create: `logger.py`
- Test: `tests/test_logger.py`

**Interfaces:**
- Consumes: nothing from earlier tasks (standalone).
- Produces: `logger.QtLogEmitter(QObject)` with signal `log_emitted: Signal(str)`; `logger.setup_logging(log_file: str) -> QtLogEmitter`. Logger name used internally: `"service_control"` (retrieved via `logging.getLogger("service_control")` by later tasks).

- [ ] **Step 1: Write the failing tests**

`tests/test_logger.py`:

```python
import logging
import os

import pytest

QT_AVAILABLE = True
try:
    from PySide6.QtWidgets import QApplication
except Exception:
    QT_AVAILABLE = False

from logger import setup_logging


@pytest.fixture(autouse=True)
def _qapp():
    if not QT_AVAILABLE:
        pytest.skip("PySide6 not importable in this environment")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(autouse=True)
def _clean_logger():
    yield
    logger = logging.getLogger("service_control")
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()


def test_setup_logging_writes_to_file(tmp_path):
    log_file = str(tmp_path / "app.log")
    setup_logging(log_file)

    logging.getLogger("service_control").info("hello world")

    with open(log_file) as f:
        content = f.read()
    assert "hello world" in content


def test_setup_logging_emits_qt_signal(tmp_path):
    log_file = str(tmp_path / "app.log")
    emitter = setup_logging(log_file)

    received = []
    emitter.log_emitted.connect(received.append)

    logging.getLogger("service_control").info("signal test")

    assert len(received) == 1
    assert "signal test" in received[0]


def test_setup_logging_includes_timestamp(tmp_path):
    log_file = str(tmp_path / "app.log")
    emitter = setup_logging(log_file)

    received = []
    emitter.log_emitted.connect(received.append)
    logging.getLogger("service_control").info("timestamped")

    # HH:MM:SS format somewhere in the line, before the message
    import re
    assert re.search(r"\d{2}:\d{2}:\d{2}", received[0])
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `QT_QPA_PLATFORM=offscreen pytest tests/test_logger.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'logger'`. If instead every test errors with an import failure for `PySide6`, stop and report — that means this environment cannot run Qt at all, per the Global Constraints note.

- [ ] **Step 3: Write minimal implementation**

`logger.py`:

```python
import logging

from PySide6.QtCore import QObject, Signal


class QtLogEmitter(QObject):
    log_emitted = Signal(str)


class _QtLogHandler(logging.Handler):
    def __init__(self, emitter: QtLogEmitter):
        super().__init__()
        self._emitter = emitter

    def emit(self, record: logging.LogRecord) -> None:
        msg = self.format(record)
        self._emitter.log_emitted.emit(msg)


def setup_logging(log_file: str) -> QtLogEmitter:
    logger = logging.getLogger("service_control")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    formatter = logging.Formatter("%(asctime)s  %(message)s", datefmt="%H:%M:%S")

    file_handler = logging.FileHandler(log_file)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    emitter = QtLogEmitter()
    qt_handler = _QtLogHandler(emitter)
    qt_handler.setFormatter(formatter)
    logger.addHandler(qt_handler)

    return emitter
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `QT_QPA_PLATFORM=offscreen pytest tests/test_logger.py -v`
Expected: PASS (3 tests), or a clear skip if PySide6 is unavailable in this environment.

- [ ] **Step 5: Commit**

```bash
git add logger.py tests/test_logger.py
git commit -m "feat: add logging setup with file output and Qt signal emitter"
```

---

### Task 4: Service controller (business logic)

**Files:**
- Create: `controller.py`
- Test: `tests/test_controller.py`

**Interfaces:**
- Consumes: `config.ServiceConfig` (Task 1); `service_manager.ServiceBackend`, `service_manager.ServiceInfo`, `service_manager.ServiceStatus` (Task 2).
- Produces: `controller.ActionResult` dataclass (`service_name: str`, `action: str`, `success: bool`, `message: str`); `controller.ServiceController` with constructor `(backend, default_kill_timeout: int, logger: logging.Logger, sleep_func=time.sleep, time_func=time.monotonic, wait_poll_interval: float = 0.5)` and methods `poll_all(services) -> Dict[str, ServiceInfo]`, `start_service(svc) -> ActionResult`, `stop_service(svc) -> ActionResult`, `restart_service(svc) -> ActionResult`, `start_all(services) -> List[ActionResult]`, `stop_all(services) -> List[ActionResult]`, `restart_all(services) -> List[ActionResult]`.

- [ ] **Step 1: Write the failing tests**

`tests/test_controller.py`:

```python
import logging
import pytest

from config import ServiceConfig
from service_manager import ServiceBackend, ServiceInfo, ServiceStatus
from controller import ServiceController, ActionResult


class FakeBackend(ServiceBackend):
    """Test double. `status_sequence[name]` is a list of ServiceInfo popped on
    each query_status call for that service; the last entry repeats once exhausted."""

    def __init__(self):
        self.status_sequence = {}
        self.start_calls = []
        self.stop_calls = []
        self.killed_pids = []
        self.raise_on_query = {}

    def query_status(self, name):
        if name in self.raise_on_query:
            raise self.raise_on_query[name]
        seq = self.status_sequence[name]
        if len(seq) > 1:
            return seq.pop(0)
        return seq[0]

    def start(self, name):
        self.start_calls.append(name)

    def stop(self, name):
        self.stop_calls.append(name)

    def kill_pid(self, pid):
        self.killed_pids.append(pid)


class FakeClock:
    """Deterministic clock: each call to now() advances by `step`."""

    def __init__(self, step=1.0):
        self.value = 0.0
        self.step = step

    def now(self):
        self.value += self.step
        return self.value


def make_controller(backend, default_kill_timeout=30, clock=None):
    clock = clock or FakeClock()
    logger = logging.getLogger("test_controller")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    return ServiceController(
        backend=backend,
        default_kill_timeout=default_kill_timeout,
        logger=logger,
        sleep_func=lambda seconds: None,
        time_func=clock.now,
        wait_poll_interval=0.1,
    )


SVC = ServiceConfig(name="Spooler", display_name="Print Spooler")


def test_poll_all_returns_status_per_service():
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, 100)]
    controller = make_controller(backend)

    result = controller.poll_all([SVC])

    assert result == {"Spooler": ServiceInfo("Spooler", ServiceStatus.RUNNING, 100)}


def test_poll_all_handles_backend_exception():
    backend = FakeBackend()
    backend.raise_on_query["Spooler"] = RuntimeError("boom")
    controller = make_controller(backend)

    result = controller.poll_all([SVC])

    assert result["Spooler"].status == ServiceStatus.UNKNOWN


def test_poll_all_logs_not_installed_once(caplog):
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.NOT_INSTALLED, None)]
    controller = make_controller(backend)

    with caplog.at_level(logging.WARNING, logger="test_controller"):
        controller.poll_all([SVC])
        controller.poll_all([SVC])

    not_installed_logs = [r for r in caplog.records if "not installed" in r.message]
    assert len(not_installed_logs) == 1


def test_start_service_success():
    backend = FakeBackend()
    controller = make_controller(backend)

    result = controller.start_service(SVC)

    assert result == ActionResult("Spooler", "start", True, "started")
    assert backend.start_calls == ["Spooler"]


def test_start_service_failure():
    backend = FakeBackend()
    backend.start = lambda name: (_ for _ in ()).throw(RuntimeError("access denied"))
    controller = make_controller(backend)

    result = controller.start_service(SVC)

    assert result.success is False
    assert "access denied" in result.message


def test_stop_service_success_immediate():
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.STOPPED, None)]
    controller = make_controller(backend)

    result = controller.stop_service(SVC)

    assert result == ActionResult("Spooler", "stop", True, "stopped")
    assert backend.killed_pids == []


def test_stop_service_timeout_kills_pid():
    backend = FakeBackend()
    # Always reports running with a pid, never transitions to stopped -> timeout path.
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210)]
    clock = FakeClock(step=5.0)  # advances fast so the loop hits the deadline quickly
    controller = make_controller(backend, default_kill_timeout=10, clock=clock)

    result = controller.stop_service(SVC)

    assert backend.killed_pids == [4210]
    assert result.success is True
    assert "killed PID 4210" in result.message


def test_stop_service_timeout_no_pid_no_kill():
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, None)]
    clock = FakeClock(step=5.0)
    controller = make_controller(backend, default_kill_timeout=10, clock=clock)

    result = controller.stop_service(SVC)

    assert backend.killed_pids == []
    assert result.success is False
    assert "no PID known" in result.message


def test_stop_service_uses_per_service_timeout_override():
    svc = ServiceConfig(name="Spooler", display_name="Print Spooler", kill_timeout_seconds=1)
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210)]
    clock = FakeClock(step=5.0)
    controller = make_controller(backend, default_kill_timeout=999, clock=clock)

    controller.stop_service(svc)

    # With a 999s default the loop would spin many iterations; with the 1s override
    # and a 5s clock step it kills almost immediately.
    assert backend.killed_pids == [4210]


def test_restart_service_stops_then_starts():
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.STOPPED, None)]
    controller = make_controller(backend)

    result = controller.restart_service(SVC)

    assert backend.stop_calls == ["Spooler"]
    assert backend.start_calls == ["Spooler"]
    assert result == ActionResult("Spooler", "restart", True, "started")


def test_restart_service_skips_start_if_stop_fails():
    backend = FakeBackend()
    backend.stop = lambda name: (_ for _ in ()).throw(RuntimeError("nope"))
    controller = make_controller(backend)

    result = controller.restart_service(SVC)

    assert backend.start_calls == []
    assert result.success is False
    assert result.action == "restart"


def test_stop_all_processes_sequentially_and_continues_after_failure():
    svc_a = ServiceConfig(name="A", display_name="A")
    svc_b = ServiceConfig(name="B", display_name="B")
    backend = FakeBackend()
    backend.status_sequence["A"] = [ServiceInfo("A", ServiceStatus.RUNNING, None)]  # times out, no pid -> failure
    backend.status_sequence["B"] = [ServiceInfo("B", ServiceStatus.STOPPED, None)]
    clock = FakeClock(step=5.0)
    controller = make_controller(backend, default_kill_timeout=1, clock=clock)

    results = controller.stop_all([svc_a, svc_b])

    assert [r.service_name for r in results] == ["A", "B"]
    assert results[0].success is False
    assert results[1].success is True
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_controller.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'controller'`.

- [ ] **Step 3: Write minimal implementation**

`controller.py`:

```python
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from config import ServiceConfig
from service_manager import ServiceBackend, ServiceInfo, ServiceStatus


@dataclass
class ActionResult:
    service_name: str
    action: str
    success: bool
    message: str


class ServiceController:
    def __init__(
        self,
        backend: ServiceBackend,
        default_kill_timeout: int,
        logger,
        sleep_func: Callable[[float], None] = time.sleep,
        time_func: Callable[[], float] = time.monotonic,
        wait_poll_interval: float = 0.5,
    ):
        self._backend = backend
        self._default_kill_timeout = default_kill_timeout
        self._logger = logger
        self._sleep = sleep_func
        self._time = time_func
        self._wait_poll_interval = wait_poll_interval
        self._not_installed_logged = set()

    def poll_all(self, services: List[ServiceConfig]) -> Dict[str, ServiceInfo]:
        result = {}
        for svc in services:
            try:
                info = self._backend.query_status(svc.name)
            except Exception as exc:
                self._logger.error(f"{svc.display_name}: status query failed: {exc}")
                info = ServiceInfo(name=svc.name, status=ServiceStatus.UNKNOWN, pid=None)

            if info.status == ServiceStatus.NOT_INSTALLED:
                if svc.name not in self._not_installed_logged:
                    self._logger.warning(f"{svc.display_name}: service not installed")
                    self._not_installed_logged.add(svc.name)
            else:
                self._not_installed_logged.discard(svc.name)

            result[svc.name] = info
        return result

    def start_service(self, svc: ServiceConfig) -> ActionResult:
        self._logger.info(f"{svc.display_name}: start requested")
        try:
            self._backend.start(svc.name)
        except Exception as exc:
            self._logger.error(f"{svc.display_name}: start failed: {exc}")
            return ActionResult(svc.name, "start", False, str(exc))
        self._logger.info(f"{svc.display_name}: started")
        return ActionResult(svc.name, "start", True, "started")

    def stop_service(self, svc: ServiceConfig) -> ActionResult:
        self._logger.info(f"{svc.display_name}: stop requested")
        timeout = svc.kill_timeout_seconds if svc.kill_timeout_seconds is not None else self._default_kill_timeout

        try:
            self._backend.stop(svc.name)
        except Exception as exc:
            self._logger.error(f"{svc.display_name}: stop failed: {exc}")
            return ActionResult(svc.name, "stop", False, str(exc))

        deadline = self._time() + timeout
        info = self._backend.query_status(svc.name)
        while info.status != ServiceStatus.STOPPED and self._time() < deadline:
            self._sleep(self._wait_poll_interval)
            info = self._backend.query_status(svc.name)

        if info.status == ServiceStatus.STOPPED:
            self._logger.info(f"{svc.display_name}: stopped")
            return ActionResult(svc.name, "stop", True, "stopped")

        if info.pid:
            try:
                self._backend.kill_pid(info.pid)
            except Exception as exc:
                self._logger.error(f"{svc.display_name}: kill failed: {exc}")
                return ActionResult(svc.name, "stop", False, f"kill failed: {exc}")
            self._logger.info(f"{svc.display_name}: did not stop gracefully, killed PID {info.pid}")
            return ActionResult(svc.name, "stop", True, f"killed PID {info.pid}")

        self._logger.error(f"{svc.display_name}: did not stop and no PID known, cannot kill")
        return ActionResult(svc.name, "stop", False, "did not stop, no PID known, cannot kill")

    def restart_service(self, svc: ServiceConfig) -> ActionResult:
        stop_result = self.stop_service(svc)
        if not stop_result.success:
            return ActionResult(svc.name, "restart", False, f"stop failed: {stop_result.message}")
        start_result = self.start_service(svc)
        return ActionResult(svc.name, "restart", start_result.success, start_result.message)

    def start_all(self, services: List[ServiceConfig]) -> List[ActionResult]:
        return [self.start_service(svc) for svc in services]

    def stop_all(self, services: List[ServiceConfig]) -> List[ActionResult]:
        return [self.stop_service(svc) for svc in services]

    def restart_all(self, services: List[ServiceConfig]) -> List[ActionResult]:
        return [self.restart_service(svc) for svc in services]
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_controller.py -v`
Expected: PASS (13 tests)

- [ ] **Step 5: Commit**

```bash
git add controller.py tests/test_controller.py
git commit -m "feat: add ServiceController with stop-then-kill and bulk action logic"
```

---

### Task 5: Background workers

**Files:**
- Create: `worker.py`
- Test: `tests/test_worker.py`

**Interfaces:**
- Consumes: `controller.ServiceController`, `controller.ActionResult` (Task 4); `config.ServiceConfig` (Task 1); `service_manager.ServiceInfo` (Task 2).
- Produces: `worker.PollWorker(QThread)` — constructor `(controller, services: List[ServiceConfig], parent=None)`, signal `poll_finished: Signal(dict)`, method `run()`. `worker.ActionWorker(QThread)` — constructor `(action_func: Callable[[], object], parent=None)`, signal `action_finished: Signal(object)`, method `run()`.

- [ ] **Step 1: Write the failing tests**

`tests/test_worker.py`:

```python
import os
import pytest

QT_AVAILABLE = True
try:
    from PySide6.QtWidgets import QApplication
except Exception:
    QT_AVAILABLE = False

from config import ServiceConfig
from service_manager import ServiceInfo, ServiceStatus
from controller import ActionResult
from worker import PollWorker, ActionWorker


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


def test_action_worker_supports_bulk_list_result():
    expected = [ActionResult("A", "stop", True, "stopped"), ActionResult("B", "stop", True, "stopped")]
    worker = ActionWorker(lambda: expected)

    received = []
    worker.action_finished.connect(received.append)
    worker.run()

    assert received == [expected]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `QT_QPA_PLATFORM=offscreen pytest tests/test_worker.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'worker'`.

- [ ] **Step 3: Write minimal implementation**

`worker.py`:

```python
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
        result = self._action_func()
        self.action_finished.emit(result)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `QT_QPA_PLATFORM=offscreen pytest tests/test_worker.py -v`
Expected: PASS (3 tests)

- [ ] **Step 5: Commit**

```bash
git add worker.py tests/test_worker.py
git commit -m "feat: add QThread workers for polling and service actions"
```

---

### Task 6: Main window UI

**Files:**
- Create: `ui/__init__.py`
- Create: `ui/main_window.py`
- Test: `tests/test_main_window.py`

**Interfaces:**
- Consumes: `config.AppConfig`, `config.ServiceConfig` (Task 1); `service_manager.ServiceInfo`, `service_manager.ServiceStatus` (Task 2); `logger.QtLogEmitter` (Task 3); `controller.ServiceController`, `controller.ActionResult` (Task 4); `worker.PollWorker`, `worker.ActionWorker` (Task 5).
- Produces: `ui.main_window.MainWindow(QMainWindow)` — constructor `(app_config: AppConfig, controller: ServiceController, log_emitter: QtLogEmitter, parent=None)`. Notable attributes used in tests: `self.table` (QTableWidget), `self.log_view` (QPlainTextEdit), `self.stop_all_button`, `self.start_all_button`, `self.restart_all_button`, `self.refresh_button` (QPushButton). Column order: 0=Service Name, 1=PID, 2=Status, 3=Actions.

- [ ] **Step 1: Write the failing tests**

`tests/test_main_window.py`:

```python
import os
import pytest

QT_AVAILABLE = True
try:
    from PySide6.QtWidgets import QApplication, QMessageBox
except Exception:
    QT_AVAILABLE = False

from config import AppConfig, ServiceConfig
from service_manager import ServiceInfo, ServiceStatus
from controller import ActionResult
from logger import QtLogEmitter


@pytest.fixture(autouse=True)
def _qapp():
    if not QT_AVAILABLE:
        pytest.skip("PySide6 not importable in this environment")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    yield app


class StubController:
    def __init__(self):
        self.poll_result = {}
        self.stop_calls = []
        self.stop_all_calls = []

    def poll_all(self, services):
        return dict(self.poll_result)

    def stop_service(self, svc):
        self.stop_calls.append(svc.name)
        return ActionResult(svc.name, "stop", True, "stopped")

    def start_service(self, svc):
        return ActionResult(svc.name, "start", True, "started")

    def restart_service(self, svc):
        return ActionResult(svc.name, "restart", True, "started")

    def stop_all(self, services):
        self.stop_all_calls.append([s.name for s in services])
        return [ActionResult(s.name, "stop", True, "stopped") for s in services]

    def start_all(self, services):
        return [ActionResult(s.name, "start", True, "started") for s in services]

    def restart_all(self, services):
        return [ActionResult(s.name, "restart", True, "started") for s in services]


def make_app_config():
    return AppConfig(
        kill_timeout_seconds=30,
        poll_interval_seconds=2,
        log_file="unused.log",
        services=[
            ServiceConfig(name="Spooler", display_name="Print Spooler"),
            ServiceConfig(name="MyCustomSvc", display_name="My Custom Service"),
        ],
    )


def test_table_populated_from_config(qtbot):
    from ui.main_window import MainWindow

    app_config = make_app_config()
    window = MainWindow(app_config, StubController(), QtLogEmitter())
    qtbot.addWidget(window)

    assert window.table.rowCount() == 2
    assert window.table.item(0, 0).text() == "Print Spooler"
    assert window.table.item(1, 0).text() == "My Custom Service"


def test_poll_result_updates_pid_and_status_columns(qtbot):
    from ui.main_window import MainWindow

    app_config = make_app_config()
    controller = StubController()
    controller.poll_result = {
        "Spooler": ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210),
        "MyCustomSvc": ServiceInfo("MyCustomSvc", ServiceStatus.STOPPED, None),
    }
    window = MainWindow(app_config, controller, QtLogEmitter())
    qtbot.addWidget(window)

    window.refresh_button.click()
    qtbot.waitUntil(lambda: window.table.item(0, 1).text() == "4210", timeout=2000)

    assert window.table.item(0, 2).text() == "Running"
    assert window.table.item(1, 1).text() == "—"
    assert window.table.item(1, 2).text() == "Stopped"


def test_log_emitter_appends_to_log_view(qtbot):
    from ui.main_window import MainWindow

    app_config = make_app_config()
    emitter = QtLogEmitter()
    window = MainWindow(app_config, StubController(), emitter)
    qtbot.addWidget(window)

    emitter.log_emitted.emit("12:00:00  Spooler: stop requested")

    assert "Spooler: stop requested" in window.log_view.toPlainText()


def test_row_stop_button_calls_controller_and_refreshes(qtbot):
    from ui.main_window import MainWindow

    app_config = make_app_config()
    controller = StubController()
    window = MainWindow(app_config, controller, QtLogEmitter())
    qtbot.addWidget(window)

    stop_button = window.table.cellWidget(0, 3).findChild(object, "stop_button")
    stop_button.click()

    qtbot.waitUntil(lambda: controller.stop_calls == ["Spooler"], timeout=2000)


def test_stop_all_button_shows_confirmation_and_calls_controller(qtbot, monkeypatch):
    from ui.main_window import MainWindow

    app_config = make_app_config()
    controller = StubController()
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    window = MainWindow(app_config, controller, QtLogEmitter())
    qtbot.addWidget(window)

    window.stop_all_button.click()

    qtbot.waitUntil(lambda: controller.stop_all_calls == [["Spooler", "MyCustomSvc"]], timeout=2000)


def test_stop_all_button_cancelled_does_not_call_controller(qtbot, monkeypatch):
    from ui.main_window import MainWindow

    app_config = make_app_config()
    controller = StubController()
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.StandardButton.No))
    window = MainWindow(app_config, controller, QtLogEmitter())
    qtbot.addWidget(window)

    window.stop_all_button.click()

    assert controller.stop_all_calls == []
```

Note: this task requires the `pytest-qt` plugin (provides the `qtbot` fixture) — installed in Task 8's `requirements-dev.txt`, but must be installed before running these tests: `pip install pytest-qt`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `pip install pytest-qt && QT_QPA_PLATFORM=offscreen pytest tests/test_main_window.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'ui'` (or `ui.main_window`).

- [ ] **Step 3: Write minimal implementation**

`ui/__init__.py`:

```python
```

`ui/main_window.py`:

```python
from typing import Dict, List

from PySide6.QtCore import Qt, QTimer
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

        action_func = {
            "stop": lambda: self._controller.stop_all(self._services),
            "start": lambda: self._controller.start_all(self._services),
            "restart": lambda: self._controller.restart_all(self._services),
        }[action]

        worker = ActionWorker(action_func)
        worker.action_finished.connect(self._on_bulk_action_finished)
        self._workers.append(worker)
        worker.start()

    def _on_bulk_action_finished(self, results: List[ActionResult]) -> None:
        self._busy_services.clear()
        self._start_poll()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `QT_QPA_PLATFORM=offscreen pytest tests/test_main_window.py -v`
Expected: PASS (6 tests)

- [ ] **Step 5: Commit**

```bash
git add ui/__init__.py ui/main_window.py tests/test_main_window.py
git commit -m "feat: add MainWindow with service table, bulk actions, and log pane"
```

---

### Task 7: Application entry point

**Files:**
- Create: `main.py`
- Test: `tests/test_main.py`

**Interfaces:**
- Consumes: `config.load_config` (Task 1); `service_manager.WindowsServiceBackend` (Task 2); `logger.setup_logging` (Task 3); `controller.ServiceController` (Task 4); `ui.main_window.MainWindow` (Task 6).
- Produces: `main.is_admin() -> bool`; `main.relaunch_as_admin() -> None`; `main.parse_args(argv: List[str]) -> argparse.Namespace` (has `.config: str`); `main.main(argv: Optional[List[str]] = None) -> int`.

- [ ] **Step 1: Write the failing tests**

`tests/test_main.py`:

```python
import os
import sys
import types

import pytest

from main import is_admin, parse_args, main


def test_parse_args_default_config_path():
    args = parse_args([])
    assert args.config == "config.json"


def test_parse_args_custom_config_path():
    args = parse_args(["--config", "custom.json"])
    assert args.config == "custom.json"


def test_is_admin_true_on_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    fake_windll = types.SimpleNamespace(shell32=types.SimpleNamespace(IsUserAnAdmin=lambda: 1))
    import ctypes
    monkeypatch.setattr(ctypes, "windll", fake_windll, raising=False)

    assert is_admin() is True


def test_is_admin_false_on_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    fake_windll = types.SimpleNamespace(shell32=types.SimpleNamespace(IsUserAnAdmin=lambda: 0))
    import ctypes
    monkeypatch.setattr(ctypes, "windll", fake_windll, raising=False)

    assert is_admin() is False


def test_is_admin_false_when_check_raises(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    import ctypes

    class Raising:
        def __getattr__(self, name):
            raise OSError("no windll here")

    monkeypatch.setattr(ctypes, "windll", Raising(), raising=False)

    assert is_admin() is False


def test_main_skips_elevation_check_on_non_windows(monkeypatch, tmp_path):
    """On non-Windows platforms (this dev/test environment), main() must not
    attempt the Windows-only elevation dance, and should proceed straight to
    loading config and building the app."""
    monkeypatch.setattr(sys, "platform", "linux")

    config_path = tmp_path / "config.json"
    config_path.write_text(
        '{"kill_timeout_seconds": 30, "poll_interval_seconds": 2, '
        '"log_file": "%s", "services": [{"name": "Spooler"}]}' % str(tmp_path / "app.log")
    )

    built = {}

    class FakeApp:
        def __init__(self, argv):
            pass

        def exec(self):
            return 0

    class FakeWindow:
        def __init__(self, app_config, controller, log_emitter):
            built["app_config"] = app_config

        def show(self):
            pass

    monkeypatch.setattr("main.QApplication", FakeApp)
    monkeypatch.setattr("main.MainWindow", FakeWindow)

    exit_code = main(["--config", str(config_path)])

    assert exit_code == 0
    assert built["app_config"].services[0].name == "Spooler"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `QT_QPA_PLATFORM=offscreen pytest tests/test_main.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'main'`.

- [ ] **Step 3: Write minimal implementation**

`main.py`:

```python
import argparse
import logging
import sys
from typing import List, Optional

from PySide6.QtWidgets import QApplication

from config import load_config
from controller import ServiceController
from logger import setup_logging
from service_manager import WindowsServiceBackend
from ui.main_window import MainWindow


def is_admin() -> bool:
    import ctypes
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def relaunch_as_admin() -> None:
    import ctypes
    params = " ".join(f'"{a}"' for a in sys.argv[1:])
    ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, f'"{sys.argv[0]}" {params}', None, 1)


def parse_args(argv: List[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Windows Services Control")
    parser.add_argument("--config", default="config.json")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    args = parse_args(argv)

    if sys.platform == "win32" and not is_admin():
        relaunch_as_admin()
        return 0

    app_config = load_config(args.config)
    log_emitter = setup_logging(app_config.log_file)
    logger = logging.getLogger("service_control")
    backend = WindowsServiceBackend()
    controller = ServiceController(backend, app_config.kill_timeout_seconds, logger)

    app = QApplication(sys.argv)
    window = MainWindow(app_config, controller, log_emitter)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `QT_QPA_PLATFORM=offscreen pytest tests/test_main.py -v`
Expected: PASS (6 tests)

- [ ] **Step 5: Commit**

```bash
git add main.py tests/test_main.py
git commit -m "feat: add application entry point with UAC self-elevation"
```

---

### Task 8: Packaging, sample config, and docs

**Files:**
- Create: `requirements.txt`
- Create: `requirements-dev.txt`
- Create: `config.json`
- Create: `README.md`

**Interfaces:**
- Consumes: nothing (final integration/polish task, no code interfaces).

- [ ] **Step 1: Write requirements.txt**

```
PySide6>=6.5
pywin32>=306; sys_platform == "win32"
psutil>=5.9
```

- [ ] **Step 2: Write requirements-dev.txt**

```
-r requirements.txt
pytest>=7.4
pytest-qt>=4.2
```

- [ ] **Step 3: Write sample config.json**

```json
{
  "kill_timeout_seconds": 30,
  "poll_interval_seconds": 2,
  "log_file": "service_control.log",
  "services": [
    { "name": "Spooler", "display_name": "Print Spooler" },
    { "name": "W32Time", "display_name": "Windows Time" }
  ]
}
```

- [ ] **Step 4: Write README.md**

```markdown
# Windows Services Control

A desktop app to monitor and control a fixed set of Windows services: view
live status/PID in a table, start/stop/restart individually or all at once,
with automatic force-kill by PID if a service won't stop gracefully.

## Requirements

- Windows (uses the Windows Service Control Manager and process APIs)
- Python 3.11+

## Setup

```
pip install -r requirements.txt
```

## Configure

Edit `config.json` to list the services you want to control. See the
`services` array: `name` is the actual Windows service name, `display_name`
is optional. `kill_timeout_seconds` and `poll_interval_seconds` are in
seconds; `kill_timeout_seconds` can be overridden per-service.

## Run

```
python main.py
```

The app self-elevates via a UAC prompt on startup if not already running as
administrator, since controlling services requires admin rights.

Use `--config <path>` to point at a config file other than `config.json` in
the current directory.

## Development

```
pip install -r requirements-dev.txt
QT_QPA_PLATFORM=offscreen pytest -v
```
```

- [ ] **Step 5: Commit**

```bash
git add requirements.txt requirements-dev.txt config.json README.md
git commit -m "docs: add requirements, sample config, and README"
```

---

## Self-Review Notes

- **Spec coverage:** config format (Task 1), table with name/PID/status/3 buttons (Task 6), stop/start/restart all buttons with confirmation (Task 6), log window in-app + file (Tasks 3, 6), auto + manual refresh (Task 6), kill-by-PID on stop timeout with per-service override (Task 4), sequential bulk processing (Task 4), self-elevation (Task 7), "Not Installed" handling logged once (Task 4/6) — all covered.
- **Type consistency verified:** `ServiceConfig`/`AppConfig` (Task 1) match usage in `controller.py` (Task 4), `worker.py` (Task 5), `ui/main_window.py` (Task 6), `main.py` (Task 7). `ActionResult` fields (`service_name`, `action`, `success`, `message`) used consistently in controller, worker, and UI tests. `ServiceInfo`/`ServiceStatus` (Task 2) consumed identically by controller and UI.
- **No placeholders:** every step has concrete, runnable code.
