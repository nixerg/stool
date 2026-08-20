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
