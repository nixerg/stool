# Tracked Processes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a second table to the main window listing ordinary processes the user has chosen to watch, with a live PID, a kill button, and persistence to the config file.

**Architecture:** Processes are modelled as *sources* (an executable path, one config entry) that have zero or more running *instances*. A new `process_manager.py` (backend) and `process_controller.py` (policy) mirror the existing service pair. A self-contained `ui/process_panel.py` widget owns the new table, so `ui/main_window.py` — already 941 lines — grows by wiring only. Both tables refresh on the one existing poll tick.

**Tech Stack:** Python 3.11+, PySide6, psutil, pytest.

**Spec:** `docs/superpowers/specs/2026-08-20-tracked-processes-design.md` — read it before starting. The plan argues from it.

## Global Constraints

- Platform is Windows. `psutil` and `pywin32` are imported **inside methods**, never at module scope, so modules import on machines without them and tests can inject fakes via `monkeypatch.setitem(sys.modules, "psutil", fake)`.
- Path identity is `os.path.normcase(os.path.normpath(p))`. Compare normalised, **store the original string**.
- Instances within a group are ordered by `create_time`, never by PID. Windows reuses PIDs.
- `processes` and `add_process_window` are **optional** config keys. Every config written before this feature must still load.
- Existing tests must keep passing unchanged, except `tests/test_worker.py` (Task 9) and `tests/test_main_window.py` (Task 10), which are updated by the tasks that change what they cover.
- Processes never take part in Stop All / Start All / Restart All.
- No `svchost.exe` guard on process kills. That guard stays on the service path only.
- Run tests from PowerShell as `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest <path> -v` (bash: `QT_QPA_PLATFORM=offscreen pytest <path> -v`).
- Commit after every task.

---

### Task 1: Process domain module

**Files:**
- Create: `process_manager.py`
- Test: `tests/test_process_manager.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `normalized_path(path: str) -> str`; `ProcessStatus` enum (`RUNNING = "Running"`, `NOT_EXIST = "Not exist"`); `ProcessInfo(pid: int, name: str, path: str, create_time: float)`; `ProcessBackend` with `find_by_paths(paths: Set[str]) -> Dict[str, List[ProcessInfo]]`, `list_running_processes() -> List[ProcessInfo]`, `kill_pid(pid: int) -> None`; `PsutilProcessBackend`.

This module has **no local imports**, which is what lets `config.py` import `normalized_path` from it in Task 2 without a cycle.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_process_manager.py`:

```python
import sys
import types

import pytest

from process_manager import (
    ProcessInfo,
    ProcessStatus,
    PsutilProcessBackend,
    normalized_path,
)


class FakeProc:
    """Stands in for psutil.Process. Records calls to exe() on the owning module,
    because "the path lookup happened at most N times" is the behaviour that
    makes the poll cheap, and it is otherwise invisible."""

    def __init__(self, pid, name, exe, create_time=0.0):
        self.info = {"pid": pid, "name": name, "create_time": create_time}
        self.module = None
        self._exe = exe
        self.exe_error = None
        self.killed = False

    def exe(self):
        self.module.exe_calls += 1
        if self.exe_error is not None:
            raise self.exe_error
        return self._exe

    def kill(self):
        self.killed = True


@pytest.fixture
def install_psutil(monkeypatch):
    def install(procs):
        module = types.ModuleType("psutil")

        class NoSuchProcess(Exception):
            pass

        class AccessDenied(Exception):
            pass

        class ZombieProcess(Exception):
            pass

        module.NoSuchProcess = NoSuchProcess
        module.AccessDenied = AccessDenied
        module.ZombieProcess = ZombieProcess
        module.exe_calls = 0
        module.process_iter = lambda attrs=None: list(procs)
        module.Process = lambda pid: next(p for p in procs if p.info["pid"] == pid)
        for proc in procs:
            proc.module = module
        monkeypatch.setitem(sys.modules, "psutil", module)
        return module

    return install


WORKER = "C:\\Sim\\bin\\worker.exe"


def test_normalized_path_ignores_case_and_separators():
    assert normalized_path(WORKER) == normalized_path("c:/sim/bin/worker.exe")


def test_process_status_values():
    assert ProcessStatus.RUNNING.value == "Running"
    assert ProcessStatus.NOT_EXIST.value == "Not exist"


def test_find_by_paths_orders_instances_by_create_time_not_pid(install_psutil):
    install_psutil([
        FakeProc(5104, "worker.exe", WORKER, create_time=200.0),
        FakeProc(4812, "worker.exe", WORKER, create_time=100.0),
    ])
    key = normalized_path(WORKER)

    result = PsutilProcessBackend().find_by_paths({key})

    assert [p.pid for p in result[key]] == [4812, 5104]


def test_find_by_paths_reads_exe_only_for_name_matches(install_psutil):
    procs = [FakeProc(1, "worker.exe", WORKER)]
    procs += [FakeProc(100 + i, "chrome.exe", "C:\\other\\chrome.exe") for i in range(20)]
    module = install_psutil(procs)

    PsutilProcessBackend().find_by_paths({normalized_path(WORKER)})

    assert module.exe_calls == 1


def test_find_by_paths_reports_tracked_source_with_no_instances(install_psutil):
    install_psutil([])
    key = normalized_path(WORKER)

    assert PsutilProcessBackend().find_by_paths({key}) == {key: []}


def test_find_by_paths_skips_unreadable_process(install_psutil):
    procs = [
        FakeProc(1, "worker.exe", WORKER),
        FakeProc(2, "worker.exe", WORKER, create_time=5.0),
    ]
    module = install_psutil(procs)
    procs[0].exe_error = module.AccessDenied()
    key = normalized_path(WORKER)

    result = PsutilProcessBackend().find_by_paths({key})

    assert [p.pid for p in result[key]] == [2]


def test_find_by_paths_ignores_same_name_in_another_folder(install_psutil):
    install_psutil([FakeProc(7, "worker.exe", "C:\\Elsewhere\\worker.exe")])
    key = normalized_path(WORKER)

    assert PsutilProcessBackend().find_by_paths({key}) == {key: []}


def test_list_running_processes_reports_unreadable_path_as_empty(install_psutil):
    procs = [FakeProc(1, "system.exe", "")]
    module = install_psutil(procs)
    procs[0].exe_error = module.AccessDenied()

    result = PsutilProcessBackend().list_running_processes()

    assert result == [ProcessInfo(pid=1, name="system.exe", path="", create_time=0.0)]


def test_list_running_processes_sorted_by_name_then_pid(install_psutil):
    install_psutil([
        FakeProc(9, "beta.exe", "C:\\b.exe"),
        FakeProc(3, "Alpha.exe", "C:\\a.exe"),
        FakeProc(1, "beta.exe", "C:\\b.exe"),
    ])

    result = PsutilProcessBackend().list_running_processes()

    assert [(p.name, p.pid) for p in result] == [("Alpha.exe", 3), ("beta.exe", 1), ("beta.exe", 9)]


def test_kill_pid_kills_that_process(install_psutil):
    procs = [FakeProc(42, "worker.exe", "C:\\w.exe")]
    install_psutil(procs)

    PsutilProcessBackend().kill_pid(42)

    assert procs[0].killed is True
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest tests/test_process_manager.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'process_manager'`

- [ ] **Step 3: Write the implementation**

Create `process_manager.py`:

```python
"""Running processes the app watches, and the psutil backend that finds them.

A service is one thing the SCM names. A process is not: one executable may be
running zero or six times at once. That is why this module maps a *path* to a
*list* of running instances, rather than a name to one status."""

import os
from dataclasses import dataclass
from enum import Enum
from typing import Dict, List, Set


def normalized_path(path: str) -> str:
    """The form every path comparison goes through.

    Two strings naming the same file must be the same source, and on Windows
    they routinely differ in case and separator. Only comparisons use this; the
    config file keeps the original string, because the normalised form is not
    what a human wants to read back."""
    return os.path.normcase(os.path.normpath(path))


class ProcessStatus(str, Enum):
    RUNNING = "Running"
    # A source the user is watching that has nothing running right now. Not the
    # same as a service's "Not Installed": the app has no idea whether the file
    # is there, only that no process is running from it.
    NOT_EXIST = "Not exist"


@dataclass
class ProcessInfo:
    pid: int
    name: str  # basename, e.g. worker.exe
    path: str  # full executable path; "" when it could not be read
    # Orders instances within a group. Windows reuses PIDs, so ordering by PID
    # lets a new instance land on a low number and shuffle rows that did not
    # change. Start time only ever grows.
    create_time: float


class ProcessBackend:
    def find_by_paths(self, paths: Set[str]) -> Dict[str, List[ProcessInfo]]:
        raise NotImplementedError

    def list_running_processes(self) -> List[ProcessInfo]:
        raise NotImplementedError

    def kill_pid(self, pid: int) -> None:
        raise NotImplementedError


class PsutilProcessBackend(ProcessBackend):
    def find_by_paths(self, paths: Set[str]) -> Dict[str, List[ProcessInfo]]:
        """Find the running instances of each tracked path.

        Called on every poll tick, so it must not read the executable path of
        every process on the machine — that is the expensive call, and the one
        that raises on protected processes. Names are cheap, so the tracked
        basenames filter first and only the survivors are asked for their path.

        Every path in `paths` comes back as a key, with an empty list when
        nothing is running, so the caller never has to tell "no instances" from
        "not asked about"."""
        import psutil

        groups: Dict[str, List[ProcessInfo]] = {key: [] for key in paths}
        basenames = {os.path.basename(key) for key in paths}

        for proc in psutil.process_iter(["pid", "name", "create_time"]):
            try:
                info = proc.info
                name = info.get("name") or ""
                if os.path.normcase(name) not in basenames:
                    continue
                exe = proc.exe()
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                # A process exiting mid-scan is ordinary, and one we may not read
                # is not one we could have tracked. Neither may sink the poll.
                continue

            key = normalized_path(exe)
            if key not in groups:
                continue
            groups[key].append(ProcessInfo(
                pid=info["pid"],
                name=name,
                path=exe,
                create_time=info.get("create_time") or 0.0,
            ))

        for instances in groups.values():
            # PID breaks the tie only so the order is total; create_time is the
            # ordering that matters.
            instances.sort(key=lambda p: (p.create_time, p.pid))
        return groups

    def list_running_processes(self) -> List[ProcessInfo]:
        """Every running process, for the Add Process dialog.

        Unlike the poll path this has no tracked set to filter by, so it pays for
        the path lookup on everything. A process whose path cannot be read comes
        back with an empty path rather than being dropped: the dialog lists it
        disabled, which answers "where is the process I can see in Task Manager?"
        instead of leaving the question hanging."""
        import psutil

        results: List[ProcessInfo] = []
        for proc in psutil.process_iter(["pid", "name", "create_time"]):
            try:
                info = proc.info
                try:
                    exe = proc.exe() or ""
                except (psutil.AccessDenied, psutil.ZombieProcess):
                    exe = ""
                results.append(ProcessInfo(
                    pid=info["pid"],
                    name=info.get("name") or "",
                    path=exe,
                    create_time=info.get("create_time") or 0.0,
                ))
            except psutil.NoSuchProcess:
                continue

        results.sort(key=lambda p: (p.name.lower(), p.pid))
        return results

    def kill_pid(self, pid: int) -> None:
        """NoSuchProcess deliberately propagates: killing a process that has
        already exited is not a success, and the controller logs the difference."""
        import psutil

        psutil.Process(pid).kill()
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest tests/test_process_manager.py -v`
Expected: PASS, 10 tests.

- [ ] **Step 5: Commit**

```bash
git add process_manager.py tests/test_process_manager.py
git commit -m "feat: find running processes by executable path"
```

---

### Task 2: `ProcessConfig` and the `processes` array

**Files:**
- Modify: `config.py`
- Test: `tests/test_config.py` (extend)

**Interfaces:**
- Consumes: `normalized_path` from Task 1.
- Produces: `ProcessConfig(path: str, display_name: str)`; `AppConfig.processes: List[ProcessConfig]`.

- [ ] **Step 1: Write the failing tests**

Add `ProcessConfig` to the existing `from config import (...)` block in `tests/test_config.py`, then append:

```python
def test_load_config_processes(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "processes": [{"path": "C:\\Sim\\bin\\worker.exe", "display_name": "Sim Worker"}],
    })

    result = load_config(path)

    assert result.processes == [
        ProcessConfig(path="C:\\Sim\\bin\\worker.exe", display_name="Sim Worker")
    ]


def test_load_config_processes_absent_is_empty(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
    })

    assert load_config(path).processes == []


def test_load_config_process_display_name_defaults_to_basename(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "processes": [{"path": "C:\\Sim\\bin\\worker.exe"}],
    })

    assert load_config(path).processes[0].display_name == "worker.exe"


def test_load_config_process_missing_path(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "processes": [{"display_name": "Nameless"}],
    })

    with pytest.raises(ConfigError, match="missing required field: path"):
        load_config(path)


def test_load_config_process_empty_path(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "processes": [{"path": "   "}],
    })

    with pytest.raises(ConfigError, match="non-empty path"):
        load_config(path)


def test_load_config_processes_not_a_list(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "processes": {"path": "C:\\w.exe"},
    })

    with pytest.raises(ConfigError, match="processes must be a list"):
        load_config(path)


def test_load_config_duplicate_process_path_ignores_case_and_separator(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "processes": [
            {"path": "C:\\Sim\\bin\\worker.exe"},
            {"path": "c:/sim/bin/worker.exe"},
        ],
    })

    with pytest.raises(ConfigError, match="duplicate process path"):
        load_config(path)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest tests/test_config.py -v`
Expected: FAIL — `ImportError: cannot import name 'ProcessConfig'`

- [ ] **Step 3: Write the implementation**

In `config.py`, add after the stdlib imports:

```python
from process_manager import normalized_path
```

Add the dataclass next to `ServiceConfig`:

```python
@dataclass
class ProcessConfig:
    """An executable the user is watching. Identified by its path, because the
    thing being tracked is the image, not any one process started from it."""

    path: str
    display_name: str
```

Add the parser next to the other section helpers:

```python
def _processes(raw: dict) -> List[ProcessConfig]:
    """Parse the optional `processes` array.

    Optional, unlike `services`: every config written before processes existed
    has no such key and must keep loading."""
    if "processes" not in raw:
        return []

    entries = raw["processes"]
    if not isinstance(entries, list):
        raise ConfigError(f"Config field processes must be a list, got: {entries!r}")

    processes = []
    seen_paths = set()
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ConfigError(f"Process at index {i} must be an object, got: {entry!r}")
        if "path" not in entry:
            raise ConfigError(f"Process at index {i} is missing required field: path")
        path = entry["path"]
        if not isinstance(path, str) or not path.strip():
            raise ConfigError(f"Process at index {i} must have a non-empty path, got: {path!r}")

        # Compared normalised so two spellings of one file cannot both be tracked
        # and then fight over the same rows.
        key = normalized_path(path)
        if key in seen_paths:
            raise ConfigError(f"Config lists duplicate process path: {path}")
        seen_paths.add(key)

        processes.append(ProcessConfig(
            path=path,
            display_name=entry.get("display_name") or os.path.basename(path),
        ))
    return processes
```

Add the field to `AppConfig`, alongside the other defaulted fields:

```python
    # Optional for the same reason the array is: a config predating this feature
    # must still construct.
    processes: List[ProcessConfig] = field(default_factory=list)
```

And pass it in `load_config`'s return: `processes=_processes(raw),`

- [ ] **Step 4: Run the whole suite**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest -v`
Expected: PASS. The pre-existing `test_load_config_valid` compares a whole `AppConfig` and still passes, because `processes` defaults to `[]`.

- [ ] **Step 5: Commit**

```bash
git add config.py tests/test_config.py
git commit -m "feat: load tracked processes from config"
```

---

### Task 3: `add_process_window` section and `tables_splitter_sizes`

**Files:**
- Modify: `config.py`
- Test: `tests/test_config.py` (extend)

**Interfaces:**
- Consumes: Task 2's `ProcessConfig`.
- Produces: `AddProcessWindowConfig(refresh_interval_seconds: float = 10)`; `AppConfig.add_process_window`; `MainWindowConfig.tables_splitter_sizes: Optional[List[int]]`.

- [ ] **Step 1: Write the failing tests**

Add `AddProcessWindowConfig` to the import block in `tests/test_config.py`, then append:

```python
def test_load_config_add_process_window_defaults(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
    })

    assert load_config(path).add_process_window == AddProcessWindowConfig(
        refresh_interval_seconds=10
    )


def test_load_config_add_process_window_zero_disables_refresh(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "add_process_window": {"refresh_interval_seconds": 0},
    })

    assert load_config(path).add_process_window.refresh_interval_seconds == 0


def test_load_config_add_process_window_rejects_negative(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "add_process_window": {"refresh_interval_seconds": -1},
    })

    with pytest.raises(ConfigError, match="add_process_window.refresh_interval_seconds"):
        load_config(path)


def test_load_config_tables_splitter_sizes(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "main_window": {"tables_splitter_sizes": [300, 150]},
    })

    assert load_config(path).main_window.tables_splitter_sizes == [300, 150]


def test_load_config_tables_splitter_sizes_absent_is_none(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
    })

    assert load_config(path).main_window.tables_splitter_sizes is None


def test_load_config_tables_splitter_sizes_rejects_wrong_length(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "main_window": {"tables_splitter_sizes": [300]},
    })

    with pytest.raises(ConfigError, match="main_window.tables_splitter_sizes"):
        load_config(path)


def test_create_default_config_includes_processes_and_window(tmp_path):
    path = str(tmp_path / "config.json")

    create_default_config(path)

    written = json.loads(open(path, encoding="utf-8").read())
    assert written["processes"] == []
    assert written["add_process_window"] == {"refresh_interval_seconds": 10}
    # And it round-trips through the loader it was written for.
    assert load_config(path).processes == []
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest tests/test_config.py -v`
Expected: FAIL — `ImportError: cannot import name 'AddProcessWindowConfig'`

- [ ] **Step 3: Write the implementation**

Add the dataclass beside `AddServiceWindowConfig`:

```python
@dataclass
class AddProcessWindowConfig:
    """Settings owned by the Add Process window."""

    # How often the dialog re-enumerates running processes. 0 = off.
    refresh_interval_seconds: float = 10
```

Add the field to `MainWindowConfig`, under `splitter_sizes`:

```python
    # Heights of the services table and the processes table inside the top pane.
    # None means "no saved split yet", as with splitter_sizes.
    tables_splitter_sizes: Optional[List[int]] = None
```

Generalise `_splitter_sizes` to take the key — replace its signature and first three lines:

```python
def _splitter_sizes(section: dict, key: str = "splitter_sizes") -> Optional[List[int]]:
    """Parse a persisted pair of pane heights. These values are written by the app
    itself, but they are still validated: a hand-edited or truncated one would
    otherwise reach QSplitter.setSizes() as garbage."""
    field_description = f"main_window.{key}"
    if key not in section:
        return None
    value = section[key]
```

The rest of that function body is unchanged.

In `_main_window_config`, pass the new key:

```python
        splitter_sizes=_splitter_sizes(section),
        tables_splitter_sizes=_splitter_sizes(section, "tables_splitter_sizes"),
```

Add the section parser beside `_add_service_window_config`:

```python
def _add_process_window_config(raw: dict) -> AddProcessWindowConfig:
    section = _section(raw, "add_process_window")

    # 0 disables the dialog's auto-refresh, so this one may be zero.
    refresh_interval = section.get(
        "refresh_interval_seconds", AddProcessWindowConfig.refresh_interval_seconds
    )
    _validate_non_negative_number(refresh_interval, "add_process_window.refresh_interval_seconds")

    return AddProcessWindowConfig(refresh_interval_seconds=refresh_interval)
```

Add the `AppConfig` field:

```python
    add_process_window: AddProcessWindowConfig = field(default_factory=AddProcessWindowConfig)
```

Pass it in `load_config`'s return: `add_process_window=_add_process_window_config(raw),`

Extend `create_default_config`'s written document — `add_process_window` after `add_service_window`, `processes` after `services`:

```python
        "add_process_window": {
            "refresh_interval_seconds": AddProcessWindowConfig.refresh_interval_seconds,
        },
        "services": [],
        "processes": [],
```

- [ ] **Step 4: Run the whole suite**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add config.py tests/test_config.py
git commit -m "feat: add the Add Process window section and the inner splitter key"
```

---

### Task 4: Config write helpers for processes

The three existing service write helpers differ only in which array they touch, which key identifies an entry, and their error wording. Rather than paste three near-copies, extract a shared core and leave the service functions as thin wrappers. **The existing service-helper tests are the regression check and must not be edited.**

**Files:**
- Modify: `config.py`
- Test: `tests/test_config.py` (extend)

**Interfaces:**
- Consumes: `ProcessConfig`, `normalized_path`.
- Produces: `append_processes_to_config(path, processes) -> List[ProcessConfig]`; `remove_process_from_config(path, process_path) -> bool`; `update_process_display_name(path, process_path, display_name) -> bool`.

- [ ] **Step 1: Write the failing tests**

Add the three names to the import block in `tests/test_config.py`, then append:

```python
def _config_with_processes(tmp_path, processes):
    return write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "processes": processes,
    })


def test_append_processes_to_config(tmp_path):
    path = _config_with_processes(tmp_path, [])

    added = append_processes_to_config(
        path, [ProcessConfig(path="C:\\Sim\\bin\\worker.exe", display_name="Sim Worker")]
    )

    assert [p.path for p in added] == ["C:\\Sim\\bin\\worker.exe"]
    assert load_config(path).processes[0].display_name == "Sim Worker"


def test_append_processes_creates_a_missing_array(tmp_path):
    """A config written before this feature has no processes key at all, and
    adding the first process must not be a config error."""
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
    })

    append_processes_to_config(path, [ProcessConfig(path="C:\\w.exe", display_name="w.exe")])

    assert load_config(path).processes[0].path == "C:\\w.exe"


def test_append_processes_skips_one_already_there_under_another_spelling(tmp_path):
    path = _config_with_processes(tmp_path, [{"path": "C:\\Sim\\bin\\worker.exe"}])

    added = append_processes_to_config(
        path, [ProcessConfig(path="c:/sim/bin/worker.exe", display_name="Dup")]
    )

    assert added == []
    assert len(load_config(path).processes) == 1


def test_remove_process_from_config(tmp_path):
    path = _config_with_processes(tmp_path, [
        {"path": "C:\\Sim\\bin\\worker.exe"},
        {"path": "C:\\Sim\\bin\\tracer.exe"},
    ])

    assert remove_process_from_config(path, "c:/sim/bin/worker.exe") is True
    assert [p.path for p in load_config(path).processes] == ["C:\\Sim\\bin\\tracer.exe"]


def test_remove_process_absent_is_not_an_error(tmp_path):
    path = _config_with_processes(tmp_path, [])

    assert remove_process_from_config(path, "C:\\nope.exe") is False


def test_remove_process_when_array_missing(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
    })

    assert remove_process_from_config(path, "C:\\nope.exe") is False


def test_update_process_display_name(tmp_path):
    path = _config_with_processes(tmp_path, [{"path": "C:\\Sim\\bin\\worker.exe"}])

    assert update_process_display_name(path, "c:/sim/bin/worker.exe", "Renamed") is True
    assert load_config(path).processes[0].display_name == "Renamed"


def test_update_process_display_name_absent_is_not_an_error(tmp_path):
    path = _config_with_processes(tmp_path, [])

    assert update_process_display_name(path, "C:\\nope.exe", "X") is False


def test_process_writes_preserve_unmodelled_keys(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "processes": [],
        "something_we_do_not_model": {"keep": "me"},
    })

    append_processes_to_config(path, [ProcessConfig(path="C:\\w.exe", display_name="w.exe")])

    written = json.loads(open(path, encoding="utf-8").read())
    assert written["something_we_do_not_model"] == {"keep": "me"}
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest tests/test_config.py -v`
Expected: FAIL — `ImportError: cannot import name 'append_processes_to_config'`

- [ ] **Step 3: Write the implementation**

Replace the three existing public write functions in `config.py` with the shared core plus six wrappers. **Keep the error strings exactly as written below** — the existing tests match on them.

```python
def _array_for_write(raw: dict, array_key: str, optional: bool, message: str):
    """The named array from a raw config document, ready to be edited.

    `optional` covers `processes`, which a config predating it simply does not
    have: absent means empty rather than malformed. `services` is required, so an
    absent array there is a config error like any other."""
    entries = raw.get(array_key)
    if entries is None and optional:
        return None
    if not isinstance(entries, list):
        raise ConfigError(message)
    return entries


def _append_to_array(path, array_key, items, to_entry, identity_of, noun, plural, optional=False):
    if not items:
        return []

    raw = _read_raw_config(path)
    entries = _array_for_write(
        raw, array_key, optional,
        f"Config field {array_key} must be a list before {plural} can be added",
    )
    if entries is None:
        entries = []
        raw[array_key] = entries

    seen = {identity_of(e) for e in entries if isinstance(e, dict)}
    added = []
    for item in items:
        entry = to_entry(item)
        key = identity_of(entry)
        if key in seen:
            continue
        seen.add(key)
        entries.append(entry)
        added.append(item)

    if not added:
        return []

    _write_json_atomically(path, raw)
    return added


def _remove_from_array(path, array_key, matches, noun, optional=False):
    raw = _read_raw_config(path)
    entries = _array_for_write(
        raw, array_key, optional,
        f"Config field {array_key} must be a list before a {noun} can be removed",
    )
    if entries is None:
        return False

    remaining = [e for e in entries if not (isinstance(e, dict) and matches(e))]
    if len(remaining) == len(entries):
        return False

    raw[array_key] = remaining
    _write_json_atomically(path, raw)
    return True


def _update_entry_field(path, array_key, matches, field_name, value, noun, optional=False):
    raw = _read_raw_config(path)
    entries = _array_for_write(
        raw, array_key, optional,
        f"Config field {array_key} must be a list before a {noun} can be renamed",
    )
    if entries is None:
        return False

    for entry in entries:
        if isinstance(entry, dict) and matches(entry):
            entry[field_name] = value
            _write_json_atomically(path, raw)
            return True
    return False


def _service_identity(entry: dict):
    return entry.get("name")


def _service_matches(name: str):
    return lambda entry: entry.get("name") == name


def append_services_to_config(path: str, services: List[ServiceConfig]) -> List[ServiceConfig]:
    """Append services to the `services` array of an existing config file.

    Returns the services actually written; names already present are skipped."""
    return _append_to_array(
        path, "services", services, _service_to_entry, _service_identity, "service", "services"
    )


def remove_service_from_config(path: str, name: str) -> bool:
    """Drop the entry with this service name from the `services` array.

    Returns True if an entry was removed, False if the name was not there — a
    service the user removed before it was ever persisted is not an error."""
    return _remove_from_array(path, "services", _service_matches(name), "service")


def update_service_display_name(path: str, name: str, display_name: str) -> bool:
    """Set the display_name of the entry with this service name.

    Returns True if an entry was rewritten, False if the name was not there."""
    return _update_entry_field(
        path, "services", _service_matches(name), "display_name", display_name, "service"
    )


def _process_to_entry(proc: ProcessConfig) -> dict:
    return {"path": proc.path, "display_name": proc.display_name}


def _process_identity(entry: dict) -> str:
    return normalized_path(entry.get("path") or "")


def _process_matches(process_path: str):
    key = normalized_path(process_path)
    return lambda entry: _process_identity(entry) == key


def append_processes_to_config(path: str, processes: List[ProcessConfig]) -> List[ProcessConfig]:
    """Append processes to the `processes` array, creating it if the config
    predates the array. Paths already present — under any spelling — are skipped."""
    return _append_to_array(
        path, "processes", processes, _process_to_entry, _process_identity,
        "process", "processes", optional=True,
    )


def remove_process_from_config(path: str, process_path: str) -> bool:
    return _remove_from_array(
        path, "processes", _process_matches(process_path), "process", optional=True
    )


def update_process_display_name(path: str, process_path: str, display_name: str) -> bool:
    return _update_entry_field(
        path, "processes", _process_matches(process_path), "display_name", display_name,
        "process", optional=True,
    )
```

- [ ] **Step 4: Run the whole suite**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest -v`
Expected: PASS. Every pre-existing `tests/test_config.py` test passes untouched — that is what proves the refactor preserved behaviour.

- [ ] **Step 5: Commit**

```bash
git add config.py tests/test_config.py
git commit -m "refactor: one config-array writer behind the service and process helpers"
```

---

### Task 5: `ProcessController`

**Files:**
- Create: `process_controller.py`
- Test: `tests/test_process_controller.py`

**Interfaces:**
- Consumes: `ProcessConfig`; `ProcessBackend`, `ProcessInfo`, `normalized_path`; `ActionResult` from `controller.py`.
- Produces: `ProcessController(backend, logger)` with `poll(processes) -> Dict[str, List[ProcessInfo]]`, `list_running_processes() -> List[ProcessInfo]`, `kill(pid: int, label: str) -> ActionResult`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_process_controller.py`:

```python
import logging

import pytest

from config import ProcessConfig
from process_controller import ProcessController
from process_manager import ProcessInfo, normalized_path


class StubBackend:
    def __init__(self, groups=None, listing=None, error=None, kill_error=None):
        self.groups = groups if groups is not None else {}
        self.listing = listing if listing is not None else []
        self.error = error
        self.kill_error = kill_error
        self.asked_for = None
        self.killed = []

    def find_by_paths(self, paths):
        self.asked_for = set(paths)
        if self.error is not None:
            raise self.error
        return dict(self.groups)

    def list_running_processes(self):
        if self.error is not None:
            raise self.error
        return list(self.listing)

    def kill_pid(self, pid):
        if self.kill_error is not None:
            raise self.kill_error
        self.killed.append(pid)


WORKER = "C:\\Sim\\bin\\worker.exe"


def make_controller(backend):
    return ProcessController(backend, logging.getLogger("test_process_controller"))


def test_poll_asks_for_normalized_paths():
    backend = StubBackend(groups={normalized_path(WORKER): []})
    make_controller(backend).poll([ProcessConfig(path=WORKER, display_name="Sim Worker")])

    assert backend.asked_for == {normalized_path(WORKER)}


def test_poll_returns_the_grouping():
    key = normalized_path(WORKER)
    instances = [ProcessInfo(pid=4812, name="worker.exe", path=WORKER, create_time=1.0)]
    backend = StubBackend(groups={key: instances})

    result = make_controller(backend).poll([ProcessConfig(path=WORKER, display_name="W")])

    assert result == {key: instances}


def test_poll_with_no_tracked_processes_does_not_touch_the_backend():
    backend = StubBackend()

    assert make_controller(backend).poll([]) == {}
    assert backend.asked_for is None


def test_poll_reraises_so_the_worker_can_tell_failure_from_emptiness():
    backend = StubBackend(error=RuntimeError("psutil exploded"))

    with pytest.raises(RuntimeError):
        make_controller(backend).poll([ProcessConfig(path=WORKER, display_name="W")])


def test_list_running_processes_reraises():
    backend = StubBackend(error=RuntimeError("nope"))

    with pytest.raises(RuntimeError):
        make_controller(backend).list_running_processes()


def test_kill_reports_success():
    backend = StubBackend()

    result = make_controller(backend).kill(4812, "Sim Worker")

    assert result.success is True
    assert result.action == "kill"
    assert backend.killed == [4812]


def test_kill_of_an_exited_process_reports_failure():
    backend = StubBackend(kill_error=RuntimeError("no such process"))

    result = make_controller(backend).kill(4812, "Sim Worker")

    assert result.success is False
    assert "no such process" in result.message
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest tests/test_process_controller.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'process_controller'`

- [ ] **Step 3: Write the implementation**

Create `process_controller.py`:

```python
"""Policy over the process backend: what to log, and what a failure means.

Deliberately much smaller than ServiceController. There is no ActionWait here:
the wait machinery exists because the SCM lags reality and keeps reporting a
service as running for seconds after its process dies. Killing a process the app
watches directly has no such lag — the next poll either finds the PID or does
not — so there are no phases, no countdown and nothing to cancel."""

from typing import Dict, List

from config import ProcessConfig
from controller import ActionResult
from process_manager import ProcessBackend, ProcessInfo, normalized_path


class ProcessController:
    def __init__(self, backend: ProcessBackend, logger):
        self._backend = backend
        self._logger = logger

    def poll(self, processes: List[ProcessConfig]) -> Dict[str, List[ProcessInfo]]:
        """Group the running instances of each tracked source, keyed by
        normalised path.

        Re-raises rather than swallowing, unlike ServiceController.poll_all. An
        empty result means "these sources have nothing running", which is a real
        answer the UI renders as Not exist; a failed scan means "we do not know",
        and only the caller can decide to leave the table alone. Collapsing the
        two here would flip every row to Not exist whenever psutil hiccuped."""
        paths = {normalized_path(proc.path) for proc in processes}
        if not paths:
            return {}
        try:
            return self._backend.find_by_paths(paths)
        except Exception as exc:
            self._logger.error(f"Could not scan running processes: {exc}")
            raise

    def list_running_processes(self) -> List[ProcessInfo]:
        """Enumerate every running process, for the Add Process dialog. Re-raises
        for the reason list_installed_services does: an empty list and a failed
        enumeration look identical to the dialog otherwise."""
        try:
            return self._backend.list_running_processes()
        except Exception as exc:
            self._logger.error(f"Could not list running processes: {exc}")
            raise

    def kill(self, pid: int, label: str) -> ActionResult:
        """Kill one process. `label` is the source's display name, for the log.

        No shared-host guard: that exists on the service path because stopping a
        service can force-kill a process the user never named. Here the user
        named it."""
        self._logger.info(f"{label}: kill of PID {pid} requested")
        try:
            self._backend.kill_pid(pid)
        except Exception as exc:
            self._logger.error(f"{label}: kill of PID {pid} failed: {exc}")
            return ActionResult(label, "kill", False, f"kill failed: {exc}")

        self._logger.info(f"{label}: killed PID {pid}")
        return ActionResult(label, "kill", True, f"killed PID {pid}")
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest tests/test_process_controller.py -v`
Expected: PASS, 7 tests.

- [ ] **Step 5: Commit**

```bash
git add process_controller.py tests/test_process_controller.py
git commit -m "feat: add the process controller"
```

---

### Task 6: Add Process dialog

**Files:**
- Create: `ui/add_process_dialog.py`
- Test: `tests/test_add_process_dialog.py`

**Interfaces:**
- Consumes: `ProcessController.list_running_processes()`; `ProcessInfo`, `normalized_path`; `ProcessConfig`; `ActionWorker`; `ICON_BUTTON_STYLE`, `line_icon`.
- Produces: `AddProcessDialog(controller, existing_paths: Set[str], refresh_seconds: float, parent=None)` with attribute `processes_to_add: List[ProcessConfig]`.

`existing_paths` is a set of **normalised** paths. Columns are `_NAME_COL, _PID_COL, _PATH_COL, _DISMISS_COL = 0, 1, 2, 3`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_add_process_dialog.py`:

```python
import os

import pytest

QT_AVAILABLE = True
try:
    from PySide6.QtWidgets import QApplication, QDialog
except Exception:
    QT_AVAILABLE = False

from process_manager import ProcessInfo, normalized_path


@pytest.fixture(autouse=True)
def _qapp():
    if not QT_AVAILABLE:
        pytest.skip("PySide6 not importable in this environment")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    yield app


_NAME_COL, _PID_COL, _PATH_COL, _DISMISS_COL = 0, 1, 2, 3

WORKER = "C:\\Sim\\bin\\worker.exe"
TRACER = "C:\\Sim\\bin\\tracer.exe"


class StubController:
    def __init__(self, processes=None, error=None):
        self.running = processes if processes is not None else [
            ProcessInfo(pid=4812, name="worker.exe", path=WORKER, create_time=1.0),
            ProcessInfo(pid=5104, name="worker.exe", path=WORKER, create_time=2.0),
            ProcessInfo(pid=900, name="tracer.exe", path=TRACER, create_time=3.0),
        ]
        self.error = error
        self.list_calls = 0

    def list_running_processes(self):
        self.list_calls += 1
        if self.error is not None:
            raise self.error
        return list(self.running)


def make_dialog(controller=None, existing_paths=(), refresh_seconds=0):
    from ui.add_process_dialog import AddProcessDialog

    dialog = AddProcessDialog(
        controller or StubController(), set(existing_paths), refresh_seconds
    )
    # The load runs on a worker thread; drive it synchronously in tests.
    dialog._on_processes_loaded((controller or StubController()).list_running_processes())
    return dialog


def test_lists_one_row_per_running_process():
    dialog = make_dialog()

    assert dialog.table.rowCount() == 3
    assert dialog.table.item(0, _PID_COL).text() == "4812"


def test_filter_narrows_by_name_and_path():
    dialog = make_dialog()

    dialog.filter_edit.setText("tracer")

    assert dialog.table.rowCount() == 1
    assert dialog.table.item(0, _NAME_COL).text() == "tracer.exe"


def test_add_selected_adds_the_source_not_the_instance():
    dialog = make_dialog()

    dialog.table.selectRow(0)
    dialog._on_add_clicked()

    assert [p.path for p in dialog.processes_to_add] == [WORKER]
    assert dialog.processes_to_add[0].display_name == "worker.exe"
    assert dialog.result() == QDialog.DialogCode.Accepted


def test_add_all_deduplicates_by_source():
    """Rows are instances, but the thing being added is a source: two worker.exe
    rows must add one entry, not two."""
    dialog = make_dialog()

    dialog._on_add_all_clicked()

    assert sorted(p.path for p in dialog.processes_to_add) == sorted([TRACER, WORKER])


def test_already_tracked_source_is_not_addable():
    dialog = make_dialog(existing_paths={normalized_path(WORKER)})

    dialog._on_add_all_clicked()

    assert [p.path for p in dialog.processes_to_add] == [TRACER]


def test_unreadable_path_is_listed_but_not_addable():
    controller = StubController(processes=[
        ProcessInfo(pid=4, name="System", path="", create_time=0.0),
        ProcessInfo(pid=900, name="tracer.exe", path=TRACER, create_time=3.0),
    ])
    dialog = make_dialog(controller=controller)

    assert dialog.table.rowCount() == 2
    dialog._on_add_all_clicked()
    assert [p.path for p in dialog.processes_to_add] == [TRACER]


def test_dismiss_hides_a_row():
    dialog = make_dialog()

    dialog._on_dismiss_clicked(4812)

    assert dialog.table.rowCount() == 2


def test_load_failure_is_shown_in_the_status_label():
    dialog = make_dialog()

    dialog._on_processes_loaded(RuntimeError("psutil exploded"))

    assert "psutil exploded" in dialog.status_label.text()
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest tests/test_add_process_dialog.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'ui.add_process_dialog'`

- [ ] **Step 3: Write the implementation**

Create `ui/add_process_dialog.py`:

```python
import os
from typing import List, Optional, Set

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from config import ProcessConfig
from process_manager import ProcessInfo, normalized_path
from ui.icons import ICON_BUTTON_STYLE, line_icon
from worker import ActionWorker

_NAME_COL, _PID_COL, _PATH_COL, _DISMISS_COL = 0, 1, 2, 3

# How long to wait for an in-flight enumeration to finish when the dialog closes.
_WORKER_SHUTDOWN_WAIT_MS = 3000

_DISMISS_BUTTON_WIDTH = 28

_UNREADABLE_TOOLTIP = "Path is not readable, so this process cannot be tracked"
_ALREADY_TRACKED_TOOLTIP = "Already in the process list"

# Mirrors the Add Service dialog: the native styles paint a selected row cell by
# cell, each with its own accent bar, which reads as stripes rather than as one
# selected row.
_TABLE_STYLE = """
QTableWidget::item:selected {
    background-color: palette(highlight);
    color: palette(highlighted-text);
}
"""


class AddProcessDialog(QDialog):
    """Picks processes to add to the watch list.

    Lists every running process, one row per process. What gets added is the
    *source* — the executable — not the instance that was selected, because a
    source is the thing that survives the process exiting and restarting.
    """

    def __init__(self, controller, existing_paths: Set[str], refresh_seconds: float, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add Process")
        self.resize(760, 500)

        self._controller = controller
        # Normalised already, by the caller.
        self._existing_paths = set(existing_paths)
        self._all_processes: List[ProcessInfo] = []
        # Dismissals are per-PID and last only as long as the dialog: they clear
        # clutter while searching, they are not a saved preference.
        self._dismissed: Set[int] = set()
        self._rows: List[ProcessInfo] = []
        self._load_worker = None
        self._loading = False

        self.processes_to_add: List[ProcessConfig] = []

        self._build_ui()

        self.refresh_timer = QTimer(self)
        if refresh_seconds > 0:
            self.refresh_timer.setInterval(int(refresh_seconds * 1000))
            self.refresh_timer.timeout.connect(self._start_load)
            self.refresh_timer.start()

        self._start_load()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter processes…")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._rebuild_table)
        layout.addWidget(self.filter_edit)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Name", "PID", "Path", ""])
        self.table.horizontalHeader().setSectionResizeMode(_PATH_COL, QHeaderView.ResizeMode.Stretch)
        for column in (_NAME_COL, _PID_COL, _DISMISS_COL):
            self.table.horizontalHeader().setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setStyleSheet(_TABLE_STYLE)
        self.table.itemSelectionChanged.connect(self._update_button_states)
        layout.addWidget(self.table)

        self.status_label = QLabel("")
        layout.addWidget(self.status_label)

        button_row = QHBoxLayout()
        self.add_button = QPushButton("Add")
        self.add_all_button = QPushButton("Add all")
        self.refresh_button = QPushButton("Refresh")
        self.close_button = QPushButton("Close")
        self.add_button.clicked.connect(self._on_add_clicked)
        self.add_all_button.clicked.connect(self._on_add_all_clicked)
        self.refresh_button.clicked.connect(self._start_load)
        self.close_button.clicked.connect(self.reject)
        for button in (self.add_button, self.add_all_button, self.refresh_button, self.close_button):
            button_row.addWidget(button)
        layout.addLayout(button_row)

        self._update_button_states()

    def _start_load(self) -> None:
        # Guarded synchronously rather than via isRunning(): a just-started
        # QThread briefly reports not-running, letting a second scan through.
        if self._loading:
            return
        self._loading = True
        self.refresh_button.setEnabled(False)

        worker = ActionWorker(self._controller.list_running_processes)
        worker.action_finished.connect(self._on_processes_loaded)
        self._load_worker = worker
        worker.start()

    def _on_processes_loaded(self, result) -> None:
        self._loading = False
        self.refresh_button.setEnabled(True)

        if isinstance(result, Exception):
            self.status_label.setText(f"Could not list processes: {result}")
            return

        self.status_label.setText("")
        self._all_processes = list(result)
        self._rebuild_table()

    @staticmethod
    def _matches(proc: ProcessInfo, needle: str) -> bool:
        if not needle:
            return True
        return needle in proc.name.lower() or needle in proc.path.lower()

    def _is_addable(self, proc: ProcessInfo) -> bool:
        # An unreadable path cannot be an identity, so it cannot be tracked.
        if not proc.path:
            return False
        return normalized_path(proc.path) not in self._existing_paths

    def _rebuild_table(self) -> None:
        selected_pid = self._selected_pid()
        needle = self.filter_edit.text().strip().lower()

        self._rows = [
            proc for proc in self._all_processes
            if proc.pid not in self._dismissed and self._matches(proc, needle)
        ]

        self.table.blockSignals(True)
        self.table.setRowCount(len(self._rows))
        for row, proc in enumerate(self._rows):
            addable = self._is_addable(proc)
            items = (
                QTableWidgetItem(proc.name),
                QTableWidgetItem(str(proc.pid)),
                QTableWidgetItem(proc.path),
            )
            for column, item in zip((_NAME_COL, _PID_COL, _PATH_COL), items):
                if not addable:
                    item.setFlags(Qt.ItemFlag.NoItemFlags)
                    item.setToolTip(
                        _UNREADABLE_TOOLTIP if not proc.path else _ALREADY_TRACKED_TOOLTIP
                    )
                self.table.setItem(row, column, item)

            dismiss_button = QPushButton()
            dismiss_button.setObjectName("dismiss_button")
            dismiss_button.setIcon(
                line_icon(
                    "dismiss",
                    self.palette().color(QPalette.ColorRole.Text),
                    ratio=self.devicePixelRatio(),
                )
            )
            dismiss_button.setToolTip("Hide this process from the list")
            dismiss_button.setFixedWidth(_DISMISS_BUTTON_WIDTH)
            dismiss_button.setStyleSheet(ICON_BUTTON_STYLE)
            dismiss_button.clicked.connect(lambda _, p=proc.pid: self._on_dismiss_clicked(p))
            self.table.setCellWidget(row, _DISMISS_COL, dismiss_button)
        self.table.blockSignals(False)

        # Clear first, then restore only if that process is still on screen. Left
        # alone, the highlight stays on the position the old row held and lands
        # on whichever process now occupies it.
        self._clear_selection()
        if selected_pid is not None:
            self._reselect(selected_pid)
        self._update_button_states()

    def _selected_pid(self) -> Optional[int]:
        row = self.table.currentRow()
        if row < 0 or row >= len(self._rows):
            return None
        if not self.table.selectionModel().isRowSelected(row):
            return None
        return self._rows[row].pid

    def _clear_selection(self) -> None:
        self.table.clearSelection()
        self.table.setCurrentCell(-1, -1)

    def _reselect(self, pid: int) -> None:
        for row, proc in enumerate(self._rows):
            if proc.pid == pid:
                self.table.selectRow(row)
                return

    def _on_dismiss_clicked(self, pid: int) -> None:
        self._dismissed.add(pid)
        self._rebuild_table()

    def _addable_rows(self) -> List[ProcessInfo]:
        return [proc for proc in self._rows if self._is_addable(proc)]

    def _update_button_states(self) -> None:
        self.add_button.setEnabled(self._selected_addable_process() is not None)
        self.add_all_button.setEnabled(bool(self._addable_rows()))

    def _selected_addable_process(self) -> Optional[ProcessInfo]:
        pid = self._selected_pid()
        if pid is None:
            return None
        proc = next((p for p in self._rows if p.pid == pid), None)
        if proc is None or not self._is_addable(proc):
            return None
        return proc

    @staticmethod
    def _to_process_config(proc: ProcessInfo) -> ProcessConfig:
        return ProcessConfig(path=proc.path, display_name=os.path.basename(proc.path))

    def _on_add_clicked(self) -> None:
        proc = self._selected_addable_process()
        if proc is None:
            return
        self.processes_to_add = [self._to_process_config(proc)]
        self.accept()

    def _on_add_all_clicked(self) -> None:
        """Deduplicated by source: the rows are instances, but what is being
        added is the executable. Fourteen chrome.exe rows are one entry."""
        chosen: List[ProcessConfig] = []
        seen: Set[str] = set()
        for proc in self._addable_rows():
            key = normalized_path(proc.path)
            if key in seen:
                continue
            seen.add(key)
            chosen.append(self._to_process_config(proc))

        if not chosen:
            return
        self.processes_to_add = chosen
        self.accept()

    def keyPressEvent(self, event) -> None:
        """Esc clears the selection rather than closing the dialog — searching and
        dismissing rows is work you can lose. Close and the window's X are the
        ways out, as in the Add Service dialog."""
        if event.key() == Qt.Key.Key_Escape:
            self._clear_selection()
            event.accept()
            return
        super().keyPressEvent(event)

    def done(self, result: int) -> None:
        self.refresh_timer.stop()
        if self._load_worker is not None and self._load_worker.isRunning():
            self._load_worker.wait(_WORKER_SHUTDOWN_WAIT_MS)
        super().done(result)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest tests/test_add_process_dialog.py -v`
Expected: PASS, 8 tests.

- [ ] **Step 5: Commit**

```bash
git add ui/add_process_dialog.py tests/test_add_process_dialog.py
git commit -m "feat: add the Add Process dialog"
```

---

### Task 7: `ProcessPanel` — the table and the rendering invariant

This is the task that carries the feature. Everything the group lifecycle does follows from one rule:

> A source renders as one row per instance, ordered by `create_time` — or, when it has none, exactly one placeholder row.

Actions (kill, remove, rename, Add Process) come in Task 8. This task builds the widget and `apply_poll` only.

**Files:**
- Create: `ui/process_panel.py`
- Test: `tests/test_process_panel.py`

**Interfaces:**
- Consumes: `ProcessConfig`; `ProcessInfo`, `ProcessStatus`, `normalized_path`; `ICON_BUTTON_STYLE`, `line_icon`.
- Produces: `ProcessPanel(controller, processes, config_path, refresh_interval_seconds, parent=None)`; `changed = Signal()`; `tracked() -> List[ProcessConfig]`; `apply_poll(groups: Dict[str, List[ProcessInfo]]) -> None`; `table` attribute; column constants `_NAME_COL, _PID_COL, _STATUS_COL, _REMOVE_COL = 0, 1, 2, 3`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_process_panel.py`:

```python
import os

import pytest

QT_AVAILABLE = True
try:
    from PySide6.QtWidgets import QApplication, QLabel, QPushButton
except Exception:
    QT_AVAILABLE = False

from config import ProcessConfig
from process_manager import ProcessInfo, normalized_path


@pytest.fixture(autouse=True)
def _qapp():
    if not QT_AVAILABLE:
        pytest.skip("PySide6 not importable in this environment")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    yield app


_NAME_COL, _PID_COL, _STATUS_COL, _REMOVE_COL = 0, 1, 2, 3

WORKER = "C:\\Sim\\bin\\worker.exe"
TRACER = "C:\\Sim\\bin\\tracer.exe"
WORKER_KEY = normalized_path(WORKER)
TRACER_KEY = normalized_path(TRACER)


class StubController:
    def __init__(self):
        self.killed = []

    def kill(self, pid, label):
        from controller import ActionResult

        self.killed.append((pid, label))
        return ActionResult(label, "kill", True, f"killed PID {pid}")

    def list_running_processes(self):
        return []


def instance(pid, path=WORKER, create_time=0.0):
    return ProcessInfo(
        pid=pid, name=os.path.basename(path), path=path, create_time=create_time
    )


def make_panel(tmp_path, processes=None):
    from ui.process_panel import ProcessPanel

    if processes is None:
        processes = [ProcessConfig(path=WORKER, display_name="Sim Worker")]
    return ProcessPanel(
        StubController(), list(processes), str(tmp_path / "config.json"), 0
    )


def row_texts(panel, row):
    pid_widget = panel.table.cellWidget(row, _PID_COL)
    return (
        panel.table.item(row, _NAME_COL).text(),
        pid_widget.findChild(QLabel, "pid_label").text(),
        panel.table.item(row, _STATUS_COL).text(),
    )


def trash_visible(panel, row):
    widget = panel.table.cellWidget(row, _REMOVE_COL)
    return widget.findChild(QPushButton, "remove_button").isVisible()


def test_a_tracked_source_with_nothing_running_shows_one_placeholder(tmp_path):
    panel = make_panel(tmp_path)

    panel.apply_poll({WORKER_KEY: []})

    assert panel.table.rowCount() == 1
    assert row_texts(panel, 0) == ("Sim Worker", "—", "Not exist")


def test_one_instance_shows_one_row(tmp_path):
    panel = make_panel(tmp_path)

    panel.apply_poll({WORKER_KEY: [instance(4812)]})

    assert panel.table.rowCount() == 1
    assert row_texts(panel, 0) == ("Sim Worker", "4812", "Running")


def test_second_instance_appends_a_row_with_a_blank_name(tmp_path):
    panel = make_panel(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0)]})

    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})

    assert panel.table.rowCount() == 2
    assert row_texts(panel, 0) == ("Sim Worker", "4812", "Running")
    assert row_texts(panel, 1) == ("", "5104", "Running")


def test_only_the_first_row_of_a_group_carries_the_trash_button(tmp_path):
    panel = make_panel(tmp_path)

    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})

    assert trash_visible(panel, 0) is True
    assert trash_visible(panel, 1) is False


def test_one_of_two_exiting_removes_only_that_row(tmp_path):
    panel = make_panel(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})
    kept = panel.table.cellWidget(0, _PID_COL)

    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0)]})

    assert panel.table.rowCount() == 1
    assert row_texts(panel, 0) == ("Sim Worker", "4812", "Running")
    # The surviving row keeps its widgets: rebuilding every row every tick would
    # destroy the cell widget under the pointer.
    assert panel.table.cellWidget(0, _PID_COL) is kept


def test_the_last_instance_exiting_leaves_the_row_as_a_placeholder(tmp_path):
    panel = make_panel(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812)]})

    panel.apply_poll({WORKER_KEY: []})

    assert panel.table.rowCount() == 1
    assert row_texts(panel, 0) == ("Sim Worker", "—", "Not exist")


def test_a_process_starting_reuses_the_placeholder_row(tmp_path):
    panel = make_panel(tmp_path)
    panel.apply_poll({WORKER_KEY: []})

    panel.apply_poll({WORKER_KEY: [instance(4812)]})

    assert panel.table.rowCount() == 1
    assert row_texts(panel, 0) == ("Sim Worker", "4812", "Running")


def test_the_oldest_exiting_hands_the_name_and_trash_to_the_next_row(tmp_path):
    panel = make_panel(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})

    panel.apply_poll({WORKER_KEY: [instance(5104, create_time=2.0)]})

    assert panel.table.rowCount() == 1
    assert row_texts(panel, 0) == ("Sim Worker", "5104", "Running")
    assert trash_visible(panel, 0) is True


def test_two_sources_are_grouped_in_config_order(tmp_path):
    panel = make_panel(tmp_path, processes=[
        ProcessConfig(path=WORKER, display_name="Sim Worker"),
        ProcessConfig(path=TRACER, display_name="Tracer"),
    ])

    panel.apply_poll({
        WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)],
        TRACER_KEY: [instance(900, path=TRACER, create_time=3.0)],
    })

    assert [row_texts(panel, r)[0] for r in range(3)] == ["Sim Worker", "", "Tracer"]
    assert [row_texts(panel, r)[1] for r in range(3)] == ["4812", "5104", "900"]


def test_instances_are_ordered_by_create_time_not_pid(tmp_path):
    """A restarted process can be handed a lower PID than one already running.
    Ordering by PID would shuffle a row that did not change."""
    panel = make_panel(tmp_path)

    panel.apply_poll({WORKER_KEY: [instance(9000, create_time=1.0), instance(120, create_time=2.0)]})

    assert [row_texts(panel, r)[1] for r in range(2)] == ["9000", "120"]


def test_kill_button_is_disabled_on_a_placeholder(tmp_path):
    panel = make_panel(tmp_path)

    panel.apply_poll({WORKER_KEY: []})

    pid_widget = panel.table.cellWidget(0, _PID_COL)
    assert pid_widget.findChild(QPushButton, "kill_button").isEnabled() is False


def test_tracked_returns_the_config_list(tmp_path):
    panel = make_panel(tmp_path)

    assert [p.path for p in panel.tracked()] == [WORKER]
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest tests/test_process_panel.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'ui.process_panel'`

- [ ] **Step 3: Write the implementation**

Create `ui/process_panel.py`. This step writes the widget and `apply_poll`; the button handlers arrive in Task 8, so wire the buttons to methods that exist but do nothing yet where noted.

```python
"""The processes table: sources the user watches, and their running instances.

Kept out of MainWindow, which is already long. The panel owns its table, its
rendering and (from Task 8) its dialog and config writes; the window hands it
poll results and listens for `changed`."""

import logging
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPalette
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from config import ProcessConfig
from process_manager import ProcessInfo, ProcessStatus, normalized_path
from ui.icons import ICON_BUTTON_STYLE, line_icon

_NAME_COL, _PID_COL, _STATUS_COL, _REMOVE_COL = 0, 1, 2, 3

_STATUS_COLORS = {
    ProcessStatus.RUNNING: QColor("green"),
    # The same grey a service that is not installed gets: both mean "there is
    # nothing here to act on".
    ProcessStatus.NOT_EXIST: QColor("gray"),
}

# Matched to the services table so the two read as one surface.
_ROW_BUTTON_SIZE = 24
_ROW_BUTTON_GAP = 6
_PID_DIGITS = 6
_PID_CELL_PADDING = 16

_KILL_TOOLTIP = "Kill this process"

# A row is identified by its source and the PID in it; None is the placeholder.
RowKey = Tuple[str, Optional[int]]


class ProcessPanel(QWidget):
    """Renders tracked processes and emits `changed` when the window should
    re-poll — after an add, a removal, or a kill."""

    changed = Signal()

    def __init__(
        self,
        controller,
        processes: List[ProcessConfig],
        config_path: str,
        refresh_interval_seconds: float,
        parent=None,
    ):
        super().__init__(parent)
        self._controller = controller
        self._processes = processes
        self._config_path = config_path
        self._refresh_interval_seconds = refresh_interval_seconds
        self._logger = logging.getLogger("service_control")

        # The rows currently on screen, in table order.
        self._rows: List[RowKey] = []
        # Last poll's instances, keyed by normalised path.
        self._groups: Dict[str, List[ProcessInfo]] = {}
        # PIDs with a kill in flight.
        self._busy_pids: set = set()
        self._workers: list = []

        self._build_ui()
        self._render()

    # -- construction --

    def _build_ui(self) -> None:
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Name", "PID", "Status", ""])
        self.table.horizontalHeader().setSectionResizeMode(_NAME_COL, QHeaderView.ResizeMode.Stretch)
        for column in (_STATUS_COL, _REMOVE_COL):
            self.table.horizontalHeader().setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        # The PID cells hold widgets, and ResizeToContents measures items only.
        self.table.horizontalHeader().setSectionResizeMode(_PID_COL, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(_PID_COL, self._pid_column_width())
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.DoubleClicked)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.itemChanged.connect(self._on_item_changed)

        add_row = QHBoxLayout()
        self.add_process_button = QPushButton("+  Add Process")
        self.add_process_button.setToolTip("Add a running process to this list")
        self.add_process_button.clicked.connect(self._on_add_process_clicked)
        add_row.addWidget(self.add_process_button)
        add_row.addStretch()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.table)
        layout.addLayout(add_row)

    def _pid_column_width(self) -> int:
        return (
            self.fontMetrics().horizontalAdvance("0" * _PID_DIGITS)
            + _ROW_BUTTON_SIZE
            + 2 * _ROW_BUTTON_GAP
            + _PID_CELL_PADDING
        )

    def _icon(self, name: str) -> QIcon:
        return line_icon(
            name, self.palette().color(QPalette.ColorRole.Text), ratio=self.devicePixelRatio()
        )

    def _icon_button(self, object_name: str, icon_name: str, tooltip: str) -> QPushButton:
        button = QPushButton()
        button.setObjectName(object_name)
        button.setIcon(self._icon(icon_name))
        button.setToolTip(tooltip)
        button.setFixedSize(_ROW_BUTTON_SIZE, _ROW_BUTTON_SIZE)
        button.setStyleSheet(ICON_BUTTON_STYLE)
        return button

    # -- public API --

    def tracked(self) -> List[ProcessConfig]:
        return self._processes

    def apply_poll(self, groups: Dict[str, List[ProcessInfo]]) -> None:
        self._groups = dict(groups)
        self._render()

    # -- rendering --

    def _desired_rows(self) -> List[RowKey]:
        """Sources in config order, each expanded to its instances or, when it
        has none, to a single placeholder.

        This is the whole group lifecycle. An instance exiting shrinks the list;
        the last one exiting leaves the placeholder; a process starting on an
        idle source takes the placeholder's place; a second one lands at the end
        of the group because the backend orders by start time. None of those are
        special cases here."""
        desired: List[RowKey] = []
        for proc in self._processes:
            key = normalized_path(proc.path)
            instances = self._groups.get(key, [])
            if instances:
                desired.extend((key, inst.pid) for inst in instances)
            else:
                desired.append((key, None))
        return desired

    def _render(self) -> None:
        """Diff the table towards the desired rows, then refresh every cell.

        Diffed rather than rebuilt: rebuilding every row on every poll would
        destroy the cell widget under the pointer twice a second, killing hover
        and tooltips, and would close a rename editor as fast as it opened."""
        desired = self._desired_rows()
        wanted = set(desired)

        # Drop rows that are gone. Backwards, so the indices stay valid.
        for index in range(len(self._rows) - 1, -1, -1):
            if self._rows[index] not in wanted:
                self.table.removeRow(index)
                self._rows.pop(index)

        # Insert what is new. Survivors are already in the desired relative
        # order — both orders come from config order then start time — so
        # comparing position by position is enough.
        for index, key in enumerate(desired):
            if index >= len(self._rows) or self._rows[index] != key:
                self.table.insertRow(index)
                self._rows.insert(index, key)
                self._build_row(index, key)

        for index in range(len(self._rows)):
            self._refresh_row(index)

    def _build_row(self, row: int, key: RowKey) -> None:
        source_path, pid = key

        self.table.blockSignals(True)
        name_item = QTableWidgetItem("")
        self.table.setItem(row, _NAME_COL, name_item)
        status_item = QTableWidgetItem("")
        status_item.setFlags(status_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.table.setItem(row, _STATUS_COL, status_item)
        self.table.blockSignals(False)

        pid_widget = QWidget()
        pid_layout = QHBoxLayout(pid_widget)
        pid_layout.setContentsMargins(_ROW_BUTTON_GAP, 0, _ROW_BUTTON_GAP, 0)
        pid_label = QLabel("—")
        pid_label.setObjectName("pid_label")
        pid_layout.addWidget(pid_label)
        pid_layout.addStretch()
        kill_button = self._icon_button("kill_button", "kill", _KILL_TOOLTIP)
        kill_button.clicked.connect(lambda _, k=key: self._on_kill_clicked(k))
        pid_layout.addWidget(kill_button)
        self.table.setCellWidget(row, _PID_COL, pid_widget)

        remove_widget = QWidget()
        remove_layout = QHBoxLayout(remove_widget)
        remove_layout.setContentsMargins(_ROW_BUTTON_GAP, 0, _ROW_BUTTON_GAP, 0)
        remove_button = self._icon_button(
            "remove_button", "remove", "Remove this process from the list"
        )
        remove_button.clicked.connect(lambda _, p=source_path: self._on_remove_clicked(p))
        remove_layout.addWidget(remove_button)
        self.table.setCellWidget(row, _REMOVE_COL, remove_widget)

    def _is_first_of_group(self, row: int) -> bool:
        """The group's top row. Positional, so when the oldest instance exits the
        next row inherits the name and the trash button."""
        if row == 0:
            return True
        return self._rows[row - 1][0] != self._rows[row][0]

    def _config_for(self, source_path: str) -> Optional[ProcessConfig]:
        for proc in self._processes:
            if normalized_path(proc.path) == source_path:
                return proc
        return None

    def _refresh_row(self, row: int) -> None:
        source_path, pid = self._rows[row]
        proc = self._config_for(source_path)
        if proc is None:
            return
        first = self._is_first_of_group(row)

        name_item = self.table.item(row, _NAME_COL)
        self.table.blockSignals(True)
        # The name on the group's first row only. The blank is what makes the
        # grouping visible without a separator, and it is why the source-level
        # controls belong on the first row too.
        name_item.setText(proc.display_name if first else "")
        name_item.setToolTip(proc.path if first else "")
        flags = name_item.flags()
        if first:
            name_item.setFlags(flags | Qt.ItemFlag.ItemIsEditable)
        else:
            name_item.setFlags(flags & ~Qt.ItemFlag.ItemIsEditable)
        self.table.blockSignals(False)

        status = ProcessStatus.RUNNING if pid is not None else ProcessStatus.NOT_EXIST
        status_item = self.table.item(row, _STATUS_COL)
        status_item.setText(status.value)
        status_item.setForeground(_STATUS_COLORS[status])

        pid_widget = self.table.cellWidget(row, _PID_COL)
        pid_widget.findChild(QLabel, "pid_label").setText(str(pid) if pid is not None else "—")
        kill_button = pid_widget.findChild(QPushButton, "kill_button")
        kill_button.setEnabled(pid is not None and pid not in self._busy_pids)

        # Hidden rather than absent on continuation rows, so a row that becomes
        # its group's first does not need its widgets rebuilt.
        remove_button = self.table.cellWidget(row, _REMOVE_COL).findChild(
            QPushButton, "remove_button"
        )
        remove_button.setVisible(first)

    # -- handlers, completed in Task 8 --

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        pass

    def _on_add_process_clicked(self) -> None:
        pass

    def _on_remove_clicked(self, source_path: str) -> None:
        pass

    def _on_kill_clicked(self, key: RowKey) -> None:
        pass
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest tests/test_process_panel.py -v`
Expected: PASS, 12 tests.

Note: `isVisible()` is False for any widget whose window was never shown. If the trash-button assertions fail for that reason rather than the intended one, call `panel.show()` inside `make_panel` — offscreen platform makes that free.

- [ ] **Step 5: Commit**

```bash
git add ui/process_panel.py tests/test_process_panel.py
git commit -m "feat: render tracked processes as instance rows grouped by source"
```

---

### Task 8: `ProcessPanel` actions — add, remove, rename, kill

**Files:**
- Modify: `ui/process_panel.py` (replace the four stub handlers)
- Test: `tests/test_process_panel.py` (extend)

**Interfaces:**
- Consumes: `append_processes_to_config`, `remove_process_from_config`, `update_process_display_name`; `AddProcessDialog`; `ActionWorker`.
- Produces: the `changed` signal now actually fires.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_process_panel.py`:

```python
import json

from PySide6.QtWidgets import QMessageBox

from config import load_config


def write_config_file(tmp_path, processes):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "processes": processes,
    }))
    return str(path)


def make_panel_with_config(tmp_path, processes=None):
    from ui.process_panel import ProcessPanel

    if processes is None:
        processes = [ProcessConfig(path=WORKER, display_name="Sim Worker")]
    config_path = write_config_file(
        tmp_path, [{"path": p.path, "display_name": p.display_name} for p in processes]
    )
    controller = StubController()
    panel = ProcessPanel(controller, list(processes), config_path, 0)
    return panel, controller, config_path


def test_rename_writes_display_name_and_relabels_the_group(tmp_path, monkeypatch):
    panel, _, config_path = make_panel_with_config(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})

    panel.table.item(0, _NAME_COL).setText("Renamed")

    assert load_config(config_path).processes[0].display_name == "Renamed"
    assert row_texts(panel, 0)[0] == "Renamed"
    assert row_texts(panel, 1)[0] == ""


def test_rename_to_empty_reverts(tmp_path):
    panel, _, config_path = make_panel_with_config(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812)]})

    panel.table.item(0, _NAME_COL).setText("   ")

    assert row_texts(panel, 0)[0] == "Sim Worker"
    assert load_config(config_path).processes[0].display_name == "Sim Worker"


def test_remove_drops_the_whole_group_and_the_config_entry(tmp_path, monkeypatch):
    panel, _, config_path = make_panel_with_config(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})
    monkeypatch.setattr(
        QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes
    )
    fired = []
    panel.changed.connect(lambda: fired.append(True))

    panel._on_remove_clicked(WORKER_KEY)

    assert panel.table.rowCount() == 0
    assert load_config(config_path).processes == []
    assert fired == [True]


def test_remove_declined_changes_nothing(tmp_path, monkeypatch):
    panel, _, config_path = make_panel_with_config(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812)]})
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)

    panel._on_remove_clicked(WORKER_KEY)

    assert panel.table.rowCount() == 1
    assert len(load_config(config_path).processes) == 1


def test_kill_confirms_then_kills(tmp_path, monkeypatch):
    panel, controller, _ = make_panel_with_config(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812)]})
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)

    panel._on_kill_clicked((WORKER_KEY, 4812))
    for worker in list(panel._workers):
        worker.wait(3000)

    assert controller.killed == [(4812, "Sim Worker")]


def test_kill_declined_kills_nothing(tmp_path, monkeypatch):
    panel, controller, _ = make_panel_with_config(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812)]})
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)

    panel._on_kill_clicked((WORKER_KEY, 4812))

    assert controller.killed == []


def test_kill_does_nothing_if_the_pid_went_away_while_confirming(tmp_path, monkeypatch):
    """The confirmation runs a nested event loop, so polls keep landing behind
    it. If that process exited and the source respawned, the PID the user agreed
    to kill may now be a different process."""
    panel, controller, _ = make_panel_with_config(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812)]})

    def confirm_and_repoll(*args, **kwargs):
        panel.apply_poll({WORKER_KEY: [instance(5104)]})
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", confirm_and_repoll)

    panel._on_kill_clicked((WORKER_KEY, 4812))

    assert controller.killed == []


def test_add_process_appends_and_persists(tmp_path):
    panel, _, config_path = make_panel_with_config(tmp_path, processes=[])
    fired = []
    panel.changed.connect(lambda: fired.append(True))

    panel._add_processes([ProcessConfig(path=TRACER, display_name="tracer.exe")])

    assert [p.path for p in panel.tracked()] == [TRACER]
    assert [p.path for p in load_config(config_path).processes] == [TRACER]
    assert fired == [True]


def test_add_process_skips_one_already_tracked(tmp_path):
    panel, _, _ = make_panel_with_config(tmp_path)

    panel._add_processes([ProcessConfig(path="c:/sim/bin/worker.exe", display_name="Dup")])

    assert len(panel.tracked()) == 1
```

Note the tests call `_on_remove_clicked(WORKER_KEY)` — the handler takes the **normalised** source path, which is what `_build_row` captures.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest tests/test_process_panel.py -v`
Expected: FAIL — the new tests fail (rename does not persist, remove does not remove, nothing is killed); the twelve from Task 7 still pass.

- [ ] **Step 3: Write the implementation**

Add to the imports in `ui/process_panel.py`:

```python
from PySide6.QtWidgets import QDialog, QMessageBox

from config import (
    ConfigError,
    ProcessConfig,
    append_processes_to_config,
    remove_process_from_config,
    update_process_display_name,
)
from ui.add_process_dialog import AddProcessDialog
from worker import ActionWorker
```

Replace the four stub handlers with:

```python
    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        """Commit an in-place rename of a source's display name."""
        if item.column() != _NAME_COL:
            return
        row = item.row()
        if row >= len(self._rows):
            return
        # Only a group's first row carries a name, so only it can be renamed.
        if not self._is_first_of_group(row):
            return

        source_path = self._rows[row][0]
        proc = self._config_for(source_path)
        if proc is None:
            return

        new_name = item.text().strip()
        if not new_name:
            # A blank label says nothing about which executable the row is.
            self._set_item_text(item, proc.display_name)
            return

        self._set_item_text(item, new_name)
        if new_name == proc.display_name:
            return
        proc.display_name = new_name

        try:
            update_process_display_name(self._config_path, proc.path, new_name)
        except ConfigError as exc:
            # As on the service paths: the rename has already taken effect in
            # this session, so warn rather than reverting it.
            QMessageBox.warning(
                self,
                "Could Not Save Config",
                f"The process was renamed for this session, but saving it failed: {exc}",
            )

    def _set_item_text(self, item: QTableWidgetItem, text: str) -> None:
        """Write to an item without the change coming back round as an edit."""
        self.table.blockSignals(True)
        item.setText(text)
        self.table.blockSignals(False)

    def _on_add_process_clicked(self) -> None:
        dialog = AddProcessDialog(
            self._controller,
            {normalized_path(proc.path) for proc in self._processes},
            self._refresh_interval_seconds,
            self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._add_processes(dialog.processes_to_add)

    def _add_processes(self, processes: List[ProcessConfig]) -> None:
        known = {normalized_path(proc.path) for proc in self._processes}
        new_processes = [p for p in processes if normalized_path(p.path) not in known]
        if not new_processes:
            return

        self._processes.extend(new_processes)
        # Rendered at once, as placeholders, rather than waiting for the poll the
        # window is about to start: a row that appears a second later reads as
        # the add not having worked.
        self._render()

        try:
            append_processes_to_config(self._config_path, new_processes)
        except ConfigError as exc:
            QMessageBox.warning(
                self,
                "Could Not Save Config",
                f"The process was added for this session, but saving it failed: {exc}",
            )

        self.changed.emit()

    def _on_remove_clicked(self, source_path: str) -> None:
        proc = self._config_for(source_path)
        if proc is None:
            return

        reply = QMessageBox.question(
            self,
            "Remove Process",
            f"Remove '{proc.display_name}' from this list?\n\n"
            "This only stops the app from watching it. Any processes running "
            "from it are left running.",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self._processes.remove(proc)
        self._groups.pop(source_path, None)
        self._render()

        try:
            remove_process_from_config(self._config_path, proc.path)
        except ConfigError as exc:
            QMessageBox.warning(
                self,
                "Could Not Save Config",
                f"The process was removed for this session, but saving it failed: {exc}",
            )

        self.changed.emit()

    def _on_kill_clicked(self, key: RowKey) -> None:
        source_path, pid = key
        if pid is None:
            return
        proc = self._config_for(source_path)
        if proc is None:
            return

        reply = QMessageBox.question(
            self,
            "Kill Process",
            f"Kill process {pid} of '{proc.display_name}'?\n\n"
            "The process is ended immediately. Anything it was in the middle of "
            "may be lost.",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        # The dialog runs a nested event loop, so polls keep landing while the
        # user reads it. If that process exited and the source respawned in the
        # meantime, the PID they agreed to kill may now belong to a different
        # process -- and this is immediate and irreversible.
        if pid not in {inst.pid for inst in self._groups.get(source_path, [])}:
            self._logger.warning(
                f"{proc.display_name}: PID {pid} was gone by the time the kill was "
                f"confirmed; nothing was killed"
            )
            return

        self._busy_pids.add(pid)
        self._render()

        worker = ActionWorker(lambda p=pid, label=proc.display_name: self._controller.kill(p, label))
        worker.action_finished.connect(lambda _result, p=pid: self._on_kill_finished(p))
        self._workers.append(worker)
        worker.finished.connect(
            lambda w=worker: self._workers.remove(w) if w in self._workers else None
        )
        worker.start()

    def _on_kill_finished(self, pid: int) -> None:
        self._busy_pids.discard(pid)
        self._render()
        # The window bumps its epoch and re-polls, so the row goes now rather
        # than lingering until the next tick.
        self.changed.emit()
```

- [ ] **Step 4: Run the whole suite**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add ui/process_panel.py tests/test_process_panel.py
git commit -m "feat: add, remove, rename and kill tracked processes"
```

---

### Task 9: `PollResult` and a poll worker that reads both

**Files:**
- Modify: `worker.py`
- Modify: `tests/test_worker.py` (the existing `PollWorker` tests assert on the old signal payload and are updated here)

**Interfaces:**
- Consumes: `ProcessController.poll`.
- Produces: `PollResult(services: Dict[str, ServiceInfo], processes: Optional[Dict[str, List[ProcessInfo]]])`; `PollWorker(controller, services, process_controller=None, processes=(), parent=None)` emitting `poll_finished = Signal(object)`.

- [ ] **Step 1: Write the failing tests**

Update the existing `PollWorker` tests in `tests/test_worker.py` to unpack `PollResult`, and add:

```python
from process_manager import ProcessInfo
from worker import PollResult


class StubProcessController:
    def __init__(self, groups=None, error=None):
        self.groups = groups if groups is not None else {}
        self.error = error

    def poll(self, processes):
        if self.error is not None:
            raise self.error
        return dict(self.groups)


def test_poll_worker_carries_both_halves(qtbot_or_none=None):
    from worker import PollWorker

    services = {"Spooler": ServiceInfo(name="Spooler", status=ServiceStatus.RUNNING, pid=4)}
    groups = {"c:\\w.exe": [ProcessInfo(pid=1, name="w.exe", path="C:\\w.exe", create_time=0.0)]}
    worker = PollWorker(
        StubController(services), [], StubProcessController(groups), []
    )

    captured = []
    worker.poll_finished.connect(captured.append)
    worker.run()

    assert captured[0] == PollResult(services=services, processes=groups)


def test_poll_worker_reports_a_failed_process_scan_as_none():
    """None means "leave the process table alone". An empty dict would mean
    "every source has nothing running", flipping every row to Not exist because
    psutil hiccuped."""
    from worker import PollWorker

    worker = PollWorker(
        StubController({}), [], StubProcessController(error=RuntimeError("boom")), []
    )

    captured = []
    worker.poll_finished.connect(captured.append)
    worker.run()

    assert captured[0].processes is None
    assert captured[0].services == {}


def test_poll_worker_without_a_process_controller_reports_none():
    from worker import PollWorker

    worker = PollWorker(StubController({}), [])

    captured = []
    worker.poll_finished.connect(captured.append)
    worker.run()

    assert captured[0].processes is None
```

`StubController` here is whatever `tests/test_worker.py` already uses for the service controller; adapt the constructor call to it rather than introducing a second stub.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest tests/test_worker.py -v`
Expected: FAIL — `ImportError: cannot import name 'PollResult'`

- [ ] **Step 3: Write the implementation**

In `worker.py`, add imports and the dataclass:

```python
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from config import ProcessConfig, ServiceConfig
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
```

Replace `PollWorker` with:

```python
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
        self._services = services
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
```

- [ ] **Step 4: Run the whole suite**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest -v`
Expected: FAIL in `tests/test_main_window.py` — `MainWindow._on_poll_finished` still expects a dict. Task 10 fixes that. If you are running tasks in isolation, confirm `tests/test_worker.py` passes and move on.

- [ ] **Step 5: Commit**

```bash
git add worker.py tests/test_worker.py
git commit -m "feat: read services and processes in one poll"
```

---

### Task 10: Wire the panel into `MainWindow`

**Files:**
- Modify: `ui/main_window.py`
- Test: `tests/test_main_window.py` (extend, and update the poll-result stubs)

**Interfaces:**
- Consumes: `ProcessPanel`, `PollResult`.
- Produces: `MainWindow(app_config, controller, log_emitter, config_path, process_controller=None)`; attributes `process_panel`, `tables_splitter`.

`process_controller` is keyword-with-default so the existing tests that build a `MainWindow` with four arguments keep working.

- [ ] **Step 1: Write the failing tests**

In `tests/test_main_window.py`, the existing stub poll results must become `PollResult`. Find where the tests call `window._on_poll_finished(epoch, results)` and wrap the dict: `window._on_poll_finished(epoch, PollResult(services=results))`. Then append:

```python
from worker import PollResult


def test_process_table_is_left_alone_when_the_scan_failed(tmp_path):
    window = make_window()  # the module's existing helper
    window._on_poll_finished(window._action_epoch, PollResult(services={}, processes=None))

    # No crash, and the panel was never handed a grouping.
    assert window.process_panel.table.rowCount() == 0


def test_tables_splitter_sizes_are_saved_on_close(tmp_path):
    window = make_window()
    window.tables_splitter.setSizes([320, 180])

    fields = window._changed_layout_fields()

    assert fields["tables_splitter_sizes"] == [320, 180]


def test_unchanged_tables_splitter_is_not_written(tmp_path):
    window = make_window()
    sizes = list(window.tables_splitter.sizes())
    window._app_config.main_window.tables_splitter_sizes = sizes

    assert "tables_splitter_sizes" not in window._changed_layout_fields()


def test_service_bulk_run_leaves_process_controls_enabled(tmp_path):
    window = make_window()

    window._set_bulk_buttons_enabled(False)

    assert window.process_panel.add_process_button.isEnabled() is True
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest tests/test_main_window.py -v`
Expected: FAIL — `AttributeError: 'MainWindow' object has no attribute 'process_panel'`

- [ ] **Step 3: Write the implementation**

Add the imports:

```python
from ui.process_panel import ProcessPanel
from worker import ActionWaitBridge, ActionWorker, PollResult, PollWorker
```

Accept the controller in `__init__` (keyword, defaulted) and build the panel. Replace the construction of `table_pane` in `_build_ui` so the top pane holds an inner splitter:

```python
        # The buttons act on the table, so they share its pane and move with it
        # when the split is dragged.
        services_pane = QWidget()
        services_layout = QVBoxLayout(services_pane)
        services_layout.setContentsMargins(0, 0, 0, 0)
        services_layout.addWidget(self.table)
        services_layout.addLayout(add_row)
        services_layout.addLayout(bulk_row)

        self.process_panel = ProcessPanel(
            self._process_controller,
            self._app_config.processes,
            self._config_path,
            self._app_config.add_process_window.refresh_interval_seconds,
        )
        # An add, a removal or a kill all change what the next poll should read,
        # and all of them make a poll still in flight stale.
        self.process_panel.changed.connect(self._on_processes_changed)

        # The two tables split the top pane between them; the outer splitter
        # keeps meaning "tables above, log below", so main_window.splitter_sizes
        # still means what it always did and old configs restore correctly.
        self.tables_splitter = QSplitter(Qt.Orientation.Vertical)
        self.tables_splitter.addWidget(services_pane)
        self.tables_splitter.addWidget(self.process_panel)
        self.tables_splitter.setChildrenCollapsible(False)

        table_pane = self.tables_splitter
```

The rest of `_build_ui` is unchanged — it adds `table_pane` to `self.splitter`.

In `__init__`, store the controller before `_build_ui()` runs:

```python
        self._process_controller = process_controller
```

Restore the inner sizes alongside the outer ones:

```python
    def _restore_tables_splitter_sizes(self, sizes: Optional[List[int]]) -> None:
        if sizes is not None:
            self.tables_splitter.setSizes(sizes)
            return
        total = max(self.height(), sum(_DEFAULT_TABLES_SPLIT_RATIO))
        top = total * _DEFAULT_TABLES_SPLIT_RATIO[0] // sum(_DEFAULT_TABLES_SPLIT_RATIO)
        self.tables_splitter.setSizes([top, total - top])
```

with, beside `_DEFAULT_SPLIT_RATIO`:

```python
# Services get the larger share: the list is usually longer, and processes are a
# readout rather than something you act on row by row.
_DEFAULT_TABLES_SPLIT_RATIO = (2, 1)
```

Call it from `__init__` next to the existing restore:

```python
        self._restore_tables_splitter_sizes(app_config.main_window.tables_splitter_sizes)
```

Feed the panel from the poll, and change the signature of `_on_poll_finished`:

```python
    def _on_poll_finished(self, epoch: int, result: PollResult) -> None:
        self._polling = False
        if self._poll_pending:
            self._start_poll()

        if epoch != self._action_epoch:
            return

        self._last_refresh = time.monotonic()
        self._update_refresh_age()

        if result.processes is not None:
            # None means the scan failed; the table keeps what it had rather than
            # reporting every source as gone.
            self.process_panel.apply_poll(result.processes)

        results = result.services
        for row, svc in enumerate(self._services):
            ...  # body unchanged from here
```

Pass the process side into the worker in `_start_poll`:

```python
        worker = PollWorker(
            self._controller,
            self._services,
            self._process_controller,
            self.process_panel.tracked(),
        )
```

Add the handler:

```python
    def _on_processes_changed(self) -> None:
        # Any poll still in flight read the machine before this change landed.
        self._action_epoch += 1
        self._start_poll()
```

Extend `_changed_layout_fields` to cover the inner splitter — insert after the existing `splitter_sizes` block:

```python
        tables_sizes = list(self.tables_splitter.sizes())
        # A window closed before it was ever laid out reports zero-height panes;
        # persisting that would write a config the app then refuses to load.
        if len(tables_sizes) == 2 and all(size > 0 for size in tables_sizes):
            if tables_sizes != saved.tables_splitter_sizes:
                fields["tables_splitter_sizes"] = tables_sizes
```

Leave `_set_bulk_buttons_enabled` alone. No bulk action holds a reference to the process list, so nothing in the panel needs disabling — that is the behaviour the new test pins.

- [ ] **Step 4: Run the whole suite**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add ui/main_window.py tests/test_main_window.py
git commit -m "feat: show the processes table under the services table"
```

---

### Task 11: Application wiring and documentation

**Files:**
- Modify: `main.py`
- Modify: `README.md`
- Test: `tests/test_main.py` (extend if it asserts on `MainWindow`'s arguments)

**Interfaces:**
- Consumes: everything above.
- Produces: a running app.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_main.py`:

```python
def test_main_builds_a_process_controller(tmp_path, monkeypatch):
    """The window is useless without one: every process row would stay blank."""
    import main as main_module

    captured = {}

    class FakeWindow:
        def __init__(self, app_config, controller, log_emitter, config_path,
                     process_controller=None):
            captured["process_controller"] = process_controller

        def show(self):
            pass

    monkeypatch.setattr(main_module, "MainWindow", FakeWindow)
    monkeypatch.setattr(main_module, "is_admin", lambda: True)
    monkeypatch.setattr(main_module.QApplication, "exec", lambda self: 0)

    config = tmp_path / "config.json"
    main_module.main(["--config", str(config)]) if config.exists() else None
    main_module.create_default_config(str(config))
    main_module.main(["--config", str(config)])

    assert captured["process_controller"] is not None
```

If `tests/test_main.py` already has a harness for stubbing `MainWindow` and `QApplication`, use it instead of the above rather than adding a second one.

- [ ] **Step 2: Run the test to verify it fails**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest tests/test_main.py -v`
Expected: FAIL — `KeyError: 'process_controller'` or `TypeError` on the unexpected keyword.

- [ ] **Step 3: Write the implementation**

In `main.py`, add the imports:

```python
from process_controller import ProcessController
from process_manager import PsutilProcessBackend
```

and build the controller beside the service one, passing it to the window:

```python
    process_controller = ProcessController(PsutilProcessBackend(), logger)

    window = MainWindow(
        app_config, controller, log_emitter, config_path, process_controller
    )
```

- [ ] **Step 4: Run the whole suite**

Run: `$env:QT_QPA_PLATFORM='offscreen'; python -m pytest -v`
Expected: PASS.

- [ ] **Step 5: Update the README**

Add to the intro paragraph that the window carries a second table for ordinary processes. Then add these sections, matching the existing prose style:

- **Configure** — document `processes` (optional array of `{path, display_name}`), `add_process_window.refresh_interval_seconds`, and `main_window.tables_splitter_sizes`, and update the example JSON to include them.
- **Watching processes** — a source is an executable, identified by its full path; one source shows one row per running instance, ordered by start time; a source with nothing running keeps one row reading `Not exist`; the name, the trash button and the rename all live on the group's first row.
- **Adding processes from the app** — the dialog lists one row per running process, but adds the executable, so **Add all** over fourteen `chrome.exe` rows adds one entry. Processes whose path Windows will not disclose are listed greyed out, because a process the app cannot identify is one it cannot track.
- **Killing a process** — the ✕ beside a PID ends that process immediately after a confirmation. State plainly that the `svchost.exe` refusal documented under *Force-kill safety* does **not** apply here: that guard exists because stopping a service can force-kill a process you never named, and here you named it.
- Under *Force-kill safety*, add a sentence pointing at the above so the two kill paths are not confused.
- State that processes take no part in **Stop All** / **Start All** / **Restart All**, and that those buttons' counts and log summaries cover services only.

- [ ] **Step 6: Run the app and confirm by eye**

Run: `python main.py`

Check: both tables appear with a draggable divider; adding a process from the dialog gives it a row; starting a second copy of that executable adds a second row with a blank name; killing one leaves the other in place; killing the last leaves one row reading `Not exist`; the divider position survives a restart.

- [ ] **Step 7: Commit**

```bash
git add main.py README.md tests/test_main.py
git commit -m "feat: wire the process table into the app and document it"
```

---

## Self-review notes

Checked against the spec:

- Every spec section maps to a task: data model → 1–2, config → 2–4, backend → 1, controller → 5, polling → 9, layout → 10, panel and rendering → 7, actions → 8, dialog → 6, error handling → spread across 1/5/8/9, testing → each task's tests, files → all.
- Names are consistent across tasks: `normalized_path`, `find_by_paths`, `ProcessInfo.create_time`, `ProcessPanel.apply_poll`, `ProcessPanel.tracked`, `PollResult.processes`, `_on_processes_changed`.
- Two known coupling points, both called out in the tasks that cause them: Task 9 leaves `tests/test_main_window.py` red until Task 10, and Task 7 leaves four handlers as no-ops until Task 8. Run 9 and 10 together, and 7 and 8 together, if you want a green suite at every commit.
