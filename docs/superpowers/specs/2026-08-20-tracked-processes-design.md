# Tracked Processes

Adds ordinary processes to the app alongside Windows services: a second table
under the services table, listing processes the user has chosen to watch, with
a live PID, a kill button, and no start/stop/restart.

A service is a single thing the SCM names and the app drives. A process is not:
one executable can be running zero, one, or six times at once, and the app
cannot start it. That difference is why processes get their own table, their own
config array, and their own controller rather than being folded into the service
path.

## Vocabulary

- **Source** — an executable the user has asked the app to watch, identified by
  its full path. One entry in the config's `processes` array.
- **Instance** — one running process spawned from a source. A source has zero or
  more instances at any moment.
- **Group** — the block of adjacent table rows belonging to one source.
- **Placeholder row** — the single row a source shows when it has no instances.

## Scope

In:

- A processes table below the services table, split by a nested splitter.
- An **Add Process** dialog listing running processes, modelled on Add Service.
- Per-instance kill, per-source removal, per-source rename.
- Persistence to and from the config file.

Out:

- Starting or restarting a process. The app has no way to know a process's
  working directory, arguments, or environment, so a start it offered would be
  a guess. `Actions` is not a column in this table.
- Any participation in **Stop All** / **Start All** / **Restart All**. Those
  keep acting on services only.
- The shared-host (`svchost.exe`) kill guard. It exists because stopping a
  service can force-kill a process the user never named; here the user names the
  process. The guard stays on the service path, where the README documents it.

## Data model

```python
@dataclass
class ProcessConfig:
    path: str          # identity, stored as psutil reported it
    display_name: str  # defaults to the basename of path
```

```python
@dataclass
class ProcessInfo:
    pid: int
    name: str           # basename
    path: str           # full executable path
    create_time: float  # orders instances within a group
```

```python
class ProcessStatus(str, Enum):
    RUNNING = "Running"
    NOT_EXIST = "Not exist"
```

`create_time` is not decoration. Instances must render in a stable order, and
PID order is not stable — Windows reuses PIDs, so a new instance can land on a
lower number than an existing one and shuffle rows that did not change. Start
time only ever grows, so ordering by it puts new instances at the end of the
group and leaves every existing row where it was.

### Path identity

Two paths naming the same file are the same source. All identity comparisons —
duplicate detection at load, matching a poll result to a source, finding a
config entry to rewrite — go through:

```python
def normalized_path(p: str) -> str:
    return os.path.normcase(os.path.normpath(p))
```

The config file keeps the original string. Normalising on the way in would write
`c:\sim\bin\worker.exe` into a file a human reads.

## Config

A new optional top-level `processes` array:

```json
"processes": [
  { "path": "C:\\Sim\\bin\\worker.exe", "display_name": "Sim Worker" }
]
```

Optional, unlike `services`, which is required. Every config written before this
feature existed has no `processes` key and must keep loading unchanged; an
absent array means an empty list.

`AppConfig` gains `processes: List[ProcessConfig] = field(default_factory=list)`
and `add_process_window: AddProcessWindowConfig`, both defaulted for the same
reason — a config that predates them still constructs.

Validation, mirroring the `services` loop:

- If present, `processes` must be a list.
- Each entry must be an object with a non-empty string `path`.
- `display_name` is optional and defaults to `os.path.basename(path)`.
- Two entries whose paths normalise equal are a `ConfigError`, naming the path.

A new `add_process_window` section:

```json
"add_process_window": { "refresh_interval_seconds": 10 }
```

Same shape, defaults and non-negative validation as `add_service_window`; `0`
turns auto-refresh off.

A new `main_window.tables_splitter_sizes` key holding the two heights of the
inner splitter. Validated exactly as `splitter_sizes` is — a list of two
positive integers — and absent means "no saved split yet".

`create_default_config` writes `"processes": []` and the `add_process_window`
section, so a generated config still shows every knob.

### Write helpers

`append_services_to_config`, `remove_service_from_config` and
`update_service_display_name` differ only in which array they touch, which key
identifies an entry, and their error wording. Three more near-copies for
processes would be the third and fourth time that shape is written out.

Extract a shared core:

```python
def _append_to_array(path, array_key, items, to_entry, identity_of, noun) -> list
def _remove_from_array(path, array_key, matches, noun) -> bool
def _update_entry_field(path, array_key, matches, field, value, noun) -> bool
```

`matches` is a predicate over a raw entry dict, which is what lets the service
helpers compare `name` exactly while the process helpers compare paths
normalised. The six public functions become thin wrappers:

- `append_services_to_config` / `remove_service_from_config` /
  `update_service_display_name` — signatures and behaviour unchanged, so their
  existing tests are the regression check on the refactor.
- `append_processes_to_config(path, processes) -> List[ProcessConfig]`
- `remove_process_from_config(path, process_path) -> bool`
- `update_process_display_name(path, process_path, display_name) -> bool`

All of them keep editing the raw JSON document rather than re-serialising a
loaded `AppConfig`, so unmodelled keys survive the round trip.

## Backend — `process_manager.py`

```python
class ProcessBackend:
    def find_by_paths(self, paths: Set[str]) -> Dict[str, List[ProcessInfo]]
    def list_running_processes(self) -> List[ProcessInfo]
    def kill_pid(self, pid: int) -> None
```

`PsutilProcessBackend` implements it. As with `WindowsServiceBackend`, `psutil`
is imported inside the methods, so the module imports on a machine without it
and the tests can use a fake.

### `find_by_paths` — the poll path

Called every poll tick, so it must not read the executable path of every process
on the machine. Reading `.exe()` is the expensive call and the one that raises
`AccessDenied` on protected processes.

1. Build the set of tracked basenames from `paths`.
2. `process_iter(['pid', 'name', 'create_time'])` — cheap, no path lookups.
3. Keep only processes whose name matches a tracked basename.
4. Call `.exe()` on those survivors only, and keep the ones whose normalised
   path is in `paths`.

Returns a dict keyed by **normalised** path, values sorted by `create_time`
ascending. Every path in `paths` appears as a key, with an empty list when the
source has no instances — so the caller never has to distinguish "no instances"
from "not asked about".

`NoSuchProcess`, `AccessDenied` and `ZombieProcess` on an individual process are
swallowed and that process skipped: a process dying mid-scan is normal, and one
unreadable process must not sink the whole poll.

### `list_running_processes` — the dialog path

A full scan including `.exe()` for every process, since the dialog has no
tracked set to filter by. A process whose path cannot be read comes back with
`path=""` rather than being dropped; the dialog shows it disabled. Sorted by
name, then PID.

### `kill_pid`

`psutil.Process(pid).kill()`. `NoSuchProcess` propagates so the controller can
report it — a kill of a process that has already exited should be logged, not
silently counted as a success.

## Controller — `process_controller.py`

```python
class ProcessController:
    def poll(self, processes: List[ProcessConfig]) -> Dict[str, List[ProcessInfo]]
    def list_running_processes(self) -> List[ProcessInfo]
    def kill(self, pid: int, label: str) -> ActionResult
```

- `poll` maps the config list to normalised paths, calls `find_by_paths`, and
  returns the grouping. A backend failure is logged and re-raised — see the
  poll-worker section for why the window needs to tell failure from emptiness.
- `list_running_processes` re-raises after logging, matching
  `ServiceController.list_installed_services`: an empty list and a failed
  enumeration look identical to the dialog otherwise.
- `kill` returns the existing `ActionResult` with `action="kill"`, so the panel
  and the log handle process and service kills the same way. `label` is the
  source's display name, for the log line.

Uses the same `service_control` logger, so process lines interleave with service
lines in the one log view.

There is deliberately no `ActionWait` here. The wait machinery exists because
the SCM lags behind reality — it reports a service as running for some seconds
after its process is killed. Killing a process the app is watching directly has
no such lag: the next poll either finds the PID or does not. No phases, no
countdown, no cancellation.

## Polling

Services and processes refresh on the one existing tick, so the
"refreshed *N*s ago" readout stays true for the whole window and one epoch guard
covers both tables.

`PollWorker` takes both controllers and both lists, and its `poll_finished`
signal carries one payload:

```python
@dataclass
class PollResult:
    services: Dict[str, ServiceInfo]
    processes: Optional[Dict[str, List[ProcessInfo]]]
```

`PollWorker.run` calls the two controllers separately and catches around the
process half only: `ProcessController.poll` re-raises so that the worker — not
the controller — decides what a failed scan means to the UI.

`processes` is `None` when the process scan raised. `None` means "leave the
process table as it is"; an empty dict would mean "every source has no
instances", which would flip every row to `Not exist` because psutil hiccuped.
The service half of the same tick still lands.

A dataclass rather than a second signal argument: the payload can gain a field
later without another signature change rippling through the tests.

`MainWindow._action_epoch` is unchanged and now covers both tables. It already
exists to stop a poll that was in flight during an action from overwriting what
that action achieved, and a kill is exactly that case.

## UI

### Layout

The outer vertical splitter keeps its current meaning — table pane above, log
pane below — so `main_window.splitter_sizes` still means what the README says
and old configs restore correctly. The table pane gains an inner vertical
splitter:

```
┌─ services table ───────────────────────────┐
│ Name              PID    Status  Actions  ✕ │
├─────────────────────────────────────────────┤
│ [+ Add Service]              refreshed 1s ago│
│ [Stop All][Start All][Restart All][Refresh]  │
╞═══════════════ inner splitter ══════════════╡
│ Name              PID    Status            ✕ │
│ Sim Worker       4812   Running           🗑 │
│                  5104   Running              │
│ Tracer             —    Not exist         🗑 │
├─────────────────────────────────────────────┤
│ [+ Add Process]                              │
╞═══════════════ outer splitter ══════════════╡
│ log …                                        │
└─────────────────────────────────────────────┘
```

Both splitters set `setChildrenCollapsible(False)`, for the reason the outer one
already does: a collapsed pane reads as a bug and leaves nothing to drag back.

Both splitters' sizes are saved on close, in the same single config write as the
window size, and only when they actually changed.

### `ui/process_panel.py`

`main_window.py` is 941 lines. The process table owns its own table widget,
buttons, dialog, rendering and config writes, so it goes in its own widget and
`MainWindow` gains roughly the wiring below rather than three hundred lines of
row management.

```python
class ProcessPanel(QWidget):
    changed = Signal()   # tracked set or instance set changed; window should re-poll

    def __init__(self, controller, processes, config_path,
                 refresh_interval_seconds, parent=None)
    def tracked(self) -> List[ProcessConfig]
    def apply_poll(self, groups: Dict[str, List[ProcessInfo]]) -> None
```

`MainWindow` calls `tracked()` when building a poll, hands `apply_poll` the
`processes` half of a `PollResult` that is not `None`, and on `changed` bumps
`_action_epoch` and starts a poll.

Columns: `Name | PID (+ ✕) | Status | 🗑`. No Actions column. The PID cell is a
widget holding the number and the kill button, exactly as the services table
builds it, and the same `_ROW_BUTTON_SIZE` / `_ROW_BUTTON_GAP` / `line_icon` /
`ICON_BUTTON_STYLE` vocabulary is reused so the two tables look like one thing.

### The rendering rule

Everything the group lifecycle does follows from one invariant:

> A source renders as one row per instance, ordered by `create_time` — or, when
> it has no instances, exactly one placeholder row.

The four behaviours this feature was asked for are consequences, not cases:

| Asked for | Why it happens |
|---|---|
| An instance exits while others remain → its row disappears | the instance list shrank; survivors keep their `create_time` order, so no other row moves |
| The last instance exits → the row stays, status `Not exist` | zero instances → the one placeholder row |
| A process starts on an idle source → the single row is reused | the placeholder gives way to one instance row, in place |
| A second starts → a new row appears | `create_time` order puts the newcomer at the end of the group |

`apply_poll` therefore computes the desired row list — sources in config order,
each expanded to its instances or its placeholder — and diffs it against the
current one, keyed by `(normalized_path, pid_or_None)`. Rows whose key is
unchanged keep their existing widgets; only added and removed keys touch the
table.

Diffing rather than rebuilding matters for two reasons: rebuilding every row
every two seconds would destroy the cell widgets under the pointer, killing
hover and tooltips, and it would close an in-progress rename editor twice a
second.

### Row contents

- **Name** — the source's `display_name` on the group's **first row only**;
  blank on continuation rows. The blank is what makes the grouping visible
  without a separator, and it makes the first row read as the source's row
  rather than as one instance among equals. Tooltip on the first row is the full
  path.
- **PID** — the number, or `—` on a placeholder.
- **✕ (kill)** — enabled on instance rows, disabled on placeholders.
- **Status** — `Running` in green, `Not exist` in grey, reusing the shade the
  services table gives `NOT_INSTALLED`.
- **🗑 (remove)** — on the **first row only**, removing the whole source.

First row is positional. If the oldest instance exits while others live, the
group's new top row inherits the name, the tooltip and the trash button.

### Rename

Double-clicking the name on a group's first row edits it in place, as service
rows do. The edit sets the source's `display_name` and is written straight back
to the config with `update_process_display_name`. An empty name is rejected and
the old one restored. If the write fails, the rename stands for the session and
a warning dialog says so — the same choice the service add, remove and rename
paths already make.

Continuation rows are not editable: their name cell is empty, and there is
nothing there to edit.

### Kill

Confirmation dialog naming the PID and the source, then an `ActionWorker`
running `ProcessController.kill`. The row's ✕ is disabled while it is in flight.

After the user confirms, re-check that the PID is still among that source's
current instances before killing. The dialog runs a nested event loop, so polls
keep landing while it is on screen; if that process exited and the source
respawned in the meantime, the PID the user agreed to kill may now be a
different process. This mirrors the guard `_on_kill_clicked` already applies to
services, and for the same reason: the kill is immediate and irreversible.
Nothing is killed, and the log says why.

On completion the panel emits `changed`, so the window bumps the epoch and
re-polls rather than letting the row linger until the next tick.

### Remove

Confirmation naming the source, then the row group goes and
`remove_process_from_config` is called. Wording says the processes themselves
are left running — the app is only forgetting about them, exactly as removing a
service leaves the service installed.

Not gated on service bulk runs. `_set_bulk_buttons_enabled` disables Add Service
and the service trash buttons during a bulk action because that action holds a
reference to the service list and a removed row would leave a worker reporting
into a row that no longer exists. No bulk action holds a reference to the
process list, so Add Process, the process trash buttons and the kill buttons all
stay live throughout.

### `ui/add_process_dialog.py`

Modelled on `AddServiceDialog`: same filter box with Qt's clear ✕, same per-row
dismiss ✕ that hides a row for the life of the dialog only, same **Add** /
**Add all** / **Refresh** / **Close**, same auto-refresh timer driven by
`add_process_window.refresh_interval_seconds`, same Esc-clears-the-selection
rather than closing, same `done()` cleanup of timer and worker.

Columns: `Name | PID | Path`. One row per running process, so two instances of
one executable are two rows.

Two behaviours specific to this dialog:

- **Add all deduplicates by source.** The rows are instances but the thing being
  added is a source: fourteen visible `chrome.exe` rows add one entry, not
  fourteen.
- **Unreadable paths are shown disabled**, with the tooltip "Path is not
  readable, so this process cannot be tracked", reusing the greyed-row treatment
  already-added services get. They cannot be tracked, because the path is the
  identity. Listing them disabled answers "where is the process I can see in
  Task Manager?"; hiding them leaves that question unanswered.

Rows whose source is already tracked are greyed out and skipped by both buttons,
as already-added services are.

## Error handling

| Failure | Behaviour |
|---|---|
| Process scan raises during a poll | logged; `PollResult.processes` is `None`; the process table is left as it was; services still update |
| One process unreadable during a scan | skipped silently; a mid-scan exit is normal |
| Enumeration fails in the dialog | status label shows the error, as the Add Service dialog does |
| Kill fails (gone, denied) | logged; `ActionResult.success` false; the row waits for the next poll to tell the truth |
| PID changed during kill confirmation | nothing killed; warning logged naming both PIDs |
| Config write fails on add/remove/rename | change stands for the session; warning dialog says persistence failed |
| Config has a duplicate or malformed process entry | `ConfigError` at startup, naming the entry, as malformed services do |

## Testing

`QT_QPA_PLATFORM=offscreen pytest -v`.

**`tests/test_config.py`** (extended) — `processes` parses; an absent array
loads to an empty list; a missing `path` and a non-list array are `ConfigError`;
paths differing only in case or separator are caught as duplicates;
`display_name` defaults to the basename; the three process write helpers round
trip; `add_process_window` and `tables_splitter_sizes` parse and validate. The
existing service-helper tests are the regression check on the shared-core
refactor and must pass unchanged.

**`tests/test_process_manager.py`** (new) — against a fake psutil-shaped
backend: `find_by_paths` calls `.exe()` only for basename matches (asserted by
counting calls, which is the whole point of the cheap path); `AccessDenied` on
one process does not sink the scan; results are grouped by normalised path and
ordered by `create_time`; a tracked source with no instances still appears as an
empty list.

**`tests/test_process_controller.py`** (new) — grouping over a config list; kill
success; kill of an exited PID reports failure; a scan failure propagates.

**`tests/test_process_panel.py`** (new) — the panel driven by successive
`apply_poll` calls. This is the test that carries the feature:

- one instance → one row, name shown, ✕ enabled
- second instance appears → two rows, name on the first only, one trash button
- one of two exits → that row goes, the other keeps its position and widgets
- the last exits → the row stays as a placeholder, `Not exist`, ✕ disabled
- a process starts on a placeholder → the same row becomes the instance row
- oldest of several exits → the next row inherits name, tooltip and trash
- rename on the first row writes `display_name` and relabels the group
- removing a source drops its whole group

**`tests/test_main_window.py`** (extended) — `tables_splitter_sizes` saves and
restores; an absent key falls back to the default proportions; a `PollResult`
with `processes=None` leaves the process table untouched; a service bulk run
leaves Add Process and the process trash and kill buttons enabled.

## Files

New: `process_manager.py`, `process_controller.py`, `ui/process_panel.py`,
`ui/add_process_dialog.py`, `tests/test_process_manager.py`,
`tests/test_process_controller.py`, `tests/test_process_panel.py`.

Changed: `config.py` (model, validation, shared write core, process helpers),
`worker.py` (`PollResult`, `PollWorker` reads both), `ui/main_window.py` (inner
splitter, hosts `ProcessPanel`, splits poll results), `main.py` (build the
process backend and controller), `README.md`.
