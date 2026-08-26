# Windows Services Control

A desktop app to monitor and control a set of Windows services: view live
status/PID/startup type in a table, start/stop/restart individually or all at
once, with automatic force-kill by PID if a service won't stop gracefully.

Each row carries icon buttons — stop, start, restart, a kill button
next to the PID, and a trash button that removes the service from the list. Drag
the divider between the table and the log to resize either one; the window
remembers both its own size and where you left the divider.

Under the table, a readout shows how old the status and PID readings are. A row
updates the moment its action finishes rather than at the next poll, so a stop
shows as stopped straight away; the poll that follows confirms it.

While the app runs it also sits in the system tray: left-click brings the window
back, and the context menu offers Show, Start All and Stop All — the bulk
actions, with their usual confirmation — plus Exit.

Under the services table sits a second one, for ordinary processes — anything
you can point at an `.exe` for, with no Windows service behind it. The two share
the top pane and are separated by their own divider, which the window remembers
alongside the others.

Under the log, **Clear** empties the view — the log file itself is never touched.

## The small window

**Compact**, in the bottom right corner of the full window, folds everything
down into a small fixed-size window: the two lists only. Each service row is
its name, a status lamp and kill/stop/start/restart buttons; each process row
is name, lamp and kill, and groups unfold through the instance count after the
name exactly as they do in the full window. Below the lists sit Stop All /
Start All / Restart All as icons — the same glyphs the service rows carry, with
the same confirmations and greying rules — and **Full view** beside them
switches back.

There is no Add Service, Add Process, Refresh or Clear button here, no refresh
age readout, no log and no captions — the two lists name themselves; the ✕ at
the top right is the way out. Names are read-only here too: renaming is a
full-window job, so a double-click on one does nothing.

The lamp replaces the status word: a round dot drawn in the status colour —
green running, red stopped, grey unknown or not installed — at its own fixed
size, so it reads as a lamp while every row keeps its ordinary height. While a
stop or start is still waiting, the lamp flashes orange instead of counting
down — the exact reading ("Stopping… 12s") is on hover. A process's lamp is
green while any instance runs and grey when there is none.

The small window hugs its lists: it is only as tall as their collapsed rows
need — one row per service, one per watched executable — growing when you
unfold a group and shrinking back when you fold it. Nothing is wasted on empty
space below the lists. Ten rows per list (`main_window.compact_max_services`,
`compact_max_processes`) are where the hugging stops: past them that list
scrolls instead of the window growing into a second full form.

Which form you used last is stored in the config (`main_window.form`) and
reopened at start — switching writes the choice through immediately. Closing
out of a compact session saves none of the usual geometry: the full window's
size, splitter positions and column widths stay as they were for next time.

## Requirements

- Windows (uses the Windows Service Control Manager and process APIs)
- Python 3.11+

## Setup

```
pip install -r requirements.txt
```

`requirements-lock.txt` pins the exact versions — transitive dependencies
included — that the current tree was built and tested against. Prefer it when
reproducibility matters more than freshness, notably for a PyInstaller build:

```
pip install -r requirements-lock.txt
```

## Configure

Edit `config.json` to list the services you want to control. Settings that
belong to a particular window live in that window's own section, so the two
intervals — how often the tables re-read status, and how often each Add dialog
re-scans the machine — cannot be mistaken for each other:

```json
{
  "kill_timeout_seconds": 30,
  "log_file": "service_control.log",
  "main_window": {
    "poll_interval_seconds": 2,
    "form": "full",
    "compact_max_services": 10,
    "compact_max_processes": 10,
    "width": 1108,
    "height": 754,
    "splitter_sizes": [375, 356],
    "tables_splitter_sizes": [220, 155]
  },
  "add_service_window": {
    "refresh_interval_seconds": 10
  },
  "add_process_window": {
    "refresh_interval_seconds": 10
  },
  "services": [
    { "name": "Spooler", "display_name": "Print Spooler" }
  ],
  "processes": [
    { "path": "C:\\Program Files\\Git\\git-bash.exe", "display_name": "Git Bash" }
  ]
}
```

Start the app without a `config.json` and it writes one of these for you, with
an empty `services` array — add services from the app rather than by hand.

### Top level

`services` lists what you control: `name` is the actual Windows service name,
`display_name` is optional. `kill_timeout_seconds` is in seconds and can be
overridden per-service.

`processes` lists the executables you watch: `path` is the full path to the
`.exe` and is required, `display_name` is optional and falls back to the file
name. The whole array is optional — a config written before processes existed
loads unchanged and simply shows an empty process table. Two spellings of the
same file are rejected rather than tracked twice, since both would then fight
over the same rows.

`start_timeout_seconds` is how long a start may take to show as running before
the app calls it failed. Optional, defaults to 30, and overridable per-service —
a service that is simply slow to come up would otherwise be reported as a failed
start, and would count against the summary line a **Start All** writes to the log.

### `main_window`

Optional, as is every key in it.

`poll_interval_seconds` is how often the table re-reads each service's status
and PID. Defaults to 2.

`form` is which of the window's two shapes was last used — `full` (the default)
or `compact` (the small window). The app writes it the moment you switch, so
you normally leave it alone; delete it to go back to opening full. A compact
session writes none of the geometry below when it closes — those keys keep
describing the full window and wait for it to come back.

`compact_max_services` and `compact_max_processes` cap how many rows a list
contributes to the small window's height (positive integers, 10 each by
default). Beyond the cap the list scrolls; every row is still in it.

`width` and `height` set the window size at startup (pixels, integers, minimum
400 each). They default to 1100x750. The app writes them back when you close the
window — along with whether the window was maximized — so it reopens as you left
it; delete them to go back to the default. A maximized window saves the size it
would restore to rather than the size of the screen.

`splitter_sizes` holds the heights of the table pane and the log pane. The app
writes it when you close the window, so you don't normally set it by hand; delete
it to go back to the default proportions. It is saved in the same write as the
window size, and nothing is written at all if you did not resize anything.

`tables_splitter_sizes` does the same for the divider inside the top pane —
the heights of the services table and the processes table. Optional, written
back on close like the others, and deleted to return to the default split.

### `services_table` / `processes_table`

Optional, as is every key in them — one section per table, holding what the
app writes back for that table on close.

`column_widths` remembers how wide you dragged the table's columns, keyed by
column heading (`"Status"`, `"PID"`). Written back when you close the window;
delete it to go back to the default widths. Columns that size themselves — the
stretching name column and the button columns — are not remembered, and an
entry naming a column the table does not have is ignored.

### `add_service_window`

Optional, as is every key in it.

`refresh_interval_seconds` is how often the Add Service dialog re-scans the
machine for installed services. Defaults to 10; set it to 0 to turn auto-refresh
off and refresh only on demand.

### `add_process_window`

Optional, as is every key in it.

`refresh_interval_seconds` is how often the Add Process dialog re-enumerates the
running processes. Defaults to 10; set it to 0 to turn auto-refresh off and
refresh only on demand. It is a separate setting from the Add Service dialog's
because the two scan different things at different costs.

## Adding services from the app

You don't have to edit `config.json` by hand. **+ Add Service** under the table
opens a dialog listing every service installed on the machine:

- Type in the filter box to narrow the list by service name or display name; the
  ✕ inside the box clears the filter.
- The ✕ at the end of a row hides that service from the list. This is only a way
  to clear clutter while you search — hidden rows come back next time you open
  the dialog.
- **Add** adds the selected service; **Add all** adds every service currently
  visible, so filter first and then add the whole result in one go. Services
  already in your control list are shown greyed out and are skipped by both.
- **Refresh** re-scans immediately, keeping your filter and hidden rows.
- Esc clears the selected row. It does not close the dialog — searching and
  dismissing rows is work you can lose, so only **Close** and the window's ✕
  dismiss it.

Added services are appended to the `services` array in the config file the app
was started with, so they're still there next run. If that file can't be written
the app says so and keeps the services for the current session only.

## Stopping a service

**Stop** asks the service to stop and then waits up to `kill_timeout_seconds`
for it to do so, force-killing the process if it does not. The row counts the
wait down in its Status column, and the ✕ next to the PID is live while it does:
press it to stop waiting and kill the process now. That only brings the
force-kill forward — the wait was going to end in one anyway — so it asks for no
confirmation.

Once the process has been killed, the row shows `Killed, waiting…` while the
Service Control Manager catches up. The SCM still reports the service as running
during that window, which is why the row says otherwise. There is nothing left
to skip at that point, so ✕ is disabled until the stop finishes.

Each of **Stop All**, **Start All** and **Restart All** brackets its log lines
with a header and a summary, so you can see which lines belong to the last
command. All three act on services only: tracked processes are left alone, and
the count in the confirmation and the summary line count services, not rows in
the process table.

Start All and Stop All also read the room: while every tracked service is
Running, Start All is disabled — there is nothing left to start — and while
every one is Stopped, Stop All is. Restart All always has work, and until the
first poll reports anything, neither direction assumes a state.

## Starting and restarting a service

**Start** shows `Starting…` with a countdown of `start_timeout_seconds` while it
waits for the service to come up, and reports a failure if it never does. The new
PID appears at the same moment as `Running`: the query that confirms the service
is up is the one that reads it, so the row never shows a running service with an
empty PID column.

**Restart** stops the service and starts it again without pausing in between, so
the row runs `Stopping…` straight into `Starting…` and never rests on `Stopped`.
A row that did rest on `Stopped` would read as a restart that took the service
down and left it there.

During **Restart All** each service's row is updated the moment that service is
done, rather than the whole batch's rows changing together at the end.

## Renaming services in the list

Double-click a name in the table to edit it in place. This changes only the label
the app shows — the Windows service it controls is unchanged, so a rename never
affects which service is started or stopped.

The new name is written straight back to the config file, as `display_name`. An
empty name is not accepted: the row reverts to the name it had.

Renaming belongs to the full window. In the small window neither list accepts
it — a double-click on a name there does nothing, and a rename box left open
when you switch closes without committing what was typed in it. Switch back to
Full view to rename.

## Removing services from the app

The trash button at the end of each row takes that service out of the control
list, after a confirmation. This only stops the app from managing it — the
Windows service itself is left installed and in whatever state it was in.

The removal is written straight back to the config file. It is disabled while
that service has an action in flight or a bulk action is running, since a worker
reporting back into a row that no longer exists would be a bug waiting to happen.
Removing every service is allowed: the list can be empty, and **+ Add Service**
is how you fill it again.

## Getting around with the keyboard

Tab walks every button in the order it sits on screen: down each service row
(kill, stop, start, restart, remove), then Add Service, then Stop All, Start
All, Restart All and Refresh, then down the process rows the same way, Add
Process, Clear, Compact, Close — and back to the first service row. In the
small window the same walk covers only what is on screen there: the rows'
buttons, then Stop All, Start All, Restart All and Full view. Shift+Tab runs
the same ring backwards. The walk follows the screen rather than the order widgets were
built in, and it is retaken as services and processes come and go, so a row
added later takes its natural place in it. Buttons that are disabled — a kill
with no PID, Start All over an all-running list — are stepped over rather than
stopping the walk. The log view is read-only, so it is not a stop of the walk:
a document that shows no clear selection would read as landing on nothing;
clicked into anyway, Tab still moves on instead of being eaten. Esc drops the
selection entirely, and the next Tab starts from the top again — Esc inside an
open rename box still cancels the rename as usual. The groups' instance count in
the process table remains the one pointer-only control.

## Watching processes

The second table watches executables rather than services. What you track is the
`.exe` itself, identified by its full path — not any one process started from it,
because the process you meant is gone the next time it restarts and its PID is
somebody else's by then.

A source therefore shows a single row even while several of its instances run,
collapsed by default, and the row it shows is the oldest instance — instances
are ordered by start time, so it is the one that started first. A source with
nothing running does not disappear: it keeps a single row reading `Not exist`,
so a program you are watching precisely because it should be up is still visible
when it is not.

When more than one instance of a source is running, the count appears after its
name — `Sim Worker (4)`, dimmed against the name itself. A single click on that
count unfolds the group to one row per instance, oldest first; clicking it again
folds the group back to the oldest alone. The count is a readout, not a label:
it follows what the last poll found, so instances coming and going move the
number on the same poll that moves the rows. The unfolding lasts this session
only — it is how you are looking at the list, not a setting — and it folds
itself back up if the instances drop to one, since an expanded view of a single
process would have nothing left to show.

A source running one instance shows no count, and nothing at the end of its name
answers a click: one is not a group, so there is nothing there to fold.

Only the group's first row carries the source-level things — the count after the
name, the trash button, the folder button, and the double-click rename. The rows
below it show a blank name, which is what makes the grouping readable without a
separator, and their PID and kill button are their own: any instance can be
killed individually, folded away or not. The count is the only thing the click
falls on: a double click anywhere else in the name cell still opens the rename
box, exactly as it does on a source with no group at all.

While collapsed, the row follows the group's oldest survivor: if the instance
shown exits, the next-oldest takes its place on the same row, name and buttons
included. An instance exiting never widens the table — removing rows is what
unfolding is for.

The two tables are captioned **Services** and **Processes**, and the divider you
drag between them carries a rule. Both are there for the same reason: the two
tables have column headings of their own, so without a caption and a line the
process rows and the buttons above them read as the bottom of one long list.
Columns resize from their left border only: grab the left edge of a heading —
from either side of the line — and that edge follows the mouse while the
column's far side holds still, so nothing slides. The name column takes what
the others leave. The table holds its vertical scrollbar's width from the
start, so a list growing past the window's height — as a group does when it
unfolds — never shoves the columns sideways the moment the bar appears.

Renaming works as it does for services: double-click the name, and the new label
is written back to the config as `display_name`. It changes nothing about which
executable is watched. The trash button removes the source from the list after a
confirmation, and leaves every running instance of it running.

The folder button in the **Actions** column opens the executable's folder in
Explorer with the file selected — whether or not anything from it is running,
since the folder belongs to the configured path, not to a process. If the file
is no longer on disk, the app says so rather than letting Explorer open
wherever it likes.

## Adding processes from the app

**+ Add Process** under the process table opens a dialog listing every process
running on the machine, one row per process, with its name, PID and path.

What it adds, though, is the *executable*. Pressing **Add all** over fourteen
`chrome.exe` rows adds one entry, not fourteen — the fourteen rows are fourteen
instances of one thing to watch, and once it is added they come back as one
collapsed row that unfolds to fourteen when its count is clicked.
**Add** adds the executable behind the selected row.

Processes whose path Windows will not disclose are listed greyed out and cannot
be added: a process the app cannot identify is one it cannot track, since the
path is the identity. They are shown rather than hidden so that "where is the
process I can see in Task Manager?" has an answer. Executables already in your
list are greyed out for the same reason a service already tracked is.

The exception is a process with no readable name *either* — Windows keeps a few
of those. A row showing a bare PID between two blank cells is not an answer to
anything, so it is left out.

Long paths are cut off at the right-hand edge of the column, with the part that
did not fit available on hover. Every text column in every table can be dragged wider or
narrower, and the widest column in each — Path here, the name column elsewhere —
takes up whatever the others leave, so trading name width for path width does not
need the window resized. The button columns are sized to their buttons and have
no handle: there is no text in them to reveal.

The filter box narrows the list by process name or path; the ✕ at the end of a
row hides it until the dialog is reopened; **Refresh** re-scans immediately; and
Esc clears the selection rather than closing the dialog, exactly as in the Add
Service dialog. Added processes are appended to the `processes` array in the
config file the app was started with, and if that file cannot be written the app
says so and keeps them for the current session only.

## Killing a process

The ✕ beside a PID ends that process immediately, after a confirmation. There is
no graceful request first and no countdown: the app watches the process directly,
so there is nothing to wait for the way there is with a service.

The `svchost.exe` refusal described under [⚠️ Force-kill
safety](#️-force-kill-safety) does **not** apply here. That guard exists because
stopping a service can force-kill a process you never named, taking unrelated
services down with it. Here you named the process, so it is killed. Expect it to
lose whatever it was in the middle of.

If a poll lands while the confirmation is still on screen and shows that the
process has gone, the app refuses the kill and says so in the log: the PID may
belong to something else by then. That check is only as fresh as the last poll,
so it narrows the window rather than closing it.

## Run

```
python main.py
```

The app self-elevates via a UAC prompt on startup if not already running as
administrator, since controlling services requires admin rights.

Use `--config <path>` to point at a config file other than `config.json` in
the current directory. A path you name has to exist — the app reports it as
missing rather than creating it, so a typo does not quietly become a fresh
empty config. Only the default path is created for you when it is not there.

## ⚠️ Force-kill safety

If a service doesn't stop gracefully within `kill_timeout_seconds`, the app
force-kills its process by PID. Many built-in Windows services don't run in
their own process — they share a single `svchost.exe` host process with other,
unrelated services, so killing that process would take those services down too.

To avoid that, the app refuses to force-kill any process it detects as
`svchost.exe`: it reports the stop as failed instead of killing. For such
services the graceful stop is the only thing that will work, so give them a
generous `kill_timeout_seconds` (per-service overrides exist for exactly this)
rather than relying on the force-kill path.

The kill button beside the PID skips the graceful stop entirely and ends the
process at once, after a confirmation. (During a stop's countdown it instead
cuts the wait short, without confirming — see [Stopping a
service](#stopping-a-service).) It is enabled only while a PID is known,
and it honours the same `svchost.exe` refusal — confirming a kill does not
override that guard, since the services that would be taken down are not the one
being killed. Expect the service to lose whatever it was in the middle of.

None of this covers the process table's kill button, which ends the process you
named with no such refusal — see [Killing a process](#killing-a-process).

## Building a standalone exe

```
pip install -r requirements-dev.txt
pyinstaller stool.spec
```

This produces a single `dist/ServiceControl.exe` with Python and Qt bundled in,
so it runs on a machine with no Python installed. The exe carries a
`requireAdministrator` manifest, so Windows shows the UAC prompt before it
starts rather than the app relaunching itself afterwards.

`config.json` is deliberately **not** bundled — the app reads and writes it. Put
it next to the exe: a frozen build looks for `config.json` in the exe's own
directory rather than the current working directory, so it is found no matter
where the shortcut that launched it points. `--config <path>` still overrides.

## Development

```
pip install -r requirements-dev.txt
pytest -v
ruff check .
```

The tests run Qt headless: `conftest.py` selects the offscreen platform before
any test imports Qt, so plain `pytest` opens no windows. Ruff's configuration
lives in `pyproject.toml`.
