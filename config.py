import json
import os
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


_REQUIRED_TOP_LEVEL_FIELDS = ("kill_timeout_seconds", "poll_interval_seconds", "log_file", "services")


def _validate_positive_number(value, field_description: str) -> None:
    # bool is a subclass of int, but `true` is not a meaningful duration.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"Config field {field_description} must be a number, got: {value!r}")
    if value <= 0:
        raise ConfigError(f"Config field {field_description} must be greater than 0, got: {value!r}")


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
    )
