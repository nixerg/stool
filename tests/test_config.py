import json
import pytest

from config import (
    append_services_to_config,
    load_config,
    remove_service_from_config,
    update_config_fields,
    update_service_display_name,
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


def test_load_config_allows_empty_services_list(tmp_path):
    """An empty control list is a legitimate state: the user can remove every
    service and add new ones from the app, so it must survive a round trip."""
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [],
    })

    assert load_config(path).services == []


def test_load_config_rejects_services_that_is_not_a_list(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": {"name": "Spooler"},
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


def test_load_config_defaults_the_start_timeout_when_it_is_absent(tmp_path):
    """The field arrived after configs were already in the wild, so a config
    written without it must still load."""
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
    })

    result = load_config(path)

    assert result.start_timeout_seconds == 30
    assert result.services[0].start_timeout_seconds is None


def test_load_config_reads_the_start_timeout_and_its_per_service_override(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "start_timeout_seconds": 60,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler", "start_timeout_seconds": 120}],
    })

    result = load_config(path)

    assert result.start_timeout_seconds == 60
    assert result.services[0].start_timeout_seconds == 120


@pytest.mark.parametrize("bad_value", ["10", 0, -3])
def test_load_config_rejects_bad_start_timeout(tmp_path, bad_value):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "start_timeout_seconds": bad_value,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
    })

    with pytest.raises(ConfigError, match="start_timeout_seconds"):
        load_config(path)


@pytest.mark.parametrize("bad_value", ["10", 0, -3])
def test_load_config_rejects_bad_per_service_start_timeout(tmp_path, bad_value):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler", "start_timeout_seconds": bad_value}],
    })

    with pytest.raises(ConfigError, match="start_timeout_seconds"):
        load_config(path)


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


@pytest.mark.parametrize("bad_entry", [1, None, ["name"], "Spooler"])
def test_load_config_rejects_a_service_entry_that_is_not_an_object(tmp_path, bad_entry):
    """Without this these die as TypeError, which main.py does not catch -- so a
    typo in the config takes the app down instead of naming the offending entry."""
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [bad_entry],
    })

    with pytest.raises(ConfigError, match="index 0 must be an object"):
        load_config(path)


def test_load_config_reports_an_unreadable_encoding_as_a_config_error(tmp_path):
    """Notepad's "Unicode" is UTF-16. Every caller catches ConfigError and nothing
    else, so a UnicodeDecodeError escapes the dialog meant to explain this."""
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({
            "kill_timeout_seconds": 30,
            "poll_interval_seconds": 2,
            "log_file": "service_control.log",
            "services": [],
        }),
        encoding="utf-16",
    )

    with pytest.raises(ConfigError, match="Could not read config file"):
        load_config(str(path))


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


# --- splitter_sizes ---------------------------------------------------------


def base_config(**overrides):
    data = {
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
    }
    data.update(overrides)
    return data


def test_splitter_sizes_defaults_to_none(tmp_path):
    path = write_config(tmp_path, base_config())

    assert load_config(path).splitter_sizes is None


def test_splitter_sizes_loaded_when_present(tmp_path):
    path = write_config(tmp_path, base_config(splitter_sizes=[520, 180]))

    assert load_config(path).splitter_sizes == [520, 180]


@pytest.mark.parametrize("bad_value", [
    "520,180",          # not a list
    [520],              # too few
    [520, 180, 10],     # too many
    [520, "180"],       # not all integers
    [520, True],        # bool is an int subclass but not a pixel count
    [520, 0],           # a zero-height pane is not a usable split
    [520, -10],
])
def test_splitter_sizes_rejects_malformed_values(tmp_path, bad_value):
    path = write_config(tmp_path, base_config(splitter_sizes=bad_value))

    with pytest.raises(ConfigError, match="splitter_sizes"):
        load_config(path)


# --- remove_service_from_config ---------------------------------------------


def test_remove_service_deletes_the_entry(tmp_path):
    path = write_config(tmp_path, base_config(services=[
        {"name": "Spooler", "display_name": "Print Spooler"},
        {"name": "W32Time", "display_name": "Windows Time"},
    ]))

    assert remove_service_from_config(path, "Spooler") is True

    raw = json.loads(open(path, encoding="utf-8").read())
    assert [e["name"] for e in raw["services"]] == ["W32Time"]


def test_remove_service_can_empty_the_list(tmp_path):
    path = write_config(tmp_path, base_config(services=[{"name": "Spooler"}]))

    remove_service_from_config(path, "Spooler")

    assert json.loads(open(path, encoding="utf-8").read())["services"] == []
    assert load_config(path).services == []


def test_remove_service_preserves_unmodelled_keys(tmp_path):
    path = write_config(tmp_path, base_config(
        services=[{"name": "Spooler"}, {"name": "W32Time"}],
        some_future_key={"nested": [1, 2]},
    ))

    remove_service_from_config(path, "Spooler")

    raw = json.loads(open(path, encoding="utf-8").read())
    assert raw["some_future_key"] == {"nested": [1, 2]}


def test_remove_service_not_present_is_a_noop(tmp_path):
    path = write_config(tmp_path, base_config(services=[{"name": "Spooler"}]))
    before = open(path, encoding="utf-8").read()

    assert remove_service_from_config(path, "NotThere") is False
    assert open(path, encoding="utf-8").read() == before


def test_remove_service_reports_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        remove_service_from_config(str(tmp_path / "nope.json"), "Spooler")


def test_remove_service_reports_invalid_json(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{not valid json")

    with pytest.raises(ConfigError, match="invalid JSON"):
        remove_service_from_config(str(path), "Spooler")


def test_remove_service_reports_services_not_a_list(tmp_path):
    path = write_config(tmp_path, base_config(services={"name": "Spooler"}))

    with pytest.raises(ConfigError, match="services"):
        remove_service_from_config(path, "Spooler")


# --- update_config_fields ---------------------------------------------------


def test_update_config_fields_sets_a_new_key(tmp_path):
    path = write_config(tmp_path, base_config())

    update_config_fields(path, {"splitter_sizes": [400, 200]})

    assert json.loads(open(path, encoding="utf-8").read())["splitter_sizes"] == [400, 200]


def test_update_config_fields_overwrites_an_existing_key(tmp_path):
    path = write_config(tmp_path, base_config(splitter_sizes=[1, 2]))

    update_config_fields(path, {"splitter_sizes": [400, 200]})

    assert load_config(path).splitter_sizes == [400, 200]


def test_update_config_fields_leaves_other_keys_alone(tmp_path):
    path = write_config(tmp_path, base_config(some_future_key="keep me"))

    update_config_fields(path, {"splitter_sizes": [400, 200]})

    raw = json.loads(open(path, encoding="utf-8").read())
    assert raw["some_future_key"] == "keep me"
    assert [e["name"] for e in raw["services"]] == ["Spooler"]


def test_update_config_fields_with_nothing_to_write_is_a_noop(tmp_path):
    path = write_config(tmp_path, base_config())
    before = open(path, encoding="utf-8").read()

    update_config_fields(path, {})

    assert open(path, encoding="utf-8").read() == before


def test_update_config_fields_reports_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        update_config_fields(str(tmp_path / "nope.json"), {"splitter_sizes": [1, 2]})


def test_config_writes_keep_unix_line_endings(tmp_path):
    """The app rewrites the config on every close to save the splitter position.
    Letting the platform translate to CRLF would rewrite every line each time."""
    path = tmp_path / "config.json"
    path.write_text(json.dumps(base_config(), indent=2) + "\n", newline="\n")

    update_config_fields(str(path), {"splitter_sizes": [400, 200]})

    assert b"\r\n" not in path.read_bytes()


# --- update_service_display_name --------------------------------------------


def test_update_display_name_rewrites_the_entry(tmp_path):
    path = write_config(tmp_path, base_config(services=[
        {"name": "Spooler", "display_name": "Print Spooler"},
        {"name": "W32Time", "display_name": "Windows Time"},
    ]))

    assert update_service_display_name(path, "Spooler", "Printing") is True

    raw = json.loads(open(path, encoding="utf-8").read())
    assert raw["services"][0] == {"name": "Spooler", "display_name": "Printing"}
    assert raw["services"][1]["display_name"] == "Windows Time"


def test_update_display_name_adds_the_key_when_the_entry_had_none(tmp_path):
    path = write_config(tmp_path, base_config(services=[{"name": "Spooler"}]))

    update_service_display_name(path, "Spooler", "Printing")

    assert load_config(path).services[0].display_name == "Printing"


def test_update_display_name_keeps_the_entrys_other_fields(tmp_path):
    path = write_config(tmp_path, base_config(services=[
        {"name": "Spooler", "display_name": "Print Spooler", "kill_timeout_seconds": 5},
    ]))

    update_service_display_name(path, "Spooler", "Printing")

    assert json.loads(open(path, encoding="utf-8").read())["services"][0]["kill_timeout_seconds"] == 5


def test_update_display_name_not_present_is_a_noop(tmp_path):
    path = write_config(tmp_path, base_config(services=[{"name": "Spooler"}]))
    before = open(path, encoding="utf-8").read()

    assert update_service_display_name(path, "NotThere", "Whatever") is False
    assert open(path, encoding="utf-8").read() == before


def test_update_display_name_reports_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        update_service_display_name(str(tmp_path / "nope.json"), "Spooler", "Printing")


def test_update_display_name_reports_services_not_a_list(tmp_path):
    path = write_config(tmp_path, base_config(services={"name": "Spooler"}))

    with pytest.raises(ConfigError, match="services"):
        update_service_display_name(path, "Spooler", "Printing")


def test_update_display_name_keeps_unix_line_endings(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(base_config(), indent=2), newline="\n")

    update_service_display_name(str(path), "Spooler", "Printing")

    assert b"\r\n" not in path.read_bytes()


def test_removing_a_service_keeps_unix_line_endings(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(base_config(services=[{"name": "Spooler"}, {"name": "W32Time"}]), indent=2),
        newline="\n",
    )

    remove_service_from_config(str(path), "Spooler")

    assert b"\r\n" not in path.read_bytes()
