import json
import pytest

from config import (
    append_services_to_config,
    load_config,
    ConfigError,
    AppConfig,
    ServiceConfig,
)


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


@pytest.mark.parametrize("bad_value", ["30", None, True, [30]])
def test_load_config_rejects_non_numeric_kill_timeout(tmp_path, bad_value):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": bad_value,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
    })

    with pytest.raises(ConfigError, match="kill_timeout_seconds"):
        load_config(path)


@pytest.mark.parametrize("bad_value", [0, -5])
def test_load_config_rejects_non_positive_kill_timeout(tmp_path, bad_value):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": bad_value,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
    })

    with pytest.raises(ConfigError, match="kill_timeout_seconds"):
        load_config(path)


@pytest.mark.parametrize("bad_value", ["fast", 0, -1])
def test_load_config_rejects_bad_poll_interval(tmp_path, bad_value):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": bad_value,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
    })

    with pytest.raises(ConfigError, match="poll_interval_seconds"):
        load_config(path)


def test_load_config_accepts_float_timeouts(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 2.5,
        "poll_interval_seconds": 0.5,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler", "kill_timeout_seconds": 1.5}],
    })

    result = load_config(path)

    assert result.kill_timeout_seconds == 2.5
    assert result.poll_interval_seconds == 0.5
    assert result.services[0].kill_timeout_seconds == 1.5


@pytest.mark.parametrize("bad_value", ["10", 0, -3])
def test_load_config_rejects_bad_per_service_kill_timeout(tmp_path, bad_value):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler", "kill_timeout_seconds": bad_value}],
    })

    with pytest.raises(ConfigError, match="kill_timeout_seconds"):
        load_config(path)


def test_load_config_rejects_duplicate_service_names(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [
            {"name": "Spooler"},
            {"name": "MyCustomSvc"},
            {"name": "Spooler", "display_name": "Duplicate"},
        ],
    })

    with pytest.raises(ConfigError, match="Spooler"):
        load_config(path)


def test_load_config_window_size(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "window_width": 1400,
        "window_height": 900,
        "services": [{"name": "Spooler"}],
    })

    result = load_config(path)

    assert (result.window_width, result.window_height) == (1400, 900)


def test_load_config_window_size_defaults_when_absent(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
    })

    result = load_config(path)

    assert (result.window_width, result.window_height) == (1100, 750)


@pytest.mark.parametrize("field", ["window_width", "window_height"])
@pytest.mark.parametrize("bad_value", ["800", 800.5, True, None, 0, -1, 399])
def test_load_config_rejects_bad_window_size(tmp_path, field, bad_value):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        field: bad_value,
        "services": [{"name": "Spooler"}],
    })

    with pytest.raises(ConfigError, match=field):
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


def test_load_config_service_list_refresh_seconds(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "service_list_refresh_seconds": 25,
        "services": [{"name": "Spooler"}],
    })

    result = load_config(path)

    assert result.service_list_refresh_seconds == 25


def test_load_config_service_list_refresh_defaults_to_10(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
    })

    result = load_config(path)

    assert result.service_list_refresh_seconds == 10


def test_load_config_service_list_refresh_zero_disables(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "service_list_refresh_seconds": 0,
        "services": [{"name": "Spooler"}],
    })

    result = load_config(path)

    assert result.service_list_refresh_seconds == 0


@pytest.mark.parametrize("bad_value", ["10", None, True, [10], -1])
def test_load_config_rejects_bad_service_list_refresh(tmp_path, bad_value):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "service_list_refresh_seconds": bad_value,
        "services": [{"name": "Spooler"}],
    })

    with pytest.raises(ConfigError, match="service_list_refresh_seconds"):
        load_config(path)


def test_append_services_adds_entries_to_services_array(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler", "display_name": "Print Spooler"}],
    })

    append_services_to_config(path, [ServiceConfig(name="W32Time", display_name="Windows Time")])

    raw = json.loads(open(path, encoding="utf-8").read())
    assert raw["services"] == [
        {"name": "Spooler", "display_name": "Print Spooler"},
        {"name": "W32Time", "display_name": "Windows Time"},
    ]


def test_append_services_preserves_unknown_top_level_keys(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "some_future_key": {"nested": [1, 2]},
        "services": [{"name": "Spooler"}],
    })

    append_services_to_config(path, [ServiceConfig(name="W32Time", display_name="Windows Time")])

    raw = json.loads(open(path, encoding="utf-8").read())
    assert raw["some_future_key"] == {"nested": [1, 2]}
    assert raw["kill_timeout_seconds"] == 30


def test_append_services_skips_names_already_present(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler", "display_name": "Print Spooler"}],
    })

    append_services_to_config(path, [
        ServiceConfig(name="Spooler", display_name="Renamed Spooler"),
        ServiceConfig(name="W32Time", display_name="Windows Time"),
    ])

    raw = json.loads(open(path, encoding="utf-8").read())
    assert [s["name"] for s in raw["services"]] == ["Spooler", "W32Time"]
    assert raw["services"][0]["display_name"] == "Print Spooler"


def test_append_services_writes_a_config_that_loads_back(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
    })

    append_services_to_config(path, [ServiceConfig(name="W32Time", display_name="Windows Time")])

    result = load_config(path)
    assert result.services[1] == ServiceConfig(name="W32Time", display_name="Windows Time")


def test_append_services_includes_per_service_kill_timeout(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
    })

    append_services_to_config(
        path, [ServiceConfig(name="W32Time", display_name="Windows Time", kill_timeout_seconds=5)]
    )

    raw = json.loads(open(path, encoding="utf-8").read())
    assert raw["services"][1]["kill_timeout_seconds"] == 5


def test_append_services_leaves_original_intact_when_write_fails(tmp_path, monkeypatch):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
    })
    before = open(path, encoding="utf-8").read()

    import config as config_module

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(config_module.os, "replace", boom)

    with pytest.raises(ConfigError, match="disk full"):
        append_services_to_config(path, [ServiceConfig(name="W32Time", display_name="Windows Time")])

    assert open(path, encoding="utf-8").read() == before
    assert list(tmp_path.iterdir()) == [tmp_path / "config.json"]


def test_append_services_with_empty_list_is_a_noop(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
    })
    before = open(path, encoding="utf-8").read()

    append_services_to_config(path, [])

    assert open(path, encoding="utf-8").read() == before


def test_append_services_reports_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        append_services_to_config(
            str(tmp_path / "nope.json"), [ServiceConfig(name="W32Time", display_name="Windows Time")]
        )
