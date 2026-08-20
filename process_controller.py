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
