# Windows Services Control

A desktop app to monitor and control a fixed set of Windows services: view
live status/PID in a table, start/stop/restart individually or all at once,
with automatic force-kill by PID if a service won't stop gracefully.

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

## Development

```
pip install -r requirements-dev.txt
QT_QPA_PLATFORM=offscreen pytest -v
```
