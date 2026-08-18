import json
import os
import tempfile
from dataclasses import dataclass
from typing import List, Optional


class ConfigError(Exception):
    pass


@dataclass
class ServiceConfig:
    name: str
    display_name: str
    kill_timeout_seconds: Optional[float] = None
    start_timeout_seconds: Optional[float] = None


@dataclass
class AppConfig:
    kill_timeout_seconds: float
    poll_interval_seconds: float
    log_file: str
    services: List[ServiceConfig]
    # How long a start may take to show as running before it counts as failed.
    # Optional rather than required so configs written before it existed still load.
    start_timeout_seconds: float = 30
    window_width: int = 1100
    window_height: int = 750
    # How often the Add Service dialog re-enumerates installed services. 0 = off.
    service_list_refresh_seconds: float = 10
    # Heights of the table pane and the log pane, written back on close.
    # None means "no saved split yet"; the window picks its own proportions.
    splitter_sizes: Optional[List[int]] = None


_REQUIRED_TOP_LEVEL_FIELDS = ("kill_timeout_seconds", "poll_interval_seconds", "log_file", "services")

# Below this the table columns and the log view stop being readable. Public
# because the window checks it before saving its own size back.
MIN_WINDOW_DIMENSION = 400


def _validate_positive_number(value, field_description: str) -> None:
    # bool is a subclass of int, but `true` is not a meaningful duration.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"Config field {field_description} must be a number, got: {value!r}")
    if value <= 0:
        raise ConfigError(f"Config field {field_description} must be greater than 0, got: {value!r}")


def _validate_non_negative_number(value, field_description: str) -> None:
    # bool is a subclass of int, but `true` is not a meaningful duration.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"Config field {field_description} must be a number, got: {value!r}")
    if value < 0:
        raise ConfigError(f"Config field {field_description} must not be negative, got: {value!r}")


def _window_dimension(raw: dict, field: str, default: int) -> int:
    if field not in raw:
        return default
    value = raw[field]
    # bool is a subclass of int, but `true` is not a meaningful pixel count.
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"Config field {field} must be an integer, got: {value!r}")
    if value < MIN_WINDOW_DIMENSION:
        raise ConfigError(
            f"Config field {field} must be at least {MIN_WINDOW_DIMENSION}, got: {value!r}"
        )
    return value


def _splitter_sizes(raw: dict) -> Optional[List[int]]:
    """Parse the persisted pane heights. This value is written by the app itself,
    but it is still validated: a hand-edited or truncated one would otherwise
    reach QSplitter.setSizes() as garbage."""
    if "splitter_sizes" not in raw:
        return None
    value = raw["splitter_sizes"]
    if not isinstance(value, list) or len(value) != 2:
        raise ConfigError(
            f"Config field splitter_sizes must be a list of two integers, got: {value!r}"
        )
    for size in value:
        # bool is a subclass of int, but `true` is not a meaningful pixel count.
        if isinstance(size, bool) or not isinstance(size, int):
            raise ConfigError(f"Config field splitter_sizes must contain integers, got: {size!r}")
        if size <= 0:
            raise ConfigError(
                f"Config field splitter_sizes must contain positive sizes, got: {size!r}"
            )
    return list(value)


def load_config(path: str) -> AppConfig:
    if not os.path.isfile(path):
        raise ConfigError(f"Config file not found: {path}")

    # Every caller catches ConfigError and nothing else, so an unreadable or
    # wrongly-encoded file has to arrive as one too -- a config saved from Notepad
    # as UTF-16 otherwise takes down the startup dialog that would have named it.
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Config file contains invalid JSON: {exc}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Could not read config file {path}: {exc}") from exc

    for field in _REQUIRED_TOP_LEVEL_FIELDS:
        if field not in raw:
            raise ConfigError(f"Config is missing required field: {field}")

    _validate_positive_number(raw["kill_timeout_seconds"], "kill_timeout_seconds")
    _validate_positive_number(raw["poll_interval_seconds"], "poll_interval_seconds")

    start_timeout = raw.get("start_timeout_seconds", AppConfig.start_timeout_seconds)
    _validate_positive_number(start_timeout, "start_timeout_seconds")

    # 0 disables the dialog's auto-refresh, so this one may be zero.
    refresh_seconds = raw.get("service_list_refresh_seconds", AppConfig.service_list_refresh_seconds)
    _validate_non_negative_number(refresh_seconds, "service_list_refresh_seconds")

    # An empty list is allowed: services can be removed from the app, and the last
    # removal must not leave behind a config the app refuses to start from.
    if not isinstance(raw["services"], list):
        raise ConfigError(f"Config field services must be a list, got: {raw['services']!r}")

    services = []
    seen_names = set()
    for i, entry in enumerate(raw["services"]):
        if not isinstance(entry, dict):
            raise ConfigError(f"Service at index {i} must be an object, got: {entry!r}")
        if "name" not in entry:
            raise ConfigError(f"Service at index {i} is missing required field: name")
        name = entry["name"]
        if name in seen_names:
            raise ConfigError(f"Config lists duplicate service name: {name}")
        seen_names.add(name)

        kill_timeout = entry.get("kill_timeout_seconds")
        if kill_timeout is not None:
            _validate_positive_number(kill_timeout, f"kill_timeout_seconds for service '{name}'")

        service_start_timeout = entry.get("start_timeout_seconds")
        if service_start_timeout is not None:
            _validate_positive_number(
                service_start_timeout, f"start_timeout_seconds for service '{name}'"
            )

        services.append(ServiceConfig(
            name=name,
            display_name=entry.get("display_name", name),
            kill_timeout_seconds=kill_timeout,
            start_timeout_seconds=service_start_timeout,
        ))

    return AppConfig(
        kill_timeout_seconds=raw["kill_timeout_seconds"],
        poll_interval_seconds=raw["poll_interval_seconds"],
        start_timeout_seconds=start_timeout,
        log_file=raw["log_file"],
        services=services,
        window_width=_window_dimension(raw, "window_width", AppConfig.window_width),
        window_height=_window_dimension(raw, "window_height", AppConfig.window_height),
        service_list_refresh_seconds=refresh_seconds,
        splitter_sizes=_splitter_sizes(raw),
    )


def _service_to_entry(svc: ServiceConfig) -> dict:
    entry = {"name": svc.name, "display_name": svc.display_name}
    if svc.kill_timeout_seconds is not None:
        entry["kill_timeout_seconds"] = svc.kill_timeout_seconds
    if svc.start_timeout_seconds is not None:
        entry["start_timeout_seconds"] = svc.start_timeout_seconds
    return entry


def _write_json_atomically(path: str, data: dict) -> None:
    """Write via a temp file in the same directory and rename over the original, so
    an interrupted or failing write leaves the existing config untouched rather
    than truncated."""
    directory = os.path.dirname(os.path.abspath(path))
    try:
        fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".config-", suffix=".tmp")
    except OSError as exc:
        raise ConfigError(f"Could not write config file {path}: {exc}") from exc
    try:
        # newline="\n" keeps the file's line endings stable: the app rewrites the
        # config on every close to save the splitter position, and letting Windows
        # translate to CRLF would show the whole file as changed each time.
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp_path, path)
    except (OSError, TypeError, ValueError) as exc:
        # TypeError/ValueError cover a value json.dump cannot serialise, which
        # would otherwise escape the ConfigError contract the callers rely on.
        raise ConfigError(f"Could not write config file {path}: {exc}") from exc
    finally:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            # Cleanup of a temp file must not mask the real error, or replace a
            # successful write with a failure.
            pass


def _read_raw_config(path: str) -> dict:
    """Load the config file as plain JSON, for the write paths.

    They edit the raw document rather than re-serialising a loaded AppConfig so
    that any key this module does not model survives the round trip."""
    if not os.path.isfile(path):
        raise ConfigError(f"Config file not found: {path}")

    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Config file contains invalid JSON: {exc}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Could not read config file {path}: {exc}") from exc


def append_services_to_config(path: str, services: List[ServiceConfig]) -> List[ServiceConfig]:
    """Append services to the `services` array of an existing config file.

    Returns the services actually written; names already present are skipped."""
    if not services:
        return []

    raw = _read_raw_config(path)
    entries = raw.get("services")
    if not isinstance(entries, list):
        raise ConfigError("Config field services must be a list before services can be added")

    seen_names = {e.get("name") for e in entries if isinstance(e, dict)}
    added = []
    for svc in services:
        if svc.name in seen_names:
            continue
        seen_names.add(svc.name)
        entries.append(_service_to_entry(svc))
        added.append(svc)

    if not added:
        return []

    _write_json_atomically(path, raw)
    return added


def remove_service_from_config(path: str, name: str) -> bool:
    """Drop the entry with this service name from the `services` array.

    Returns True if an entry was removed, False if the name was not there — a
    service the user removed before it was ever persisted is not an error."""
    raw = _read_raw_config(path)

    entries = raw.get("services")
    if not isinstance(entries, list):
        raise ConfigError("Config field services must be a list before a service can be removed")

    remaining = [e for e in entries if not (isinstance(e, dict) and e.get("name") == name)]
    if len(remaining) == len(entries):
        return False

    raw["services"] = remaining
    _write_json_atomically(path, raw)
    return True


def update_service_display_name(path: str, name: str, display_name: str) -> bool:
    """Set the display_name of the entry with this service name.

    Returns True if an entry was rewritten, False if the name was not there — the
    same tolerance remove_service_from_config has, for a service renamed before it
    was ever persisted."""
    raw = _read_raw_config(path)

    entries = raw.get("services")
    if not isinstance(entries, list):
        raise ConfigError("Config field services must be a list before a service can be renamed")

    for entry in entries:
        if isinstance(entry, dict) and entry.get("name") == name:
            entry["display_name"] = display_name
            _write_json_atomically(path, raw)
            return True
    return False


def update_config_fields(path: str, fields: dict) -> None:
    """Set top-level keys in the config file, leaving everything else untouched.

    Used for state the app itself owns and writes back, such as the splitter
    position."""
    if not fields:
        return

    raw = _read_raw_config(path)
    raw.update(fields)
    _write_json_atomically(path, raw)
