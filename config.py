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


@dataclass
class AppConfig:
    kill_timeout_seconds: float
    poll_interval_seconds: float
    log_file: str
    services: List[ServiceConfig]
    window_width: int = 1100
    window_height: int = 750
    # How often the Add Service dialog re-enumerates installed services. 0 = off.
    service_list_refresh_seconds: float = 10


_REQUIRED_TOP_LEVEL_FIELDS = ("kill_timeout_seconds", "poll_interval_seconds", "log_file", "services")

# Below this the table columns and the log view stop being readable.
_MIN_WINDOW_DIMENSION = 400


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
    if value < _MIN_WINDOW_DIMENSION:
        raise ConfigError(
            f"Config field {field} must be at least {_MIN_WINDOW_DIMENSION}, got: {value!r}"
        )
    return value


def load_config(path: str) -> AppConfig:
    if not os.path.isfile(path):
        raise ConfigError(f"Config file not found: {path}")

    with open(path, "r", encoding="utf-8") as f:
        try:
            raw = json.load(f)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"Config file contains invalid JSON: {exc}") from exc

    for field in _REQUIRED_TOP_LEVEL_FIELDS:
        if field not in raw:
            raise ConfigError(f"Config is missing required field: {field}")

    _validate_positive_number(raw["kill_timeout_seconds"], "kill_timeout_seconds")
    _validate_positive_number(raw["poll_interval_seconds"], "poll_interval_seconds")

    # 0 disables the dialog's auto-refresh, so this one may be zero.
    refresh_seconds = raw.get("service_list_refresh_seconds", AppConfig.service_list_refresh_seconds)
    _validate_non_negative_number(refresh_seconds, "service_list_refresh_seconds")

    if not raw["services"]:
        raise ConfigError("Config 'services' list must not be empty")

    services = []
    seen_names = set()
    for i, entry in enumerate(raw["services"]):
        if "name" not in entry:
            raise ConfigError(f"Service at index {i} is missing required field: name")
        name = entry["name"]
        if name in seen_names:
            raise ConfigError(f"Config lists duplicate service name: {name}")
        seen_names.add(name)

        kill_timeout = entry.get("kill_timeout_seconds")
        if kill_timeout is not None:
            _validate_positive_number(kill_timeout, f"kill_timeout_seconds for service '{name}'")

        services.append(ServiceConfig(
            name=name,
            display_name=entry.get("display_name", name),
            kill_timeout_seconds=kill_timeout,
        ))

    return AppConfig(
        kill_timeout_seconds=raw["kill_timeout_seconds"],
        poll_interval_seconds=raw["poll_interval_seconds"],
        log_file=raw["log_file"],
        services=services,
        window_width=_window_dimension(raw, "window_width", AppConfig.window_width),
        window_height=_window_dimension(raw, "window_height", AppConfig.window_height),
        service_list_refresh_seconds=refresh_seconds,
    )


def _service_to_entry(svc: ServiceConfig) -> dict:
    entry = {"name": svc.name, "display_name": svc.display_name}
    if svc.kill_timeout_seconds is not None:
        entry["kill_timeout_seconds"] = svc.kill_timeout_seconds
    return entry


def _write_json_atomically(path: str, data: dict) -> None:
    """Write via a temp file in the same directory and rename over the original, so
    an interrupted or failing write leaves the existing config untouched rather
    than truncated."""
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".config-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp_path, path)
    except OSError as exc:
        raise ConfigError(f"Could not write config file {path}: {exc}") from exc
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def append_services_to_config(path: str, services: List[ServiceConfig]) -> List[ServiceConfig]:
    """Append services to the `services` array of an existing config file.

    Re-reads the raw JSON instead of re-serialising a loaded AppConfig so that any
    key this module does not model survives the round trip. Returns the services
    actually written; names already present are skipped."""
    if not services:
        return []

    if not os.path.isfile(path):
        raise ConfigError(f"Config file not found: {path}")

    with open(path, "r", encoding="utf-8") as f:
        try:
            raw = json.load(f)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"Config file contains invalid JSON: {exc}") from exc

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
