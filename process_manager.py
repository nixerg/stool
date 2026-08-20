"""Running processes the app watches, and the psutil backend that finds them.

A service is one thing the SCM names. A process is not: one executable may be
running zero or six times at once. That is why this module maps a *path* to a
*list* of running instances, rather than a name to one status."""

import os
from dataclasses import dataclass
from enum import Enum
from typing import Dict, List, Set


def normalized_path(path: str) -> str:
    """The form every path comparison goes through.

    Two strings naming the same file must be the same source, and on Windows
    they routinely differ in case and separator. Only comparisons use this; the
    config file keeps the original string, because the normalised form is not
    what a human wants to read back."""
    return os.path.normcase(os.path.normpath(path))


class ProcessStatus(str, Enum):
    RUNNING = "Running"
    # A source the user is watching that has nothing running right now. Not the
    # same as a service's "Not Installed": the app has no idea whether the file
    # is there, only that no process is running from it.
    NOT_EXIST = "Not exist"


@dataclass
class ProcessInfo:
    pid: int
    name: str  # basename, e.g. worker.exe
    path: str  # full executable path; "" when it could not be read
    # Orders instances within a group. Windows reuses PIDs, so ordering by PID
    # lets a new instance land on a low number and shuffle rows that did not
    # change. Start time only ever grows.
    create_time: float


class ProcessBackend:
    def find_by_paths(self, paths: Set[str]) -> Dict[str, List[ProcessInfo]]:
        raise NotImplementedError

    def list_running_processes(self) -> List[ProcessInfo]:
        raise NotImplementedError

    def kill_pid(self, pid: int) -> None:
        raise NotImplementedError


class PsutilProcessBackend(ProcessBackend):
    def find_by_paths(self, paths: Set[str]) -> Dict[str, List[ProcessInfo]]:
        """Find the running instances of each tracked path.

        Called on every poll tick, so it must not read the executable path of
        every process on the machine — that is the expensive call, and the one
        that raises on protected processes. Names are cheap, so the tracked
        basenames filter first and only the survivors are asked for their path.

        Every path in `paths` comes back as a key, with an empty list when
        nothing is running, so the caller never has to tell "no instances" from
        "not asked about"."""
        import psutil

        groups: Dict[str, List[ProcessInfo]] = {key: [] for key in paths}
        basenames = {os.path.basename(key) for key in paths}

        for proc in psutil.process_iter(["pid", "name", "create_time"]):
            try:
                info = proc.info
                name = info.get("name") or ""
                if os.path.normcase(name) not in basenames:
                    continue
                exe = proc.exe()
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                # A process exiting mid-scan is ordinary, and one we may not read
                # is not one we could have tracked. Neither may sink the poll.
                continue

            key = normalized_path(exe)
            if key not in groups:
                continue
            groups[key].append(ProcessInfo(
                pid=info["pid"],
                name=name,
                path=exe,
                create_time=info.get("create_time") or 0.0,
            ))

        for instances in groups.values():
            # PID breaks the tie only so the order is total; create_time is the
            # ordering that matters.
            instances.sort(key=lambda p: (p.create_time, p.pid))
        return groups

    def list_running_processes(self) -> List[ProcessInfo]:
        """Every running process, for the Add Process dialog.

        Unlike the poll path this has no tracked set to filter by, so it pays for
        the path lookup on everything. A process whose path cannot be read comes
        back with an empty path rather than being dropped: the dialog lists it
        disabled, which answers "where is the process I can see in Task Manager?"
        instead of leaving the question hanging."""
        import psutil

        results: List[ProcessInfo] = []
        for proc in psutil.process_iter(["pid", "name", "create_time"]):
            try:
                info = proc.info
                try:
                    exe = proc.exe() or ""
                except (psutil.AccessDenied, psutil.ZombieProcess):
                    exe = ""
                results.append(ProcessInfo(
                    pid=info["pid"],
                    name=info.get("name") or "",
                    path=exe,
                    create_time=info.get("create_time") or 0.0,
                ))
            except psutil.NoSuchProcess:
                continue

        results.sort(key=lambda p: (p.name.lower(), p.pid))
        return results

    def kill_pid(self, pid: int) -> None:
        """NoSuchProcess deliberately propagates: killing a process that has
        already exited is not a success, and the controller logs the difference."""
        import psutil

        psutil.Process(pid).kill()
