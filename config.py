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
    kill_timeout_seconds: Optional[int] = None


@dataclass
class AppConfig:
    kill_timeout_seconds: int
    poll_interval_seconds: int
    log_file: str
    services: List[ServiceConfig]


_REQUIRED_TOP_LEVEL_FIELDS = ("kill_timeout_seconds", "poll_interval_seconds", "log_file", "services")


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

    if not raw["services"]:
        raise ConfigError("Config 'services' list must not be empty")

    services = []
    for i, entry in enumerate(raw["services"]):
        if "name" not in entry:
            raise ConfigError(f"Service at index {i} is missing required field: name")
        services.append(ServiceConfig(
            name=entry["name"],
            display_name=entry.get("display_name", entry["name"]),
            kill_timeout_seconds=entry.get("kill_timeout_seconds"),
        ))

    return AppConfig(
        kill_timeout_seconds=raw["kill_timeout_seconds"],
        poll_interval_seconds=raw["poll_interval_seconds"],
        log_file=raw["log_file"],
        services=services,
    )
