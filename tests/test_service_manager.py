import sys
import types
import pytest

from service_manager import (
    InstalledService,
    ServiceInfo,
    ServiceStartType,
    ServiceStatus,
    WindowsServiceBackend,
)


class FakePywintypesError(Exception):
    def __init__(self, winerror, funcname="", strerror=""):
        super().__init__(strerror or funcname)
        self.winerror = winerror


_FAKE_SCM_HANDLE = object()
_FAKE_SERVICE_HANDLE = object()


@pytest.fixture
def fake_win32(monkeypatch):
    """Installs fake win32serviceutil/win32service/pywintypes modules into sys.modules
    so WindowsServiceBackend (which imports them lazily) can be exercised without
    pywin32 actually being installed.

    query_status opens an SCM handle, opens a service handle via SmartOpenService,
    calls win32service.QueryServiceStatusEx(handle) and closes both handles, so the
    fakes mirror that call shape. Opened/closed handles are recorded so tests can
    assert handles don't leak."""
    closed_handles = []

    fake_win32service = types.SimpleNamespace(
        SERVICE_STOPPED=1,
        SERVICE_START_PENDING=2,
        SERVICE_STOP_PENDING=3,
        SERVICE_RUNNING=4,
        SERVICE_QUERY_STATUS=0x0004,
        SERVICE_QUERY_CONFIG=0x0002,
        SC_MANAGER_CONNECT=0x0001,
        SC_MANAGER_ENUMERATE_SERVICE=0x0004,
        SERVICE_WIN32=0x0000003B,
        SERVICE_STATE_ALL=0x00000003,
        OpenSCManager=lambda machine, db, access: _FAKE_SCM_HANDLE,
        QueryServiceStatusEx=None,  # set per-test
        # Index 1 of the tuple is dwStartType; 3 = SERVICE_DEMAND_START.
        QueryServiceConfig=lambda handle: ("", 3, 0, "", "", 0, (), "", ""),
        EnumServicesStatus=None,  # set per-test
        CloseServiceHandle=closed_handles.append,
    )
    fake_pywintypes = types.SimpleNamespace(error=FakePywintypesError)
    fake_win32serviceutil = types.SimpleNamespace(
        SmartOpenService=lambda hscm, name, access: _FAKE_SERVICE_HANDLE,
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
        closed_handles=closed_handles,
    )


def test_query_status_running(fake_win32):
    fake_win32.win32service.QueryServiceStatusEx = lambda handle: {
        "CurrentState": fake_win32.win32service.SERVICE_RUNNING,
        "ProcessId": 4210,
    }

    backend = WindowsServiceBackend()
    info = backend.query_status("Spooler")

    assert info == ServiceInfo(
        name="Spooler", status=ServiceStatus.RUNNING, pid=4210, start_type=ServiceStartType.MANUAL
    )


def test_query_status_stopped_has_no_pid(fake_win32):
    fake_win32.win32service.QueryServiceStatusEx = lambda handle: {
        "CurrentState": fake_win32.win32service.SERVICE_STOPPED,
        "ProcessId": 0,
    }

    backend = WindowsServiceBackend()
    info = backend.query_status("Spooler")

    assert info == ServiceInfo(
        name="Spooler", status=ServiceStatus.STOPPED, pid=None, start_type=ServiceStartType.MANUAL
    )


def test_query_status_pending_states(fake_win32):
    fake_win32.win32service.QueryServiceStatusEx = lambda handle: {
        "CurrentState": fake_win32.win32service.SERVICE_STOP_PENDING,
        "ProcessId": 4210,
    }

    backend = WindowsServiceBackend()
    info = backend.query_status("Spooler")

    assert info.status == ServiceStatus.STOP_PENDING
    assert info.pid == 4210


def test_query_status_not_installed(fake_win32):
    def raise_not_found(hscm, name, access):
        raise fake_win32.pywintypes.error(1060, "OpenService", "service does not exist")

    fake_win32.win32serviceutil.SmartOpenService = raise_not_found

    backend = WindowsServiceBackend()
    info = backend.query_status("NoSuchService")

    assert info == ServiceInfo(name="NoSuchService", status=ServiceStatus.NOT_INSTALLED, pid=None)


_START_TYPE_TESTS = [
    (2, ServiceStartType.AUTOMATIC),
    (3, ServiceStartType.MANUAL),
    (4, ServiceStartType.DISABLED),
]


def test_query_status_reads_the_start_type(fake_win32):
    fake_win32.win32service.QueryServiceStatusEx = lambda handle: {
        "CurrentState": fake_win32.win32service.SERVICE_RUNNING,
        "ProcessId": 4210,
    }
    for raw, expected in _START_TYPE_TESTS:
        fake_win32.win32service.QueryServiceConfig = lambda handle, raw=raw: ("", raw, 0, "", "", 0, (), "", "")
        info = WindowsServiceBackend().query_status("Spooler")

        assert info.start_type is expected


def test_query_status_maps_an_unknown_start_type_to_none(fake_win32):
    """Boot and system start belong to drivers; if one reports here anyway the
    row reads with no start type rather than a wrong word."""
    fake_win32.win32service.QueryServiceStatusEx = lambda handle: {
        "CurrentState": fake_win32.win32service.SERVICE_RUNNING,
        "ProcessId": 4210,
    }
    fake_win32.win32service.QueryServiceConfig = lambda handle: ("", 0, 0, "", "", 0, (), "", "")

    info = WindowsServiceBackend().query_status("Spooler")

    assert info.start_type is None


def test_query_status_not_installed_has_no_start_type(fake_win32):
    def raise_not_found(hscm, name, access):
        raise fake_win32.pywintypes.error(1060, "SmartOpenService", "no such service")

    fake_win32.win32serviceutil.SmartOpenService = raise_not_found

    info = WindowsServiceBackend().query_status("GhostSvc")

    assert info.start_type is None

def test_query_status_reraises_other_errors(fake_win32):
    def raise_other(hscm, name, access):
        raise fake_win32.pywintypes.error(5, "OpenService", "access denied")

    fake_win32.win32serviceutil.SmartOpenService = raise_other

    backend = WindowsServiceBackend()
    with pytest.raises(fake_win32.pywintypes.error):
        backend.query_status("Spooler")


def test_query_status_opens_service_handle_with_query_access(fake_win32):
    opened = []

    def record_open(hscm, name, access):
        opened.append((hscm, name, access))
        return _FAKE_SERVICE_HANDLE

    fake_win32.win32serviceutil.SmartOpenService = record_open
    fake_win32.win32service.QueryServiceStatusEx = lambda handle: {
        "CurrentState": fake_win32.win32service.SERVICE_RUNNING,
        "ProcessId": 4210,
    }

    backend = WindowsServiceBackend()
    backend.query_status("Spooler")

    assert opened == [(
        _FAKE_SCM_HANDLE,
        "Spooler",
        fake_win32.win32service.SERVICE_QUERY_STATUS | fake_win32.win32service.SERVICE_QUERY_CONFIG,
    )]


def test_query_status_closes_both_handles(fake_win32):
    fake_win32.win32service.QueryServiceStatusEx = lambda handle: {
        "CurrentState": fake_win32.win32service.SERVICE_RUNNING,
        "ProcessId": 4210,
    }

    backend = WindowsServiceBackend()
    backend.query_status("Spooler")

    assert fake_win32.closed_handles == [_FAKE_SERVICE_HANDLE, _FAKE_SCM_HANDLE]


def test_query_status_closes_handles_when_query_raises(fake_win32):
    def raise_query(handle):
        raise fake_win32.pywintypes.error(5, "QueryServiceStatusEx", "access denied")

    fake_win32.win32service.QueryServiceStatusEx = raise_query

    backend = WindowsServiceBackend()
    with pytest.raises(fake_win32.pywintypes.error):
        backend.query_status("Spooler")

    assert fake_win32.closed_handles == [_FAKE_SERVICE_HANDLE, _FAKE_SCM_HANDLE]


def test_query_status_closes_scm_handle_when_service_not_installed(fake_win32):
    def raise_not_found(hscm, name, access):
        raise fake_win32.pywintypes.error(1060, "OpenService", "service does not exist")

    fake_win32.win32serviceutil.SmartOpenService = raise_not_found

    backend = WindowsServiceBackend()
    backend.query_status("NoSuchService")

    assert fake_win32.closed_handles == [_FAKE_SCM_HANDLE]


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


def test_start_treats_already_running_as_success(fake_win32):
    def raise_already_running(name):
        raise fake_win32.pywintypes.error(1056, "StartService", "service already running")

    fake_win32.win32serviceutil.StartService = raise_already_running

    backend = WindowsServiceBackend()
    backend.start("Spooler")  # must not raise


def test_start_reraises_other_errors(fake_win32):
    def raise_other(name):
        raise fake_win32.pywintypes.error(5, "StartService", "access denied")

    fake_win32.win32serviceutil.StartService = raise_other

    backend = WindowsServiceBackend()
    with pytest.raises(fake_win32.pywintypes.error):
        backend.start("Spooler")


def test_stop_treats_not_active_as_success(fake_win32):
    def raise_not_active(name):
        raise fake_win32.pywintypes.error(1062, "StopService", "service has not been started")

    fake_win32.win32serviceutil.StopService = raise_not_active

    backend = WindowsServiceBackend()
    backend.stop("Spooler")  # must not raise


def test_stop_reraises_other_errors(fake_win32):
    def raise_other(name):
        raise fake_win32.pywintypes.error(5, "StopService", "access denied")

    fake_win32.win32serviceutil.StopService = raise_other

    backend = WindowsServiceBackend()
    with pytest.raises(fake_win32.pywintypes.error):
        backend.stop("Spooler")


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


class _FakeNoSuchProcess(Exception):
    pass


def _install_fake_psutil(monkeypatch, name_by_pid):
    class FakeProcess:
        def __init__(self, pid):
            if pid not in name_by_pid:
                raise _FakeNoSuchProcess(pid)
            self._name = name_by_pid[pid]

        def name(self):
            return self._name

    fake_psutil = types.SimpleNamespace(Process=FakeProcess, NoSuchProcess=_FakeNoSuchProcess)
    monkeypatch.setitem(sys.modules, "psutil", fake_psutil)


def test_is_shared_host_process_true_for_svchost(monkeypatch):
    _install_fake_psutil(monkeypatch, {4210: "svchost.exe"})

    backend = WindowsServiceBackend()

    assert backend.is_shared_host_process(4210) is True


def test_is_shared_host_process_is_case_insensitive(monkeypatch):
    _install_fake_psutil(monkeypatch, {4210: "SvcHost.EXE"})

    backend = WindowsServiceBackend()

    assert backend.is_shared_host_process(4210) is True


def test_is_shared_host_process_false_for_own_process(monkeypatch):
    _install_fake_psutil(monkeypatch, {4210: "MyService.exe"})

    backend = WindowsServiceBackend()

    assert backend.is_shared_host_process(4210) is False


def test_is_shared_host_process_false_when_process_gone(monkeypatch):
    _install_fake_psutil(monkeypatch, {})

    backend = WindowsServiceBackend()

    assert backend.is_shared_host_process(9999) is False


def test_list_all_services_returns_name_and_display_name(fake_win32):
    fake_win32.win32service.EnumServicesStatus = lambda hscm, svc_type, state: [
        ("Spooler", "Print Spooler", (0, 4, 0, 0, 0, 0, 0)),
        ("W32Time", "Windows Time", (0, 1, 0, 0, 0, 0, 0)),
    ]

    backend = WindowsServiceBackend()
    result = backend.list_all_services()

    assert result == [
        InstalledService(name="Spooler", display_name="Print Spooler"),
        InstalledService(name="W32Time", display_name="Windows Time"),
    ]


def test_list_all_services_sorts_by_display_name_case_insensitively(fake_win32):
    fake_win32.win32service.EnumServicesStatus = lambda hscm, svc_type, state: [
        ("zeta", "zeta service", ()),
        ("Alpha", "Alpha Service", ()),
        ("mid", "Middle Service", ()),
    ]

    backend = WindowsServiceBackend()
    result = backend.list_all_services()

    assert [s.name for s in result] == ["Alpha", "mid", "zeta"]


def test_list_all_services_falls_back_to_name_when_display_name_empty(fake_win32):
    fake_win32.win32service.EnumServicesStatus = lambda hscm, svc_type, state: [
        ("Spooler", "", ()),
    ]

    backend = WindowsServiceBackend()
    result = backend.list_all_services()

    assert result == [InstalledService(name="Spooler", display_name="Spooler")]


def test_list_all_services_enumerates_all_win32_services_in_any_state(fake_win32):
    calls = []

    def record_enum(hscm, svc_type, state):
        calls.append((hscm, svc_type, state))
        return []

    fake_win32.win32service.EnumServicesStatus = record_enum

    backend = WindowsServiceBackend()
    backend.list_all_services()

    assert calls == [(
        _FAKE_SCM_HANDLE,
        fake_win32.win32service.SERVICE_WIN32,
        fake_win32.win32service.SERVICE_STATE_ALL,
    )]


def test_list_all_services_opens_scm_with_enumerate_access(fake_win32):
    opened = []

    def record_open(machine, db, access):
        opened.append(access)
        return _FAKE_SCM_HANDLE

    fake_win32.win32service.OpenSCManager = record_open
    fake_win32.win32service.EnumServicesStatus = lambda hscm, svc_type, state: []

    backend = WindowsServiceBackend()
    backend.list_all_services()

    assert opened == [fake_win32.win32service.SC_MANAGER_ENUMERATE_SERVICE]


def test_list_all_services_closes_scm_handle(fake_win32):
    fake_win32.win32service.EnumServicesStatus = lambda hscm, svc_type, state: []

    backend = WindowsServiceBackend()
    backend.list_all_services()

    assert fake_win32.closed_handles == [_FAKE_SCM_HANDLE]


def test_list_all_services_closes_scm_handle_when_enumeration_raises(fake_win32):
    def raise_access_denied(hscm, svc_type, state):
        raise fake_win32.pywintypes.error(5, "EnumServicesStatus", "access denied")

    fake_win32.win32service.EnumServicesStatus = raise_access_denied

    backend = WindowsServiceBackend()
    with pytest.raises(fake_win32.pywintypes.error):
        backend.list_all_services()

    assert fake_win32.closed_handles == [_FAKE_SCM_HANDLE]


def test_query_status_falls_back_to_status_only_when_the_open_denies_query_config(fake_win32):
    """A protected service can grant query-status and refuse query-config. Asking
    for both in one open turns a perfectly readable status into ACCESS_DENIED, so
    a refused open is retried for status alone -- the Startup column is cosmetic
    and must not cost the app its core readout."""
    ws = fake_win32.win32service
    opened_with = []

    def smart_open(hscm, name, access):
        opened_with.append(access)
        if access & ws.SERVICE_QUERY_CONFIG:
            raise FakePywintypesError(5, "OpenService", "Access is denied.")
        return _FAKE_SERVICE_HANDLE

    fake_win32.win32serviceutil.SmartOpenService = smart_open
    ws.QueryServiceStatusEx = lambda handle: {
        "CurrentState": ws.SERVICE_RUNNING,
        "ProcessId": 4210,
    }

    backend = WindowsServiceBackend()
    info = backend.query_status("Spooler")

    assert info.status is ServiceStatus.RUNNING
    assert info.pid == 4210
    assert info.start_type is None
    assert opened_with == [
        ws.SERVICE_QUERY_STATUS | ws.SERVICE_QUERY_CONFIG,
        ws.SERVICE_QUERY_STATUS,
    ]
    # The retry must not leak the SCM handle or double-close a service handle.
    assert fake_win32.closed_handles == [_FAKE_SERVICE_HANDLE, _FAKE_SCM_HANDLE]


def test_query_status_survives_a_denied_query_config_call(fake_win32):
    """The open can succeed and the config read still fail. The status already
    read stands; only the start type is lost."""
    ws = fake_win32.win32service
    ws.QueryServiceStatusEx = lambda handle: {
        "CurrentState": ws.SERVICE_RUNNING,
        "ProcessId": 4210,
    }

    def denied(handle):
        raise FakePywintypesError(5, "QueryServiceConfig", "Access is denied.")

    ws.QueryServiceConfig = denied

    backend = WindowsServiceBackend()
    info = backend.query_status("Spooler")

    assert info.status is ServiceStatus.RUNNING
    assert info.pid == 4210
    assert info.start_type is None


def test_query_status_still_reports_a_missing_service_when_asked_for_config(fake_win32):
    """The not-installed shortcut must survive the retry: 1060 is an answer, not
    a permissions problem, and must not be retried into a second failure."""

    def smart_open(hscm, name, access):
        raise FakePywintypesError(1060, "OpenService", "not found")

    fake_win32.win32serviceutil.SmartOpenService = smart_open

    backend = WindowsServiceBackend()
    info = backend.query_status("Nope")

    assert info.status is ServiceStatus.NOT_INSTALLED
    assert info.start_type is None
