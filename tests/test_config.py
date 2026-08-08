import json
import pytest

from config import load_config, ConfigError, AppConfig, ServiceConfig


def write_config(tmp_path, data):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(data))
    return str(path)


def test_load_config_valid(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [
            {"name": "Spooler", "display_name": "Print Spooler"},
            {"name": "MyCustomSvc", "display_name": "My Custom Service", "kill_timeout_seconds": 10},
        ],
    })

    result = load_config(path)

    assert result == AppConfig(
        kill_timeout_seconds=30,
        poll_interval_seconds=2,
        log_file="service_control.log",
        services=[
            ServiceConfig(name="Spooler", display_name="Print Spooler", kill_timeout_seconds=None),
            ServiceConfig(name="MyCustomSvc", display_name="My Custom Service", kill_timeout_seconds=10),
        ],
    )


def test_load_config_display_name_defaults_to_name(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
    })

    result = load_config(path)

    assert result.services[0].display_name == "Spooler"


def test_load_config_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(str(tmp_path / "does_not_exist.json"))


def test_load_config_invalid_json(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{not valid json")

    with pytest.raises(ConfigError, match="invalid JSON"):
        load_config(str(path))


def test_load_config_missing_required_top_level_field(tmp_path):
    path = write_config(tmp_path, {
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
    })

    with pytest.raises(ConfigError, match="kill_timeout_seconds"):
        load_config(path)


def test_load_config_empty_services_list(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [],
    })

    with pytest.raises(ConfigError, match="services"):
        load_config(path)


def test_load_config_service_missing_name(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [{"display_name": "No Name Here"}],
    })

    with pytest.raises(ConfigError, match="name"):
        load_config(path)
