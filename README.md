# Windows Services Control

A desktop app to monitor and control a set of Windows services: view live
status/PID in a table, start/stop/restart individually or all at once, with
automatic force-kill by PID if a service won't stop gracefully.

Each row carries thin-line icon buttons — stop, start, restart, a kill button
next to the PID, and a trash button that removes the service from the list. Drag
the divider between the table and the log to resize either one; the window
remembers both its own size and where you left the divider.

## Requirements

- Windows (uses the Windows Service Control Manager and process APIs)
- Python 3.11+

## Setup

```
pip install -r requirements.txt
```

## Configure

Edit `config.json` to list the services you want to control. See the
`services` array: `name` is the actual Windows service name, `display_name`
is optional. `kill_timeout_seconds` and `poll_interval_seconds` are in
seconds; `kill_timeout_seconds` can be overridden per-service.

`window_width` and `window_height` set the window size at startup (pixels,
integers, minimum 400 each). Both are optional and default to 1100x750. The app
writes them back when you close the window, so it reopens the size you left it —
delete them to go back to the default. A maximized window saves the size it
would restore to rather than the size of the screen.

`service_list_refresh_seconds` is how often the Add Service dialog re-scans the
machine for installed services. Optional, defaults to 10; set it to 0 to turn
auto-refresh off and refresh only on demand.

`splitter_sizes` holds the heights of the table pane and the log pane. The app
writes it when you close the window, so you don't normally set it by hand; delete
it to go back to the default proportions. It is saved in the same write as the
window size, and nothing is written at all if you did not resize anything.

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

## Renaming services in the list

Double-click a name in the table to edit it in place. This changes only the label
the app shows — the Windows service it controls is unchanged, so a rename never
affects which service is started or stopped.

The new name is written straight back to the config file, as `display_name`. An
empty name is not accepted: the row reverts to the name it had.

## Removing services from the app

The trash button at the end of each row takes that service out of the control
list, after a confirmation. This only stops the app from managing it — the
Windows service itself is left installed and in whatever state it was in.

The removal is written straight back to the config file. It is disabled while
that service has an action in flight or a bulk action is running, since a worker
reporting back into a row that no longer exists would be a bug waiting to happen.
Removing every service is allowed: the list can be empty, and **+ Add Service**
is how you fill it again.

## Run

```
python main.py
```

The app self-elevates via a UAC prompt on startup if not already running as
administrator, since controlling services requires admin rights.

Use `--config <path>` to point at a config file other than `config.json` in
the current directory.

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
process at once, after a confirmation. It is enabled only while a PID is known,
and it honours the same `svchost.exe` refusal — confirming a kill does not
override that guard, since the services that would be taken down are not the one
being killed. Expect the service to lose whatever it was in the middle of.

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
QT_QPA_PLATFORM=offscreen pytest -v
```
