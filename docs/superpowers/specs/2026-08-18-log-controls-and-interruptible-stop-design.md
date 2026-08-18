# Log Controls, Refresh Age, and Interruptible Stop — Design

Date: 2026-08-18

## Purpose

Five changes to the existing application, driven by one architectural change and
four bounded ones:

1. A **Clear** button under the log view.
2. A **log line marking each bulk command**, so the lines belonging to the last
   Stop All / Start All / Restart All are identifiable as a block.
3. A **seconds-since-last-refresh** readout under the table.
4. A **live countdown during a graceful stop wait**, with the row's ✕ button
   live so the user can skip the remaining wait and force-kill immediately.
5. **Replacing the hand-drawn icons** with the PNG assets in `res/`.

Item 4 is the reason this has a design document. It changes the interface
between `ServiceController` — which runs on a `QThread` and currently just
blocks in a poll loop — and the UI, which now has to see into that loop and
reach back into it. `worker.py`, `ui/main_window.py`, and the controller all
sit on that boundary.

## Out of scope

- A distinct "not found" status. The app already maps a service the SCM does
  not know to `ServiceStatus.NOT_INSTALLED`, rendered as "Not Installed" in
  grey with its action buttons disabled and its trash button live. This was
  raised and then withdrawn once confirmed to exist.
- Tests for the icons, and any recorded requirements for them. The PNGs are
  ready-made assets; asserting rib counts and ink density tests the artwork
  rather than our code.
- The uncommitted `controller.py` work in the tree (start confirmation via
  `_wait_for_status`, and the post-kill wait for the SCM to catch up). This
  design builds on top of it as it stands and does not revisit it.

---

## 1. The stop-wait channel (architectural)

### The problem

`ServiceController.stop_service()` runs inside `ActionWorker.run()` on a
`QThread`. After issuing `backend.stop()` it blocks in a loop, polling
`query_status` every `wait_poll_interval` until the service reports STOPPED or
`kill_timeout_seconds` elapses, at which point it force-kills the PID.

The UI needs two things it cannot currently have:

- To know that a graceful wait is in progress, for which service, and how much
  of the timeout is left — so it can render a countdown.
- To tell that loop to stop waiting — so ✕ can skip ahead to the kill.

### Approach

A duck-typed collaborator passed into `stop_service`, with the Qt-aware
implementation living in `worker.py`. `controller.py` stays free of Qt imports:
its tests run with a fake clock and no `QApplication`, and that stays true.

Two approaches were rejected:

- **Making `ServiceController` a `QObject` with signals** — drags Qt into the
  pure-logic layer and breaks the existing test setup.
- **Having the controller record wait state in a shared dict for the UI's 2s
  poll to read** — racy, and cancellation still needs its own channel, so it
  buys nothing.

### The protocol — `controller.py`

```python
class StopPhase(str, Enum):
    # Waiting for the service to stop of its own accord. Can be cut short.
    GRACEFUL = "graceful"
    # Process killed; waiting for the SCM to notice and report STOPPED.
    AFTER_KILL = "after_kill"


class StopWait:
    """What stop_service reports, and asks about, while it waits during a stop.
    This default does nothing: only the UI needs it."""

    def started(self, service_name: str, phase: StopPhase, seconds: float) -> None: pass
    def ended(self, service_name: str) -> None: pass
    def cancelled(self) -> bool: return False


_NO_WAIT = StopWait()
```

`stop_service(svc, wait: StopWait = _NO_WAIT)`. A null-object default rather
than `Optional[StopWait]`, so the wait loop carries no `if wait is not None`
branches.

Changes inside `stop_service`:

- `wait.started(svc.name, StopPhase.GRACEFUL, timeout)` immediately before the
  graceful loop, in a `try` whose `finally` calls `wait.ended(svc.name)`. The
  `finally` matters: an erroring backend breaks out of the loop early, and a
  countdown left running on a row whose action has finished is worse than no
  countdown.
- `if wait.cancelled(): break` after each `self._sleep(...)`, so a cancel lands
  within one poll interval (~0.5s) and falls through into the kill step that
  was already coming.
- The same `started`/`finally: ended` pair around the post-kill wait, with
  `StopPhase.AFTER_KILL`.

`restart_service`, `stop_all`, and `restart_all` thread the parameter through
to `stop_service`.

**Both waits report; only the graceful one is interruptible.** `cancelled()` is
checked in the graceful loop alone — once the process has been killed there is
nothing left to skip ahead to. The post-kill wait still has to report itself,
because the SCM has not caught up yet and is still answering RUNNING: without a
phase to render, the status cell would read "Running" for several seconds
immediately after the user force-killed the process.

The `start_service` wait needs no reporting. The SCM answers START_PENDING
truthfully throughout it, so the background poll already shows "Starting".

### The bridge — `worker.py`

```python
class StopWaitBridge(QObject):
    wait_started = Signal(str, str, float)   # service name, phase value, seconds
    wait_ended = Signal(str)
```

Implements the three `StopWait` methods by duck-typing rather than inheriting:
multiply inheriting from `QObject` and a plain class is a known PySide6
footgun, and the protocol is three methods.

The bridge is constructed on the UI thread, so it has UI-thread affinity. The
controller calls `started`/`ended` from the worker thread; Qt's AutoConnection
compares the emitting thread against the receiver's and queues the signal to
the UI thread, so the window's slots may touch widgets safely.

#### The cancel flag

`cancelled()` reads a `threading.Event`; `cancel()` sets it from the UI thread.

**Why a flag rather than a signal in the other direction.** A signal from the
UI thread into a worker is delivered as a queued connection, dispatched by that
thread's `QThread.exec()` event loop. `ActionWorker.run()` never starts one — it
calls the action directly and is sitting inside a blocking `while` loop in
`stop_service`. A queued slot would not be dispatched until the wait finished on
its own, which is exactly what we are trying to interrupt. Against a thread that
blocks rather than pumps events, a shared flag it polls is the only thing that
works. Hence the asymmetry: worker to UI uses signals, UI to worker uses a flag.

**Why `Event` rather than a bool.** A bool would work under the GIL. `Event` is
internally synchronised, self-documenting as a cross-thread flag, and leaves
room to later swap `self._sleep(interval)` for `event.wait(interval)`, which
would make ✕ instant instead of accurate to within a poll interval. Not done
now: `sleep_func` is a constructor-injected seam the controller tests use, and
the latency is imperceptible against a 30-second wait.

**`started()` clears the event**, on every phase. One bridge is shared across a
whole Stop All, and `stop_all` is sequential. Without the reset,
cancelling the wait on the second service would leave the flag set and every
service after it would skip its graceful wait and go straight to a force-kill:
six force-kills from one ✕ press.

Clearing is unconditional rather than restricted to `GRACEFUL`, because the
phase check would earn nothing: `cancelled()` is never consulted during an
`AFTER_KILL` wait, so clearing there cannot lose a cancellation anyone would
have read, and the following service's graceful wait clears the flag regardless.

The alternative — having `started()` assign a *fresh* `Event`, so a new wait
cannot see the old one's cancellation because it is a different object — was
rejected. Rebinding the attribute from the worker thread while the UI thread
reads it in `cancel()` is a real race (cancel takes the outgoing Event and sets
it just as started rebinds) and needs a lock to close. One long-lived `Event`
that is cleared has no rebinding at all. The cost is that the clear is a line
someone could delete, so it gets a comment and a dedicated test.

### The UI — `ui/main_window.py`

New state:

- `_stop_deadlines: Dict[str, Tuple[str, float]]` — service name to `(phase,
  monotonic deadline)`. The phase has to live here as well: both the ✕ gating
  and the status label are derived from it.
- `_stop_waits: Dict[str, StopWaitBridge]` — so ✕ knows what to cancel.
- `_last_status: Dict[str, ServiceStatus]` — see below.
- `_tick_timer` — a 1Hz `QTimer`, shared with the refresh-age readout.

**Rendering.** The 2s poll and the 1s countdown tick both want to write the
status cell, and neither can be allowed to clobber the other. A single
`_render_status(row)` reads `_last_status` plus any live wait in
`_stop_deadlines` and writes the cell; both callers go through it.
`_on_poll_finished` records the status and calls it; the tick just calls it.

A live wait replaces the polled status rather than decorating it, because in the
`AFTER_KILL` phase the polled status is wrong:

| phase | status cell | ✕ |
|---|---|---|
| `GRACEFUL` | `Stopping… 12s` | live — cuts the wait short |
| `AFTER_KILL` | `Killed, waiting… 12s` | dead — nothing left to skip |

**The ✕ button.** On `wait_started` with `GRACEFUL`, only that row's ✕ is
re-enabled (the rest of the row stays disabled, as it is for any in-flight
action) and its tooltip becomes "Kill now, don't wait for the timeout". On
`AFTER_KILL` or `wait_ended` the row returns to its normal busy state, ✕
included. Interruptibility is derived from the phase on both sides — the
controller checks `cancelled()` only in the graceful loop, the UI enables ✕ only
for `GRACEFUL` — so there is no separate flag that could drift out of step.

`_on_kill_clicked` gains a branch at the top: if the service has a `GRACEFUL`
entry in `_stop_deadlines`, call `cancel()` on its bridge and return. (Keying
this off `_stop_waits` instead would be wrong — a bridge is registered for the
whole action, including one with no wait running, so ✕ would silently do nothing
during a plain start rather than taking the confirm-then-kill path.) **No confirmation dialog and no
second worker.** Pressing ✕ during a countdown changes *when* the force-kill
happens, not *whether* — the wait was going to force-kill regardless, and the
user is watching a countdown that says so. The existing confirm-then-kill path
is untouched for the normal case, where ✕ does escalate to something that would
not otherwise happen.

If ✕ is pressed just as a wait ends naturally, `cancel()` sets a flag nobody
reads again, which is harmless; the `_stop_waits` entry is already gone, so a
click landing microseconds later takes the normal confirm-then-kill path.

**Where the bridge comes from.** `_start_row_action` and `_on_bulk_clicked`
each construct a bridge, connect its two signals, and close over it in the
action lambda. It is dropped when the action finishes.

---

## 2. Clear log button

The log pane in the splitter is currently the bare `QPlainTextEdit`. It becomes
a `QWidget` wrapping the log view and a button row holding **Clear**,
left-aligned to mirror the `+ Add Service` row under the table.

Clear empties the view only. The log file is untouched — it is the record, and
a button that quietly truncated it would be a trap. Nothing is logged about the
clearing either: a "log cleared" line in a box the user just emptied is noise.

The splitter still holds exactly two widgets, so the persisted `splitter_sizes`
and the save-on-close path in `_changed_layout_fields` keep working unchanged.

## 3. Bulk command log lines

`_on_bulk_clicked`, after the confirmation is accepted, logs a header:

```
--- Stop All: 6 services ---
```

`_on_bulk_action_finished` logs a summary from the results list it already
receives:

```
Stop All: 5 succeeded, 1 failed
```

Both ends rather than just the header: a delimited block is what makes "which
lines belong to the last command" answerable by looking, which is the point of
the request.

## 4. Seconds since last refresh

A right-aligned `QLabel` on the existing Add Service row, which already ends in
an `addStretch()` for it to sit after.

- Before the first poll lands: `not refreshed yet`.
- After: `refreshed 3s ago`, updated by the shared 1Hz `_tick_timer`.
- Reset in `_on_poll_finished`, so it measures the age of the data actually on
  screen. The automatic 2s poll resets it too, so it normally hovers near zero
  and climbs only when polling stalls — which is exactly the condition worth
  seeing.

## 5. PNG icons

`ui/icons.py` loses `_draw_stop`, `_draw_start`, `_draw_restart`, `_draw_cross`,
`_draw_trash`, and `_DRAWERS`. `line_icon(name, color, size, ratio)` keeps its
signature — every call site is unchanged — but is reimplemented as:

1. Look the name up in a filename map. An unknown name still raises `KeyError`.
2. Load the PNG, scale to `size * ratio` with `Qt.SmoothTransformation` (the
   sources are 64px and 100px, downscaled to 16), and set the scaled pixmap's
   device pixel ratio to `ratio`. Without that last part the painter reads the
   source's raw pixels as logical units and draws the glyph `ratio` times too
   large, cropped to the target — invisible at ratio 1, so only a scaled display
   shows it.
3. Tint: fill with `color` through `CompositionMode_SourceIn`, so the glyph
   takes the palette's text colour and survives a dark theme. The assets are
   black on transparent and would otherwise vanish.
4. Cache on `(name, color.rgba(), size, ratio)`.

Name to file:

| name | file |
|---|---|
| `stop` | `stop.png` |
| `start` | `start.png` |
| `restart` | `refresh.png` |
| `kill` | `close.png` |
| `dismiss` | `close.png` |
| `remove` | `trash.png` |

The bulk **Refresh** button stays a text button; `refresh.png` is for the row
restart action.

**Packaging.** `res/` must be added to `stool.spec`'s `datas`, and the loader
needs a path helper that prefers `sys._MEIPASS` when frozen. Without both, the
packaged exe ships with blank buttons — and since there are no icon tests,
nothing catches it. This is verified by building the exe once and looking at
it, not by a test.

`tests/test_icons.py` is deleted.

---

## Testing

`tests/test_controller.py`:

- `started` and `ended` are called around the graceful wait, with the service
  name, `GRACEFUL`, and the effective timeout.
- `started` is called with `AFTER_KILL` around the post-kill wait.
- `ended` is called even when the backend starts erroring mid-wait.
- `cancelled()` returning true breaks the graceful wait and proceeds to the
  kill.
- `cancelled()` is not consulted during the post-kill wait.
(The "cancelling one service's wait during a bulk stop does not cancel the
next service's" case belongs to `tests/test_worker.py` instead — it is the
bridge's `_cancel.clear()` that guarantees it, and a controller-level test
double cannot express it.)

`tests/test_main_window.py`:

- Clear empties the log view.
- A bulk action logs a header line and a summary line.
- The refresh-age label reads `not refreshed yet` before the first poll, and
  resets when one lands.
- A live `GRACEFUL` wait renders as `Stopping… Ns` in the status cell, and a
  poll landing mid-countdown does not clobber it.
- An `AFTER_KILL` wait renders as `Killed, waiting… Ns` even though the poll is
  still reporting RUNNING.
- ✕ during a `GRACEFUL` countdown calls `cancel()` and starts no new worker; it
  is disabled during `AFTER_KILL`; outside a wait it still takes the
  confirm-then-kill path.

`tests/test_icons.py` is deleted, and no test replaces it.

## Documentation

`README.md` gains short notes on the Clear button, the refresh-age readout, and
the interruptible stop countdown. Nothing is recorded about the icons.
