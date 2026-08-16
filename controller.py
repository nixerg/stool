import time
from dataclasses import dataclass
from typing import Callable, Dict, List

from config import ServiceConfig
from service_manager import InstalledService, ServiceBackend, ServiceInfo, ServiceStatus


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

    def list_installed_services(self) -> List[InstalledService]:
        """Enumerate every service installed on the machine. Unlike poll_all this
        re-raises: an empty list and a failed enumeration look identical to the
        caller otherwise, and the dialog needs to tell the user which happened."""
        try:
            return self._backend.list_all_services()
        except Exception as exc:
            self._logger.error(f"Could not list installed services: {exc}")
            raise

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
        info = self._query_while_waiting(svc)
        if info is None:
            # The very first query failed: nothing is known, so no PID to fall back on.
            info = ServiceInfo(name=svc.name, status=ServiceStatus.UNKNOWN, pid=None)
        else:
            while info.status != ServiceStatus.STOPPED and self._time() < deadline:
                self._sleep(self._wait_poll_interval)
                next_info = self._query_while_waiting(svc)
                if next_info is None:
                    # Backend is erroring; stop waiting and act on the last known info.
                    break
                info = next_info

        if info.status == ServiceStatus.STOPPED:
            self._logger.info(f"{svc.display_name}: stopped")
            return ActionResult(svc.name, "stop", True, "stopped")

        if info.pid:
            if self._backend.is_shared_host_process(info.pid):
                self._logger.error(
                    f"{svc.display_name}: refused to kill PID {info.pid} — it is a shared host "
                    f"process (svchost.exe), killing it could affect unrelated services"
                )
                return ActionResult(svc.name, "stop", False, "refused to kill shared host process")
            try:
                self._backend.kill_pid(info.pid)
            except Exception as exc:
                self._logger.error(f"{svc.display_name}: kill failed: {exc}")
                return ActionResult(svc.name, "stop", False, f"kill failed: {exc}")
            self._logger.info(f"{svc.display_name}: did not stop gracefully, killed PID {info.pid}")
            return ActionResult(svc.name, "stop", True, f"killed PID {info.pid}")

        self._logger.error(f"{svc.display_name}: did not stop and no PID known, cannot kill")
        return ActionResult(svc.name, "stop", False, "did not stop, no PID known, cannot kill")

    def kill_service_process(self, svc: ServiceConfig, pid: int) -> ActionResult:
        """Kill a service's process outright, skipping the graceful stop.

        The user asked for this explicitly, but the shared-host guard still
        applies: killing an svchost.exe would take unrelated services down with
        it, and no confirmation dialog makes that a reasonable thing to do."""
        self._logger.info(f"{svc.display_name}: kill of PID {pid} requested")

        if self._backend.is_shared_host_process(pid):
            self._logger.error(
                f"{svc.display_name}: refused to kill PID {pid} — it is a shared host "
                f"process (svchost.exe), killing it could affect unrelated services"
            )
            return ActionResult(svc.name, "kill", False, "refused to kill shared host process")

        try:
            self._backend.kill_pid(pid)
        except Exception as exc:
            self._logger.error(f"{svc.display_name}: kill of PID {pid} failed: {exc}")
            return ActionResult(svc.name, "kill", False, f"kill failed: {exc}")

        self._logger.info(f"{svc.display_name}: killed PID {pid}")
        return ActionResult(svc.name, "kill", True, f"killed PID {pid}")

    def _query_while_waiting(self, svc: ServiceConfig):
        """Query status inside the stop wait loop, returning None if the backend
        raised (logged) so the caller can stop waiting instead of propagating."""
        try:
            return self._backend.query_status(svc.name)
        except Exception as exc:
            self._logger.error(f"{svc.display_name}: status query failed while waiting: {exc}")
            return None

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
