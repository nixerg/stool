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
        raw_pid = status.get("ProcessId") or None
        if mapped_status in (ServiceStatus.STOPPED, ServiceStatus.NOT_INSTALLED, ServiceStatus.UNKNOWN):
            pid = None
        else:
            pid = raw_pid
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
