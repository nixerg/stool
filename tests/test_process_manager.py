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
    # The older process deliberately carries the HIGHER pid: Windows reuses pids,
    # so an ordering that agreed with pid order here would prove nothing.
    install_psutil([
        FakeProc(4812, "worker.exe", WORKER, create_time=200.0),
        FakeProc(9104, "worker.exe", WORKER, create_time=100.0),
    ])
    key = normalized_path(WORKER)

    result = PsutilProcessBackend().find_by_paths({key})

    assert [p.pid for p in result[key]] == [9104, 4812]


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
