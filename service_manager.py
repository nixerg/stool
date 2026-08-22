from dataclasses import dataclass
from enum import Enum


class ServiceStatus(str, Enum):
    RUNNING = "Running"
    STOPPED = "Stopped"
    START_PENDING = "Starting"
    STOP_PENDING = "Stopping"
    NOT_INSTALLED = "Not Installed"
    UNKNOWN = "Unknown"


class ServiceStartType(str, Enum):
    AUTOMATIC = "Automatic"
    MANUAL = "Manual"
    DISABLED = "Disabled"


@dataclass
class ServiceInfo:
    name: str
    status: ServiceStatus
    pid: int | None
    # How the service is configured to start. Read alongside the status because
    # it comes off the same service handle, not because it changes often -- the
    # UI shows it so a disabled service's "why won't it start" answers itself.
    start_type: ServiceStartType | None = None


@dataclass
class InstalledService:
    """A service present on the machine, as reported by the SCM — not necessarily
    one this app controls."""
    name: str
    display_name: str


class ServiceBackend:
    def query_status(self, name: str) -> ServiceInfo:
        raise NotImplementedError

    def list_all_services(self) -> list["InstalledService"]:
        raise NotImplementedError

    def start(self, name: str) -> None:
        raise NotImplementedError

    def stop(self, name: str) -> None:
        raise NotImplementedError

    def kill_pid(self, pid: int) -> None:
        raise NotImplementedError

    def is_shared_host_process(self, pid: int) -> bool:
        raise NotImplementedError


_SERVICE_NOT_FOUND_WINERROR = 1060
_SERVICE_ALREADY_RUNNING_WINERROR = 1056
_SERVICE_NOT_ACTIVE_WINERROR = 1062

# QueryServiceConfig's dwStartType values (win32service.SERVICE_*_START).
_START_TYPE_MAP = {
    2: ServiceStartType.AUTOMATIC,  # SERVICE_AUTO_START
    3: ServiceStartType.MANUAL,     # SERVICE_DEMAND_START
    4: ServiceStartType.DISABLED,   # SERVICE_DISABLED
}
# Boot/system start belong to drivers; a WIN32 service never reports them, and
# if one somehow does its row reads "—" rather than a wrong word.

_SHARED_HOST_PROCESS_NAME = "svchost.exe"


class WindowsServiceBackend(ServiceBackend):
    def query_status(self, name: str) -> ServiceInfo:
        import win32serviceutil
        import win32service
        import pywintypes

        hscm = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
        try:
            # The start type is a bonus column; the status is the point. A service
            # can grant query-status and refuse query-config -- protected services
            # are the usual case -- and asking for both in one open turns a
            # perfectly readable status into ACCESS_DENIED. So the wider access is
            # tried first and dropped on refusal, rather than costing the row its
            # status, its PID and its kill button once per poll tick.
            hs = None
            failure = None
            can_read_config = True
            for access in (
                win32service.SERVICE_QUERY_STATUS | win32service.SERVICE_QUERY_CONFIG,
                win32service.SERVICE_QUERY_STATUS,
            ):
                try:
                    hs = win32serviceutil.SmartOpenService(hscm, name, access)
                    break
                except pywintypes.error as exc:
                    if exc.winerror == _SERVICE_NOT_FOUND_WINERROR:
                        return ServiceInfo(name=name, status=ServiceStatus.NOT_INSTALLED, pid=None)
                    # Refused even the status-only open: nothing left to narrow.
                    failure = exc
                    can_read_config = False
            if hs is None:
                raise failure

            try:
                status = win32service.QueryServiceStatusEx(hs)
                raw_start_type = None
                if can_read_config:
                    try:
                        # Index 1 of the QUERY_SERVICE_CONFIG tuple is dwStartType.
                        raw_start_type = win32service.QueryServiceConfig(hs)[1]
                    except pywintypes.error:
                        # Opened for config and refused it anyway. The status has
                        # already been read and stands; only the column goes blank.
                        raw_start_type = None
            finally:
                win32service.CloseServiceHandle(hs)
        finally:
            win32service.CloseServiceHandle(hscm)

        state = status["CurrentState"]
        state_map = {
            win32service.SERVICE_RUNNING: ServiceStatus.RUNNING,
            win32service.SERVICE_STOPPED: ServiceStatus.STOPPED,
            win32service.SERVICE_START_PENDING: ServiceStatus.START_PENDING,
            win32service.SERVICE_STOP_PENDING: ServiceStatus.STOP_PENDING,
        }
        mapped_status = state_map.get(state, ServiceStatus.UNKNOWN)
        raw_pid = status.get("ProcessId") or None
        if mapped_status in (ServiceStatus.STOPPED, ServiceStatus.NOT_INSTALLED, ServiceStatus.UNKNOWN):
            pid = None
        else:
            pid = raw_pid
        start_type = _START_TYPE_MAP.get(raw_start_type)
        return ServiceInfo(name=name, status=mapped_status, pid=pid, start_type=start_type)

    def list_all_services(self) -> list[InstalledService]:
        import win32service

        hscm = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_ENUMERATE_SERVICE)
        try:
            entries = win32service.EnumServicesStatus(
                hscm, win32service.SERVICE_WIN32, win32service.SERVICE_STATE_ALL
            )
        finally:
            win32service.CloseServiceHandle(hscm)

        services = [
            # A few services report an empty display name; the short name is all
            # the user has to go on in that case.
            InstalledService(name=name, display_name=display_name or name)
            for name, display_name, _status in entries
        ]
        services.sort(key=lambda svc: svc.display_name.lower())
        return services

    def start(self, name: str) -> None:
        import win32serviceutil
        import pywintypes

        try:
            win32serviceutil.StartService(name)
        except pywintypes.error as exc:
            # Already running is the desired end state, not a failure.
            if exc.winerror == _SERVICE_ALREADY_RUNNING_WINERROR:
                return
            raise

    def stop(self, name: str) -> None:
        import win32serviceutil
        import pywintypes

        try:
            win32serviceutil.StopService(name)
        except pywintypes.error as exc:
            # Already stopped is the desired end state, not a failure.
            if exc.winerror == _SERVICE_NOT_ACTIVE_WINERROR:
                return
            raise

    def kill_pid(self, pid: int) -> None:
        import psutil
        psutil.Process(pid).kill()

    def is_shared_host_process(self, pid: int) -> bool:
        import psutil

        try:
            return psutil.Process(pid).name().lower() == _SHARED_HOST_PROCESS_NAME
        except psutil.NoSuchProcess:
            return False
