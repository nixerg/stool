# Windows Services Control Application — Design

Date: 2026-08-08

## Purpose

A desktop application to monitor and control a fixed set of Windows services
defined in a configuration file. Shows each service's live status and PID in
a table, allows starting/stopping/restarting services individually or in
bulk, and force-kills a service by PID if it fails to stop gracefully within
a timeout.

## Stack

- **Python 3** + **PySide6** (Qt6) for the GUI
- **pywin32** (`win32serviceutil`, `win32service`) for Windows Service
  Control Manager (SCM) access — querying status/PID and issuing
  start/stop commands
- **psutil** for looking up and force-killing a process by PID when a
  service fails to stop gracefully

This is a Windows-only application (SCM and PID-kill semantics are
Windows-specific). Development may happen cross-platform, but running and
testing against real services requires a Windows machine.

## Configuration (`config.json`)

```json
{
  "kill_timeout_seconds": 30,
  "poll_interval_seconds": 2,
  "log_file": "service_control.log",
  "services": [
    { "name": "Spooler", "display_name": "Print Spooler" },
    { "name": "MyCustomSvc", "display_name": "My Custom Service", "kill_timeout_seconds": 10 }
  ]
}
```

- `name` — actual Windows service name, used for all SCM calls.
- `display_name` — optional friendly label for the table; falls back to
  `name` if omitted.
- `kill_timeout_seconds` (per-service, optional) — overrides the global
  `kill_timeout_seconds` for that service's stop grace period.
- `poll_interval_seconds` — how often the background poller refreshes
  status/PID for all services.
- `log_file` — path (relative to config file, or absolute) that log
  entries are appended to.
- Config file location: `--config <path>` CLI argument, defaulting to
  `config.json` next to the entry point.

## UI Layout

```
┌─────────────────────────────────────────────────────────────┐
│  Service Name       │ PID   │ Status   │ Actions              │
├─────────────────────────────────────────────────────────────┤
│  Print Spooler      │ 4210  │ Running  │ [Stop][Start][Restart]│
│  My Custom Service  │ —     │ Stopped  │ [Stop][Start][Restart]│
│  ...                │       │          │                       │
├─────────────────────────────────────────────────────────────┤
│ [Stop All]   [Start All]   [Restart All]        [Refresh]     │
├─────────────────────────────────────────────────────────────┤
│  Log:                                                          │
│  12:03:41  Print Spooler: stop requested                       │
│  12:03:44  Print Spooler: stopped                              │
│  (scrolling, read-only text area)                               │
└─────────────────────────────────────────────────────────────┘
```

- `QTableWidget` with 4 columns: Service Name, PID, Status, Actions
  (3 buttons per row via `setCellWidget`).
- Status text is color-coded: green = Running, red = Stopped,
  orange = transitional (Starting/Stopping), gray = Unknown/Not Installed.
- Below the table: three bulk-action buttons (Stop All / Start All /
  Restart All) plus a manual Refresh button.
- Bottom: read-only, auto-scrolling log pane (`QPlainTextEdit`) showing
  timestamped event lines.

## Behavior

### Startup

1. Check for administrator privileges. If not elevated, relaunch the
   process elevated via `ShellExecuteW(..., "runas", ...)` and exit the
   current (non-elevated) instance.
2. Load and validate `config.json`.
3. Populate the table with one row per configured service (initial status
   "Unknown" until first poll completes).
4. Start the polling timer and perform an immediate first poll.

### Polling

- Every `poll_interval_seconds`, a background worker queries each
  configured service's status and PID via `pywin32` and emits a Qt signal
  per service to update its table row.
- The manual **Refresh** button triggers the same query immediately,
  independent of the timer cadence (and does not reset the timer).
- A service that is not installed/found on the system is shown as
  "Not Installed" in gray, with its row's action buttons disabled; this
  is logged once (not on every poll) to avoid log spam.

### Individual actions (Stop / Start / Restart)

- Each action runs on a background worker (`QThread`/`QRunnable`), never
  blocking the UI thread.
- The triggering row's buttons are disabled while the action is in
  flight, then re-enabled once it completes (success or failure).
- Every action logs a "requested" line immediately and a
  "succeeded"/"failed: `<reason>`" line on completion, to both the log
  pane and the log file.
- **Restart** = Stop (including the grace/kill logic below) followed by
  Start.

### Stop-not-stopping → kill by PID

1. Issue the SCM stop command for the service.
2. Poll status until it reports `STOPPED`, or until the applicable
   timeout (`kill_timeout_seconds` — per-service override if present,
   else the global default) elapses.
3. If the timeout elapses and the service is still running with a known
   PID, force-kill via `psutil.Process(pid).kill()` and log
   "`<service>`: did not stop gracefully, killed PID `<pid>`".
4. If the timeout elapses with no known PID (e.g. lookup failed), log an
   error and leave the service in its current state — no kill is
   attempted without a PID.

### Bulk actions (Stop All / Start All / Restart All)

- Clicking a bulk button shows a confirmation dialog ("This will stop N
  services. Continue?") before proceeding. Individual per-row buttons act
  immediately without confirmation.
- On confirmation, services are processed **sequentially**, in the order
  they appear in the config file, on a background worker thread — the UI
  remains responsive throughout, and each service's log lines appear in
  order.
- Each service's success/failure is logged individually; a failure on one
  service does not stop processing of the remaining services.

### Logging

- Every state-changing action, poll-detected error, and "Not Installed"
  detection is logged with a timestamp.
- Log entries go to both the in-app log pane and are appended to
  `log_file` as plain text. No rotation in this version — the file grows
  by simple append.

## Project Structure

```
stool/
  config.json
  main.py              # entry point: elevation check, QApplication launch
  service_manager.py   # pywin32/psutil wrapper: query status, start/stop/kill
  worker.py            # QThread/QRunnable workers for polling + actions
  ui/
    main_window.py     # MainWindow: table, buttons, log pane, wiring
  requirements.txt      # PySide6, pywin32, psutil
```

## Out of scope (YAGNI for this version)

- Log file rotation/size limits.
- Editing the service list from within the UI (config is edit-by-hand).
- Remote host service control (local machine only).
- Historical status charts/metrics.
- Per-service "never force-kill" flag (config schema confirmed as-is
  without this).
