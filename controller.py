import time
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Dict, List, Optional

from config import ServiceConfig
from service_manager import InstalledService, ServiceBackend, ServiceInfo, ServiceStatus


@dataclass
class ActionResult:
    service_name: str
    action: str
    success: bool
    message: str


class StopPhase(str, Enum):
    """Which of stop_service's two waits is running."""

    # Waiting for the service to stop of its own accord. Can be cut short.
    GRACEFUL = "graceful"
    # Process killed; waiting for the SCM to notice and report it stopped.
    AFTER_KILL = "after_kill"


class StopWait:
    """What stop_service reports, and asks about, while it waits during a stop.

    This default does nothing. Only the UI needs to watch a wait; the controller's
    own tests and any other caller want a stop that simply runs, and a null object
    keeps the wait loop free of "is anyone listening" branches."""

    def started(self, service_name: str, phase: StopPhase, seconds: float) -> None:
        pass

    def ended(self, service_name: str) -> None:
        pass

    def cancelled(self) -> bool:
        return False


_NO_WAIT = StopWait()


class ServiceController:
    def __init__(
        self,
        backend: ServiceBackend,
        default_kill_timeout: int,
        logger,
        sleep_func: Callable[[float], None] = time.sleep,
        time_func: Callable[[], float] = time.monotonic,
        wait_poll_interval: float = 0.5,
        start_timeout: float = 30,
    ):
        self._backend = backend
        self._default_kill_timeout = default_kill_timeout
        self._logger = logger
        self._sleep = sleep_func
        self._time = time_func
        self._wait_poll_interval = wait_poll_interval
        self._default_start_timeout = start_timeout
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

        # The backend only queues the start, and it swallows "already running" — which
        # is what the SCM answers for a service whose process was killed moments ago
        # and not yet reaped. Neither says the service came up, so confirm it did
        # rather than reporting a start nobody performed.
        timeout = self._start_timeout_for(svc)
        running = self._wait_for_status(svc, ServiceStatus.RUNNING, self._time() + timeout)
        if running is False:
            self._logger.error(
                f"{svc.display_name}: start requested but the service was not running "
                f"after {timeout}s"
            )
            return ActionResult(svc.name, "start", False, f"not running after {timeout}s")
        if running is None:
            self._logger.warning(f"{svc.display_name}: could not confirm the service is running")

        self._logger.info(f"{svc.display_name}: started")
        return ActionResult(svc.name, "start", True, "started")

    def _start_timeout_for(self, svc: ServiceConfig) -> float:
        """A service's own start timeout if it declares one, else the global default.
        Some services are simply slow to come up, and calling those a failure turns a
        bulk start's summary into a false report."""
        if svc.start_timeout_seconds is not None:
            return svc.start_timeout_seconds
        return self._default_start_timeout

    def stop_service(self, svc: ServiceConfig, wait: StopWait = _NO_WAIT) -> ActionResult:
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
        elif info.status != ServiceStatus.STOPPED:
            # Reported only when there is actually a wait: a service already stopped
            # by the first query would otherwise flash a countdown onto its row.
            wait.started(svc.name, StopPhase.GRACEFUL, timeout)
            try:
                while info.status != ServiceStatus.STOPPED and self._time() < deadline:
                    self._sleep(self._wait_poll_interval)
                    if wait.cancelled():
                        self._logger.info(
                            f"{svc.display_name}: not waiting out the rest of the stop "
                            f"timeout, killing now"
                        )
                        break
                    next_info = self._query_while_waiting(svc)
                    if next_info is None:
                        # Backend is erroring; stop waiting and act on the last known info.
                        break
                    info = next_info
            finally:
                # An erroring backend leaves the loop early, and a countdown still
                # running on a finished row is worse than no countdown.
                wait.ended(svc.name)

        if info.status == ServiceStatus.STOPPED:
            self._logger.info(f"{svc.display_name}: stopped")
            return ActionResult(svc.name, "stop", True, "stopped")

        if info.pid:
            refusal = self._refuses_to_kill(svc, info.pid, "stop")
            if refusal is not None:
                return refusal
            try:
                self._backend.kill_pid(info.pid)
            except Exception as exc:
                self._logger.error(f"{svc.display_name}: kill failed: {exc}")
                return ActionResult(svc.name, "stop", False, f"kill failed: {exc}")

            # Killing the process is asynchronous: it returns well before the SCM
            # notices the process is gone and moves the service to STOPPED. Until
            # it does, the service still counts as running and a start request is
            # rejected as "already running" — which start() treats as the desired
            # end state, so a restart would silently leave the service down.
            wait.started(svc.name, StopPhase.AFTER_KILL, timeout)
            try:
                stopped = self._wait_for_status(svc, ServiceStatus.STOPPED, self._time() + timeout)
            finally:
                wait.ended(svc.name)
            if stopped is False:
                self._logger.error(
                    f"{svc.display_name}: killed PID {info.pid} but the service is still not "
                    f"reported stopped after {timeout}s"
                )
                return ActionResult(
                    svc.name, "stop", False, f"killed PID {info.pid} but service still not stopped"
                )
            if stopped is None:
                # Status is unreadable, so the kill cannot be confirmed. Report success
                # anyway: refusing here would keep restart_service from even trying to
                # start the service, and a genuinely unreachable SCM fails the start
                # loudly rather than silently.
                self._logger.warning(
                    f"{svc.display_name}: killed PID {info.pid} but could not confirm it stopped"
                )

            self._logger.info(f"{svc.display_name}: did not stop gracefully, killed PID {info.pid}")
            return ActionResult(svc.name, "stop", True, f"killed PID {info.pid}")

        self._logger.error(f"{svc.display_name}: did not stop and no PID known, cannot kill")
        return ActionResult(svc.name, "stop", False, "did not stop, no PID known, cannot kill")

    def _refuses_to_kill(self, svc: ServiceConfig, pid: int, action: str):
        """The shared-host guard, or a refusal if it cannot be evaluated.

        Returns a failed ActionResult to hand straight back, or None to proceed.
        An unreadable process is treated as a refusal rather than a green light:
        this gates an irreversible kill, and a protected process raising
        AccessDenied is exactly the kind we least want to guess about."""
        try:
            shared = self._backend.is_shared_host_process(pid)
        except Exception as exc:
            self._logger.error(
                f"{svc.display_name}: refused to kill PID {pid} — could not check whether it "
                f"is a shared host process: {exc}"
            )
            return ActionResult(svc.name, action, False, "could not check for a shared host process")
        if shared:
            self._logger.error(
                f"{svc.display_name}: refused to kill PID {pid} — it is a shared host "
                f"process (svchost.exe), killing it could affect unrelated services"
            )
            return ActionResult(svc.name, action, False, "refused to kill shared host process")
        return None

    def kill_service_process(self, svc: ServiceConfig, pid: int) -> ActionResult:
        """Kill a service's process outright, skipping the graceful stop.

        The user asked for this explicitly, but the shared-host guard still
        applies: killing an svchost.exe would take unrelated services down with
        it, and no confirmation dialog makes that a reasonable thing to do."""
        self._logger.info(f"{svc.display_name}: kill of PID {pid} requested")

        refusal = self._refuses_to_kill(svc, pid, "kill")
        if refusal is not None:
            return refusal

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

    def _wait_for_status(
        self, svc: ServiceConfig, target: ServiceStatus, deadline: float
    ) -> Optional[bool]:
        """Poll until the SCM reports the service in `target`.

        True if it got there, False if it had not by the deadline, and None if the
        backend started erroring — the same "stop waiting, the status is unreadable"
        handling the graceful wait loop uses, kept distinct from a definite False so
        the caller can tell "wrong state" from "cannot tell"."""
        while True:
            info = self._query_while_waiting(svc)
            if info is None:
                return None
            if info.status == target:
                return True
            if self._time() >= deadline:
                return False
            self._sleep(self._wait_poll_interval)

    def restart_service(self, svc: ServiceConfig, wait: StopWait = _NO_WAIT) -> ActionResult:
        stop_result = self.stop_service(svc, wait)
        if not stop_result.success:
            return ActionResult(svc.name, "restart", False, f"stop failed: {stop_result.message}")
        start_result = self.start_service(svc)
        return ActionResult(svc.name, "restart", start_result.success, start_result.message)

    def start_all(self, services: List[ServiceConfig]) -> List[ActionResult]:
        return [self.start_service(svc) for svc in services]

    def stop_all(self, services: List[ServiceConfig], wait: StopWait = _NO_WAIT) -> List[ActionResult]:
        return [self.stop_service(svc, wait) for svc in services]

    def restart_all(self, services: List[ServiceConfig], wait: StopWait = _NO_WAIT) -> List[ActionResult]:
        return [self.restart_service(svc, wait) for svc in services]
