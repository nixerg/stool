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

## Development

```
pip install -r requirements-dev.txt
QT_QPA_PLATFORM=offscreen pytest -v
```
