import logging
import pytest

from config import ServiceConfig
from service_manager import InstalledService, ServiceBackend, ServiceInfo, ServiceStatus
from controller import ServiceController, ActionResult


class FakeBackend(ServiceBackend):
    """Test double. `status_sequence[name]` is a list of ServiceInfo popped on
    each query_status call for that service; the last entry repeats once exhausted.
    An Exception placed in the sequence is raised instead of returned, which lets
    tests simulate a backend that starts failing part-way through a wait loop."""

    def __init__(self):
        self.status_sequence = {}
        self.start_calls = []
        self.stop_calls = []
        self.killed_pids = []
        self.raise_on_query = {}
        self.shared_host_pids = set()
        self.raise_on_shared_host_check = {}
        self.installed_services = []
        self.raise_on_list = None

    def list_all_services(self):
        if self.raise_on_list is not None:
            raise self.raise_on_list
        return list(self.installed_services)

    def query_status(self, name):
        if name in self.raise_on_query:
            raise self.raise_on_query[name]
        seq = self.status_sequence[name]
        entry = seq.pop(0) if len(seq) > 1 else seq[0]
        if isinstance(entry, Exception):
            raise entry
        return entry

    def start(self, name):
        self.start_calls.append(name)

    def stop(self, name):
        self.stop_calls.append(name)

    def kill_pid(self, pid):
        self.killed_pids.append(pid)

    def is_shared_host_process(self, pid):
        if pid in self.raise_on_shared_host_check:
            raise self.raise_on_shared_host_check[pid]
        return pid in self.shared_host_pids


class FakeClock:
    """Deterministic clock: each call to now() advances by `step`."""

    def __init__(self, step=1.0):
        self.value = 0.0
        self.step = step

    def now(self):
        self.value += self.step
        return self.value


class RecordingWait:
    """Records the waits stop_service reports, and can cut one short.

    `cancel_after` is how many cancellation checks to answer False before
    answering True; None never cancels."""

    def __init__(self, cancel_after=None):
        # ("started", name, phase, seconds) | ("ended", name) | ("finished", result)
        self.events = []
        self.checked_phases = []  # the phase in progress at each cancelled() call
        self._cancel_after = cancel_after
        self._checks = 0
        self._phase = None

    def started(self, service_name, phase, seconds):
        self._phase = phase
        self.events.append(("started", service_name, phase, seconds))

    def ended(self, service_name):
        self._phase = None
        self.events.append(("ended", service_name))

    def finished(self, result):
        self.events.append(("finished", result))

    def results(self):
        return [event[1] for event in self.events if event[0] == "finished"]

    def cancelled(self):
        self.checked_phases.append(self._phase)
        self._checks += 1
        return self._cancel_after is not None and self._checks > self._cancel_after

    def phases(self):
        return [event[2] for event in self.events if event[0] == "started"]


def make_controller(backend, default_kill_timeout=30, clock=None, start_timeout=30):
    clock = clock or FakeClock()
    logger = logging.getLogger("test_controller")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    return ServiceController(
        backend=backend,
        default_kill_timeout=default_kill_timeout,
        logger=logger,
        sleep_func=lambda seconds: None,
        time_func=clock.now,
        wait_poll_interval=0.1,
        start_timeout=start_timeout,
    )


SVC = ServiceConfig(name="Spooler", display_name="Print Spooler")


def test_poll_all_returns_status_per_service():
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, 100)]
    controller = make_controller(backend)

    result = controller.poll_all([SVC])

    assert result == {"Spooler": ServiceInfo("Spooler", ServiceStatus.RUNNING, 100)}


def test_poll_all_handles_backend_exception():
    backend = FakeBackend()
    backend.raise_on_query["Spooler"] = RuntimeError("boom")
    controller = make_controller(backend)

    result = controller.poll_all([SVC])

    assert result["Spooler"].status == ServiceStatus.UNKNOWN


def test_poll_all_logs_not_installed_once(caplog):
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.NOT_INSTALLED, None)]
    controller = make_controller(backend)

    with caplog.at_level(logging.WARNING, logger="test_controller"):
        controller.poll_all([SVC])
        controller.poll_all([SVC])

    not_installed_logs = [r for r in caplog.records if "not installed" in r.message]
    assert len(not_installed_logs) == 1


def test_start_service_success():
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, 100)]
    controller = make_controller(backend)

    result = controller.start_service(SVC)

    assert result == ActionResult("Spooler", "start", True, "started", 100)
    assert backend.start_calls == ["Spooler"]


def test_start_service_waits_through_start_pending():
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [
        ServiceInfo("Spooler", ServiceStatus.STOPPED, None),
        ServiceInfo("Spooler", ServiceStatus.START_PENDING, 100),
        ServiceInfo("Spooler", ServiceStatus.RUNNING, 100),
    ]
    controller = make_controller(backend)

    result = controller.start_service(SVC)

    assert result.success is True


def test_start_service_reports_the_pid_it_confirmed_running_on():
    """The query that confirms the start already carries the PID. Dropping it
    leaves the row reading Running beside an empty PID column until a poll gets
    round to asking the SCM the very same question again."""
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [
        ServiceInfo("Spooler", ServiceStatus.START_PENDING, None),
        ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210),
    ]
    controller = make_controller(backend)

    result = controller.start_service(SVC)

    assert result.success is True
    assert result.pid == 4210


def test_restart_service_carries_the_new_pid_through():
    """The restart's own result is all the caller gets; the start's is folded
    into it."""
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [
        ServiceInfo("Spooler", ServiceStatus.STOPPED, None),
        ServiceInfo("Spooler", ServiceStatus.RUNNING, 4300),
    ]
    controller = make_controller(backend)

    result = controller.restart_service(SVC)

    assert result.pid == 4300


def test_a_start_that_never_confirmed_reports_no_pid():
    """Nothing was confirmed, so there is no PID to claim — and one put on the
    row anyway would arm the kill button against a process that may not exist."""
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.START_PENDING, 99)]
    clock = FakeClock(step=5.0)
    controller = make_controller(backend, clock=clock, start_timeout=10)

    result = controller.start_service(SVC)

    assert result.success is False
    assert result.pid is None


def test_a_stop_reports_no_pid():
    """A stopped service has no process, and the row's kill button reads the PID
    to decide whether there is anything to kill."""
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.STOPPED, None)]
    controller = make_controller(backend)

    assert controller.stop_service(SVC).pid is None


def test_start_service_fails_when_service_never_reaches_running(caplog):
    """The start call only queues the start, and a start against a service the SCM
    still has registered as running is swallowed as already-running. Logging
    "started" off the call returning reports a service that is down as up."""
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.STOPPED, None)]
    clock = FakeClock(step=5.0)
    controller = make_controller(backend, clock=clock, start_timeout=10)

    with caplog.at_level(logging.INFO, logger="test_controller"):
        result = controller.start_service(SVC)

    assert result.success is False
    assert not [r for r in caplog.records if r.message.endswith(": started")]


def test_a_service_can_override_the_start_timeout():
    """Some services are simply slow to come up. Calling those a failure turns a
    bulk start's summary into a false report."""
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.STOPPED, None)]
    clock = FakeClock(step=5.0)
    controller = make_controller(backend, clock=clock, start_timeout=10)
    slow = ServiceConfig(name="Spooler", display_name="Print Spooler", start_timeout_seconds=60)

    result = controller.start_service(slow)

    # The controller was built with a 10s default, so naming 60 proves the
    # per-service override is what the wait actually ran on.
    assert result.success is False
    assert "60s" in result.message


@pytest.mark.parametrize("action", ["stop", "kill"])
def test_an_unreadable_process_is_refused_rather_than_killed(action, caplog):
    """The guard gates an irreversible kill. A process we cannot inspect -- a
    protected one raising AccessDenied, say -- is the last one to guess about."""
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210)]
    backend.raise_on_shared_host_check[4210] = PermissionError("access is denied")
    controller = make_controller(backend)

    with caplog.at_level(logging.INFO, logger="test_controller"):
        if action == "stop":
            result = controller.stop_service(SVC)
        else:
            result = controller.kill_service_process(SVC, 4210)

    assert result.success is False
    assert backend.killed_pids == []
    assert any("could not check" in r.message for r in caplog.records)


def test_start_service_reports_success_when_status_is_unreadable():
    """Killed-but-unverifiable is reported as success elsewhere for the same reason:
    an unreadable status is not evidence that the start failed."""
    backend = FakeBackend()
    backend.raise_on_query["Spooler"] = RuntimeError("rpc server unavailable")
    controller = make_controller(backend)

    result = controller.start_service(SVC)

    assert result.success is True


def test_start_service_failure():
    backend = FakeBackend()
    backend.start = lambda name: (_ for _ in ()).throw(RuntimeError("access denied"))
    controller = make_controller(backend)

    result = controller.start_service(SVC)

    assert result.success is False
    assert "access denied" in result.message


def test_stop_service_success_immediate():
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.STOPPED, None)]
    controller = make_controller(backend)

    result = controller.stop_service(SVC)

    assert result == ActionResult("Spooler", "stop", True, "stopped")
    assert backend.killed_pids == []


def test_stop_service_timeout_kills_pid():
    backend = FakeBackend()
    # Always reports running with a pid, never transitions to stopped -> timeout path.
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210)]
    clock = FakeClock(step=5.0)  # advances fast so the loop hits the deadline quickly
    controller = make_controller(backend, default_kill_timeout=10, clock=clock)
    _stop_reporting_running_when_killed(backend)

    result = controller.stop_service(SVC)

    assert backend.killed_pids == [4210]
    assert result.success is True
    assert "killed PID 4210" in result.message


def _stop_reporting_running_when_killed(backend, lag_queries=1):
    """Make the fake SCM catch up `lag_queries` polls after the process is killed.

    Kills are asynchronous: TerminateProcess returns long before the SCM notices
    the process is gone and moves the service to STOPPED."""
    original_kill = backend.kill_pid

    def kill_pid(pid):
        original_kill(pid)
        seq = backend.status_sequence["Spooler"]
        del seq[:]
        seq.extend([ServiceInfo("Spooler", ServiceStatus.RUNNING, pid)] * lag_queries)
        seq.append(ServiceInfo("Spooler", ServiceStatus.STOPPED, None))

    backend.kill_pid = kill_pid


def test_stop_service_waits_for_scm_to_report_stopped_after_kill():
    """The kill is asynchronous. Reporting the stop done before the SCM catches up
    lets restart_service issue a start that the SCM rejects as "already running",
    which the backend treats as success -- the service silently stays down."""
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210)]
    clock = FakeClock(step=5.0)
    controller = make_controller(backend, default_kill_timeout=10, clock=clock)
    _stop_reporting_running_when_killed(backend)

    result = controller.stop_service(SVC)

    assert result.success is True
    # The last thing it saw must be STOPPED, not the stale RUNNING it killed on.
    assert backend.status_sequence["Spooler"][0].status == ServiceStatus.STOPPED


def test_stop_service_fails_if_service_still_running_after_kill():
    """Process killed but the SCM still reports it running: the service is in no
    state to be started, so the stop must not be reported as successful."""
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210)]
    clock = FakeClock(step=5.0)
    controller = make_controller(backend, default_kill_timeout=10, clock=clock)

    result = controller.stop_service(SVC)

    assert backend.killed_pids == [4210]
    assert result.success is False
    assert "4210" in result.message


def test_restart_service_does_not_start_when_kill_leaves_service_running():
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210)]
    clock = FakeClock(step=5.0)
    controller = make_controller(backend, default_kill_timeout=10, clock=clock)

    result = controller.restart_service(SVC)

    assert backend.start_calls == []
    assert result.success is False


def test_stop_service_timeout_no_pid_no_kill():
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, None)]
    clock = FakeClock(step=5.0)
    controller = make_controller(backend, default_kill_timeout=10, clock=clock)

    result = controller.stop_service(SVC)

    assert backend.killed_pids == []
    assert result.success is False
    assert "no PID known" in result.message


def test_stop_service_uses_per_service_timeout_override():
    svc = ServiceConfig(name="Spooler", display_name="Print Spooler", kill_timeout_seconds=1)
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210)]
    clock = FakeClock(step=5.0)
    controller = make_controller(backend, default_kill_timeout=999, clock=clock)

    controller.stop_service(svc)

    # With a 999s default the loop would spin many iterations; with the 1s override
    # and a 5s clock step it kills almost immediately.
    assert backend.killed_pids == [4210]


def test_stop_service_query_failure_during_wait_falls_back_to_kill():
    """If the backend starts erroring mid-wait, stop_service must not propagate the
    exception; it stops waiting and falls through to the kill path using the last
    known info."""
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [
        ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210),
        RuntimeError("rpc server unavailable"),
    ]
    clock = FakeClock(step=1.0)
    controller = make_controller(backend, default_kill_timeout=60, clock=clock)

    result = controller.stop_service(SVC)

    assert backend.killed_pids == [4210]
    assert result.success is True


def test_stop_service_query_failure_on_first_query_reports_failure():
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [RuntimeError("access denied")]
    controller = make_controller(backend)

    result = controller.stop_service(SVC)

    assert backend.killed_pids == []
    assert result.success is False
    assert "no PID known" in result.message


def test_stop_service_refuses_to_kill_shared_host_process():
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210)]
    backend.shared_host_pids.add(4210)
    clock = FakeClock(step=5.0)
    controller = make_controller(backend, default_kill_timeout=10, clock=clock)

    result = controller.stop_service(SVC)

    assert backend.killed_pids == []
    assert result.success is False
    assert "shared host process" in result.message


def test_stop_service_reports_the_graceful_wait():
    from controller import WaitPhase

    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [
        ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210),
        ServiceInfo("Spooler", ServiceStatus.STOPPED, None),
    ]
    controller = make_controller(backend, default_kill_timeout=30)
    wait = RecordingWait()

    controller.stop_service(SVC, wait)

    assert wait.events[0] == ("started", "Spooler", WaitPhase.GRACEFUL, 30)
    assert wait.events[-1] == ("ended", "Spooler")


def test_stop_service_reports_no_wait_when_the_service_is_already_stopped():
    """A countdown flashed onto a row for a stop that never had to wait is noise."""
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.STOPPED, None)]
    controller = make_controller(backend)
    wait = RecordingWait()

    controller.stop_service(SVC, wait)

    assert wait.events == []


def test_stop_service_ends_the_wait_when_the_backend_starts_erroring():
    """The loop breaks out early here; a countdown left running on a row whose
    action has finished is worse than no countdown.

    No PID is known, so the kill path cannot run and open an AFTER_KILL wait of
    its own — the ended event this asserts on can only be the graceful one's."""
    from controller import WaitPhase

    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [
        ServiceInfo("Spooler", ServiceStatus.RUNNING, None),
        RuntimeError("rpc server unavailable"),
    ]
    controller = make_controller(backend, default_kill_timeout=30)
    wait = RecordingWait()

    controller.stop_service(SVC, wait)

    assert wait.events == [
        ("started", "Spooler", WaitPhase.GRACEFUL, 30),
        ("ended", "Spooler"),
    ]
    assert backend.killed_pids == []


def test_cancelling_the_graceful_wait_kills_without_waiting_out_the_timeout():
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210)]
    clock = FakeClock(step=1.0)
    controller = make_controller(backend, default_kill_timeout=300, clock=clock)
    _stop_reporting_running_when_killed(backend)
    wait = RecordingWait(cancel_after=0)

    result = controller.stop_service(SVC, wait)

    assert backend.killed_pids == [4210]
    assert result.success is True
    # A 300s timeout waited out at one second per query would leave the clock far
    # past this; the cancel short-circuited it after a single poll.
    assert clock.value < 20


def test_the_post_kill_wait_is_reported_as_its_own_phase():
    """The SCM still answers Running here, so the UI needs to know not to show it."""
    from controller import WaitPhase

    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210)]
    clock = FakeClock(step=5.0)
    controller = make_controller(backend, default_kill_timeout=10, clock=clock)
    _stop_reporting_running_when_killed(backend)
    wait = RecordingWait()

    controller.stop_service(SVC, wait)

    assert wait.phases() == [WaitPhase.GRACEFUL, WaitPhase.AFTER_KILL]


def test_the_post_kill_wait_is_not_cancellable():
    """Once the process is killed there is nothing left to skip ahead to, so the
    wait for the SCM to catch up must run regardless of the cancel flag."""
    from controller import WaitPhase

    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210)]
    clock = FakeClock(step=5.0)
    controller = make_controller(backend, default_kill_timeout=10, clock=clock)
    _stop_reporting_running_when_killed(backend)
    wait = RecordingWait(cancel_after=0)

    result = controller.stop_service(SVC, wait)

    assert result.success is True
    assert WaitPhase.AFTER_KILL not in wait.checked_phases


def test_stop_all_reports_a_wait_for_each_service():
    from controller import WaitPhase

    other = ServiceConfig(name="MyCustomSvc", display_name="My Custom Service")
    backend = FakeBackend()
    for name in ("Spooler", "MyCustomSvc"):
        backend.status_sequence[name] = [
            ServiceInfo(name, ServiceStatus.RUNNING, 4210),
            ServiceInfo(name, ServiceStatus.STOPPED, None),
        ]
    controller = make_controller(backend)
    wait = RecordingWait()

    controller.stop_all([SVC, other], wait)

    assert wait.phases() == [WaitPhase.GRACEFUL, WaitPhase.GRACEFUL]
    assert [e[1] for e in wait.events if e[0] == "started"] == ["Spooler", "MyCustomSvc"]


def test_restart_service_stops_then_starts():
    backend = FakeBackend()
    # Stopped for the stop's confirmation query, running once the start has taken.
    backend.status_sequence["Spooler"] = [
        ServiceInfo("Spooler", ServiceStatus.STOPPED, None),
        ServiceInfo("Spooler", ServiceStatus.RUNNING, 100),
    ]
    controller = make_controller(backend)

    result = controller.restart_service(SVC)

    assert backend.stop_calls == ["Spooler"]
    assert backend.start_calls == ["Spooler"]
    assert result == ActionResult("Spooler", "restart", True, "started", 100)


def test_start_service_reports_the_start_as_its_own_phase():
    """Without it the row falls back to the last polled status, which on a restart
    is the Stopped the stop it just ran produced."""
    from controller import WaitPhase

    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, 100)]
    controller = make_controller(backend, start_timeout=30)
    wait = RecordingWait()

    controller.start_service(SVC, wait)

    assert wait.events[0] == ("started", "Spooler", WaitPhase.STARTING, 30)
    assert wait.events[-1] == ("ended", "Spooler")


def test_the_start_wait_opens_before_the_start_is_even_requested():
    """StartService blocks until the SCM has accepted the request. Opening the
    wait after it returns would leave a restart's row showing the Stopped its own
    stop just produced for the whole of that time."""
    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [ServiceInfo("Spooler", ServiceStatus.RUNNING, 100)]
    controller = make_controller(backend)
    wait = RecordingWait()
    backend.start = lambda name: wait.events.append(("backend.start", name))

    controller.start_service(SVC, wait)

    assert [event[0] for event in wait.events] == ["started", "backend.start", "ended"]


def test_start_service_ends_the_wait_when_the_backend_refuses():
    """A countdown left running on a row whose action has already failed would
    pin that row for the rest of the session."""
    backend = FakeBackend()
    backend.start = lambda name: (_ for _ in ()).throw(RuntimeError("access denied"))
    controller = make_controller(backend)
    wait = RecordingWait()

    result = controller.start_service(SVC, wait)

    assert result.success is False
    assert wait.events[-1] == ("ended", "Spooler")


def test_restart_service_reports_the_stop_and_then_the_start():
    from controller import WaitPhase

    backend = FakeBackend()
    backend.status_sequence["Spooler"] = [
        ServiceInfo("Spooler", ServiceStatus.RUNNING, 4210),
        ServiceInfo("Spooler", ServiceStatus.STOPPED, None),
        ServiceInfo("Spooler", ServiceStatus.RUNNING, 4300),
    ]
    controller = make_controller(backend)
    wait = RecordingWait()

    controller.restart_service(SVC, wait)

    assert wait.phases() == [WaitPhase.GRACEFUL, WaitPhase.STARTING]


def test_restart_all_hands_over_each_result_as_it_lands():
    """Held back until the batch ends, a service restarted first sits on its last
    polled status — Stopped — while the rest of the batch works through."""
    other = ServiceConfig(name="MyCustomSvc", display_name="My Custom Service")
    backend = FakeBackend()
    for name in ("Spooler", "MyCustomSvc"):
        backend.status_sequence[name] = [
            ServiceInfo(name, ServiceStatus.STOPPED, None),
            ServiceInfo(name, ServiceStatus.RUNNING, 100),
        ]
    controller = make_controller(backend)
    wait = RecordingWait()

    results = controller.restart_all([SVC, other], wait)

    assert wait.results() == results
    # The first service's result is handed over before the second one is touched.
    first_handover = wait.events.index(("finished", results[0]))
    second_started = next(
        i for i, e in enumerate(wait.events) if e[0] == "started" and e[1] == "MyCustomSvc"
    )
    assert first_handover < second_started


def test_stop_all_and_start_all_hand_over_each_result_too():
    other = ServiceConfig(name="MyCustomSvc", display_name="My Custom Service")
    backend = FakeBackend()
    for name in ("Spooler", "MyCustomSvc"):
        backend.status_sequence[name] = [ServiceInfo(name, ServiceStatus.STOPPED, None)]
    controller = make_controller(backend)

    stop_wait = RecordingWait()
    stop_results = controller.stop_all([SVC, other], stop_wait)
    assert stop_wait.results() == stop_results

    for name in ("Spooler", "MyCustomSvc"):
        backend.status_sequence[name] = [ServiceInfo(name, ServiceStatus.RUNNING, 100)]
    start_wait = RecordingWait()
    start_results = controller.start_all([SVC, other], start_wait)
    assert start_wait.results() == start_results


def test_restart_service_skips_start_if_stop_fails():
    backend = FakeBackend()
    backend.stop = lambda name: (_ for _ in ()).throw(RuntimeError("nope"))
    controller = make_controller(backend)

    result = controller.restart_service(SVC)

    assert backend.start_calls == []
    assert result.success is False
    assert result.action == "restart"


def test_stop_all_processes_sequentially_and_continues_after_failure():
    svc_a = ServiceConfig(name="A", display_name="A")
    svc_b = ServiceConfig(name="B", display_name="B")
    backend = FakeBackend()
    backend.status_sequence["A"] = [ServiceInfo("A", ServiceStatus.RUNNING, None)]  # times out, no pid -> failure
    backend.status_sequence["B"] = [ServiceInfo("B", ServiceStatus.STOPPED, None)]
    clock = FakeClock(step=5.0)
    controller = make_controller(backend, default_kill_timeout=1, clock=clock)

    results = controller.stop_all([svc_a, svc_b])

    assert [r.service_name for r in results] == ["A", "B"]
    assert results[0].success is False
    assert results[1].success is True


def test_list_installed_services_returns_backend_result():
    backend = FakeBackend()
    backend.installed_services = [
        InstalledService(name="Spooler", display_name="Print Spooler"),
        InstalledService(name="W32Time", display_name="Windows Time"),
    ]
    controller = make_controller(backend)

    result = controller.list_installed_services()

    assert result == backend.installed_services


def test_list_installed_services_logs_and_reraises_backend_failure(caplog):
    backend = FakeBackend()
    backend.raise_on_list = RuntimeError("access denied")
    controller = make_controller(backend)

    with caplog.at_level(logging.ERROR, logger="test_controller"):
        with pytest.raises(RuntimeError, match="access denied"):
            controller.list_installed_services()

    assert "access denied" in caplog.text


# --- kill_service_process ---------------------------------------------------


def test_kill_service_process_kills_the_pid():
    backend = FakeBackend()
    controller = make_controller(backend)

    result = controller.kill_service_process(SVC, 4210)

    assert backend.killed_pids == [4210]
    assert result.success is True
    assert result.action == "kill"
    assert "4210" in result.message


def test_kill_service_process_refuses_a_shared_host_process():
    backend = FakeBackend()
    backend.shared_host_pids.add(4210)
    controller = make_controller(backend)

    result = controller.kill_service_process(SVC, 4210)

    assert backend.killed_pids == []
    assert result.success is False
    assert "shared host process" in result.message


def test_kill_service_process_reports_a_failing_kill():
    backend = FakeBackend()

    def boom(pid):
        raise RuntimeError("access denied")

    backend.kill_pid = boom
    controller = make_controller(backend)

    result = controller.kill_service_process(SVC, 4210)

    assert result.success is False
    assert "access denied" in result.message


def test_kill_service_process_logs_what_it_did(caplog):
    backend = FakeBackend()
    controller = make_controller(backend)

    with caplog.at_level(logging.INFO, logger="test_controller"):
        controller.kill_service_process(SVC, 4210)

    assert "Print Spooler" in caplog.text
    assert "4210" in caplog.text
