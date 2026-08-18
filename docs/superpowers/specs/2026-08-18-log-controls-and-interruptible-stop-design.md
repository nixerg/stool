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
class StopWait:
    """What stop_service reports, and asks about, while it waits out the
    graceful stop timeout. This default does nothing: only the UI needs it."""

    def started(self, service_name: str, seconds: float) -> None: pass
    def ended(self, service_name: str) -> None: pass
    def cancelled(self) -> bool: return False


_NO_WAIT = StopWait()
```

`stop_service(svc, wait: StopWait = _NO_WAIT)`. A null-object default rather
than `Optional[StopWait]`, so the wait loop carries no `if wait is not None`
branches.

Changes inside `stop_service`:

- `wait.started(svc.name, timeout)` immediately before the graceful loop, in a
  `try` whose `finally` calls `wait.ended(svc.name)`. The `finally` matters: an
  erroring backend breaks out of the loop early, and a countdown left running
  on a row whose action has finished is worse than no countdown.
- `if wait.cancelled(): break` after each `self._sleep(...)`, so a cancel lands
  within one poll interval (~0.5s) and falls through into the kill step that
  was already coming.

`restart_service`, `stop_all`, and `restart_all` thread the parameter through
to `stop_service`.

**Only the graceful wait is interruptible.** The post-kill wait — where the
controller waits for the SCM to notice the process is gone — is left alone.
There is nothing to skip ahead to there; the kill has already happened.

### The bridge — `worker.py`

```python
class StopWaitBridge(QObject):
    wait_started = Signal(str, float)
    wait_ended = Signal(str)
```

Implements the three `StopWait` methods by duck-typing rather than inheriting:
multiply inheriting from `QObject` and a plain class is a known PySide6
footgun, and the protocol is three methods.

The bridge is constructed on the UI thread, so it has UI-thread affinity. The
controller calls `started`/`ended` from the worker thread; Qt's AutoConnection
compares the emitting thread against the receiver's and queues the signal to
the UI thread, so the window's slots may touch widgets safely.

`cancelled()` reads a `threading.Event`; `cancel()` sets it from the UI thread.

**`started()` clears the event.** One bridge is shared across a whole Stop All,
and `stop_all` is sequential. Without the reset, cancelling the wait on the
second service would leave the flag set and silently cancel the graceful wait
of every service after it.

### The UI — `ui/main_window.py`

New state:

- `_stop_deadlines: Dict[str, float]` — service name to monotonic deadline.
- `_stop_waits: Dict[str, StopWaitBridge]` — so ✕ knows what to cancel.
- `_last_status: Dict[str, ServiceStatus]` — see below.
- `_tick_timer` — a 1Hz `QTimer`, shared with the refresh-age readout.

**Rendering.** The 2s poll and the 1s countdown tick both want to write the
status cell, and neither can be allowed to clobber the other. A single
`_render_status(row)` reads `_last_status` plus any live deadline in
`_stop_deadlines` and writes the cell; both callers go through it.
`_on_poll_finished` records the status and calls it; the tick just calls it.
Text during a wait is `f"{status.value}… {remaining}s"`, giving
`Stopping… 12s`.

**The ✕ button.** On `wait_started`, only that row's ✕ is re-enabled (the rest
of the row stays disabled, as it is for any in-flight action) and its tooltip
becomes "Kill now, don't wait for the timeout". On `wait_ended` the row returns
to its normal busy state.

`_on_kill_clicked` gains a branch at the top: if the service has an entry in
`_stop_waits`, call `cancel()` and return. **No confirmation dialog and no
second worker.** Pressing ✕ during a countdown changes *when* the force-kill
happens, not *whether* — the wait was going to force-kill regardless, and the
user is watching a countdown that says so. The existing confirm-then-kill path
is untouched for the normal case, where ✕ does escalate to something that would
not otherwise happen.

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
   sources are 64px and 100px, downscaled to 16).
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

- `started` and `ended` are called, with the service name and the effective
  timeout.
- `ended` is called even when the backend starts erroring mid-wait.
- `cancelled()` returning true breaks the graceful wait and proceeds to the
  kill.
- During a bulk stop, cancelling one service's wait does not cancel the next
  service's.

`tests/test_main_window.py`:

- Clear empties the log view.
- A bulk action logs a header line and a summary line.
- The refresh-age label reads `not refreshed yet` before the first poll, and
  resets when one lands.
- A live deadline renders as `Stopping… Ns` in the status cell, and a poll
  landing mid-countdown does not clobber it.
- ✕ during a countdown calls `cancel()` and starts no new worker; ✕ outside one
  still takes the confirm-then-kill path.

`tests/test_icons.py` is deleted, and no test replaces it.

## Documentation

`README.md` gains short notes on the Clear button, the refresh-age readout, and
the interruptible stop countdown. Nothing is recorded about the icons.
