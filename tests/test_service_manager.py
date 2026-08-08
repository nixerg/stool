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
    assert info.pid == 4210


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
