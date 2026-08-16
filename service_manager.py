from dataclasses import dataclass
from enum import Enum
from typing import List, Optional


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


@dataclass
class InstalledService:
    """A service present on the machine, as reported by the SCM — not necessarily
    one this app controls."""
    name: str
    display_name: str


class ServiceBackend:
    def query_status(self, name: str) -> ServiceInfo:
        raise NotImplementedError

    def list_all_services(self) -> List["InstalledService"]:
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

_SHARED_HOST_PROCESS_NAME = "svchost.exe"


class WindowsServiceBackend(ServiceBackend):
    def query_status(self, name: str) -> ServiceInfo:
        import win32serviceutil
        import win32service
        import pywintypes

        hscm = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
        try:
            try:
                hs = win32serviceutil.SmartOpenService(hscm, name, win32service.SERVICE_QUERY_STATUS)
            except pywintypes.error as exc:
                if exc.winerror == _SERVICE_NOT_FOUND_WINERROR:
                    return ServiceInfo(name=name, status=ServiceStatus.NOT_INSTALLED, pid=None)
                raise

            try:
                status = win32service.QueryServiceStatusEx(hs)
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
        return ServiceInfo(name=name, status=mapped_status, pid=pid)

    def list_all_services(self) -> List[InstalledService]:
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
