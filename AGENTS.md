# Project memory

Lessons already paid for on this codebase. Read before touching the areas
named; add new entries when reality contradicts an assumption, not before.

## What this is

PySide6 desktop tool controlling Windows services and watching processes.
Flat modules + `ui/` package. Gates from repo root:

    & .venv\Scripts\python.exe -m ruff check .
    & .venv\Scripts\python.exe -m pytest -q

Run both before every commit; run the suite twice when the change touches
threads or focus.

## Conventions that hold across features

- One feature or fix = one terse lowercase conventional commit. Never bundle
  unrelated churn. README documents user-visible behaviour in the same commit.
- `config.json` is the user's live runtime file: leave its churn out of
  feature commits, always.
- Tests are behaviour specs with why-comments. They import private constants
  from panels/modules (`_PID_COL`, `_last_status`, `_tab_stops`) instead of
  duplicating literals. `QMessageBox.question` is monkeypatched -- it runs a
  nested event loop and real polls land while it is open.
- Panels are built through the test helpers (`make_panel*`,
  `make_window_with_process`); an autouse fixture drains DeferredDelete.

## Qt facts learned here (each one cost a debugging session)

- **Tab cannot be left to Qt inside item views.** A press delivered to the
  focused widget hands traversal to that widget's `focusNextPrevChild`, and
  Qt's search from inside an item view's cell widgets comes back empty. The
  window owns Tab/Backtab/Esc via an application-scoped event filter guarded
  by `obj.window() is self` (dialogs keep native behaviour).
- **Never build order with `setTabOrder` on live tables.** It silently drops
  a pair whose *second* widget is disabled, and row widgets a poll recreates
  land at the end of Qt's internal chain until re-spliced. Keep an ordered
  snapshot list instead (`MainWindow._refresh_tab_stops`) and step it in the
  filter.
- **Hidden is not disabled.** Continuation rows inside an expanded group hide
  their source buttons without disabling them; `setFocus()` on a hidden
  widget does nothing, so an index-stepped walk moves the index, leaves focus
  where it was, and stalls there for good. Filter on both `isEnabled()` and
  `not isHidden()`.
- **`isHidden()`, not `isVisible()`,** for "deliberately off screen": the
  first snapshot is taken before the window is shown, where `isVisible()` is
  False for every widget and would report the whole walk dead.
- **Exceptions escaping a Python event filter are swallowed by Qt.** The keys
  simply vanish. Guard the handler, log via the `service_control` logger, and
  fall back to `super().eventFilter`.
- **Deleted row wrappers are zombies.** Any touch (`isVisible`, `setFocus`)
  raises RuntimeError. Probe-and-prune (`_live_stops`) instead of trusting a
  snapshot; retake it when pruning finds something.
- **Windows hides mouse-initiated focus rectangles**, and frameless widgets
  have nothing to draw anyway. Every control the keyboard walk stops on needs
  its own explicit `:focus` rule, or a working walk looks like no walk.
- **Pure view state gets its own signal.** Folding a process group changes
  rows without changing data: `changed` means "stale, re-poll", so folding
  emits `rows_changed`, and the window relays only what it cares about.
- **Closed editors and pruned widgets die by deleteLater.** In specs, reap
  with `QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)`
  before asserting absence.
- **Offscreen QTest is not the whole truth.** Write the repro with
  `QTest.keyClick(focused_widget, ...)` (not to the window), but re-run input
  bugs under the real `windows` platform plugin before concluding anything;
  activation differs.

## Domain rules worth remembering

- Bulk actions act on the last poll's snapshot (~2 s cadence). Stop All skips
  already-stopped services, Start All skips running ones; unknown or
  in-between states are included. Restart All always takes everything. The
  confirmation dialog and log marker count the filtered set ("2 of 5");
  singular/plural follows the total everywhere, dialog *and* log line.
- Polls are epoch-guarded: a poll started before an action finished discards
  its readings rather than repainting over them.
- Diff-based rendering keeps row widgets when the RowKey is unchanged; that
  identity is why snapshots taken after `apply_poll` stay valid.

## Known sharp edges (open, deliberate)

- The app-scoped key filter is removed only in `closeEvent`. A MainWindow
  that dies without ever being shown leaves its registration behind. Harmless
  today (tests keep references until teardown closes them); if it ever bites,
  install one process-lifetime dispatcher object on the application holding a
  weakref to the active window, instead of per-window registrations.
