import json
import pytest

from config import (
    append_processes_to_config,
    append_services_to_config,
    create_default_config,
    directory_is_writable,
    load_config,
    remove_process_from_config,
    remove_service_from_config,
    update_config_section,
    update_config_sections,
    update_process_display_name,
    update_service_display_name,
    AddServiceWindowConfig,
    AddProcessWindowConfig,
    ConfigError,
    AppConfig,
    MainWindowConfig,
    ServiceConfig,
    ProcessConfig,
    TableConfig,
)


def write_config(tmp_path, data):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(data))
    return str(path)


def test_load_config_valid(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [
            {"name": "Spooler", "display_name": "Print Spooler"},
            {"name": "MyCustomSvc", "display_name": "My Custom Service", "kill_timeout_seconds": 10},
        ],
    })

    result = load_config(path)

    assert result == AppConfig(
        kill_timeout_seconds=30,
        log_file="service_control.log",
        services=[
            ServiceConfig(name="Spooler", display_name="Print Spooler", kill_timeout_seconds=None),
            ServiceConfig(name="MyCustomSvc", display_name="My Custom Service", kill_timeout_seconds=10),
        ],
    )


def test_load_config_display_name_defaults_to_name(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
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
        "log_file": "service_control.log",
        "services": [],
    })

    assert load_config(path).services == []


def test_load_config_rejects_services_that_is_not_a_list(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": {"name": "Spooler"},
    })

    with pytest.raises(ConfigError, match="services"):
        load_config(path)


@pytest.mark.parametrize("bad_value", ["30", None, True, [30]])
def test_load_config_rejects_non_numeric_kill_timeout(tmp_path, bad_value):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": bad_value,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
    })

    with pytest.raises(ConfigError, match="kill_timeout_seconds"):
        load_config(path)


@pytest.mark.parametrize("bad_value", [0, -5])
def test_load_config_rejects_non_positive_kill_timeout(tmp_path, bad_value):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": bad_value,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
    })

    with pytest.raises(ConfigError, match="kill_timeout_seconds"):
        load_config(path)


def test_load_config_accepts_float_timeouts(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 2.5,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler", "kill_timeout_seconds": 1.5}],
    })

    result = load_config(path)

    assert result.kill_timeout_seconds == 2.5
    assert result.services[0].kill_timeout_seconds == 1.5


def test_load_config_defaults_the_start_timeout_when_it_is_absent(tmp_path):
    """The field arrived after configs were already in the wild, so a config
    written without it must still load."""
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
    })

    result = load_config(path)

    assert result.start_timeout_seconds == 30
    assert result.services[0].start_timeout_seconds is None


def test_load_config_reads_the_start_timeout_and_its_per_service_override(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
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
        "log_file": "service_control.log",
        "services": [{"name": "Spooler", "start_timeout_seconds": bad_value}],
    })

    with pytest.raises(ConfigError, match="start_timeout_seconds"):
        load_config(path)


@pytest.mark.parametrize("bad_value", ["10", 0, -3])
def test_load_config_rejects_bad_per_service_kill_timeout(tmp_path, bad_value):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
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
        "log_file": "service_control.log",
        "services": [
            {"name": "Spooler"},
            {"name": "MyCustomSvc"},
            {"name": "Spooler", "display_name": "Duplicate"},
        ],
    })

    with pytest.raises(ConfigError, match="Spooler"):
        load_config(path)


def test_load_config_service_missing_name(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [{"display_name": "No Name Here"}],
    })

    with pytest.raises(ConfigError, match="name"):
        load_config(path)


def test_append_services_adds_entries_to_services_array(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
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
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
    })

    append_services_to_config(path, [ServiceConfig(name="W32Time", display_name="Windows Time")])

    result = load_config(path)
    assert result.services[1] == ServiceConfig(name="W32Time", display_name="Windows Time")


def test_append_services_includes_per_service_kill_timeout(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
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
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
    }
    data.update(overrides)
    return data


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


def test_config_writes_keep_unix_line_endings(tmp_path):
    """The app rewrites the config on every close to save the splitter position.
    Letting the platform translate to CRLF would rewrite every line each time."""
    path = tmp_path / "config.json"
    path.write_text(json.dumps(base_config(), indent=2) + "\n", newline="\n")

    update_config_section(str(path), "main_window", {"splitter_sizes": [400, 200]})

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


# -- nested main_window / add_service_window sections --

def _minimal(**extra):
    """A config with only the required top-level fields, plus whatever the test
    is actually about."""
    return {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [{"name": "Spooler"}],
        **extra,
    }


def test_load_config_reads_the_main_window_section(tmp_path):
    path = write_config(tmp_path, _minimal(main_window={
        "poll_interval_seconds": 5,
        "width": 1400,
        "height": 900,
        "splitter_sizes": [300, 200],
    }))

    result = load_config(path)

    assert result.main_window == MainWindowConfig(
        poll_interval_seconds=5, width=1400, height=900, splitter_sizes=[300, 200]
    )


def test_load_config_defaults_the_main_window_section_when_absent(tmp_path):
    path = write_config(tmp_path, _minimal())

    result = load_config(path)

    assert result.main_window == MainWindowConfig()
    assert (result.main_window.poll_interval_seconds, result.main_window.width) == (2, 1100)
    assert result.main_window.splitter_sizes is None


def test_load_config_defaults_main_window_keys_the_section_omits(tmp_path):
    path = write_config(tmp_path, _minimal(main_window={"width": 1400}))

    result = load_config(path)

    assert result.main_window == MainWindowConfig(width=1400)


def test_load_config_reads_the_add_service_window_section(tmp_path):
    path = write_config(tmp_path, _minimal(add_service_window={"refresh_interval_seconds": 25}))

    result = load_config(path)

    assert result.add_service_window == AddServiceWindowConfig(refresh_interval_seconds=25)


def test_load_config_defaults_the_add_service_window_section_when_absent(tmp_path):
    path = write_config(tmp_path, _minimal())

    result = load_config(path)

    assert result.add_service_window.refresh_interval_seconds == 10


def test_load_config_accepts_a_zero_add_service_refresh_interval(tmp_path):
    """0 is how auto-refresh is switched off, so it is not rejected as non-positive."""
    path = write_config(tmp_path, _minimal(add_service_window={"refresh_interval_seconds": 0}))

    result = load_config(path)

    assert result.add_service_window.refresh_interval_seconds == 0


@pytest.mark.parametrize("section", ["main_window", "add_service_window"])
@pytest.mark.parametrize("bad_value", ["nope", 3, [1, 2], None, True])
def test_load_config_rejects_a_section_that_is_not_an_object(tmp_path, section, bad_value):
    path = write_config(tmp_path, _minimal(**{section: bad_value}))

    with pytest.raises(ConfigError, match=section):
        load_config(path)


@pytest.mark.parametrize("bad_value", ["fast", 0, -1, True, None])
def test_load_config_rejects_a_bad_nested_poll_interval(tmp_path, bad_value):
    path = write_config(tmp_path, _minimal(main_window={"poll_interval_seconds": bad_value}))

    with pytest.raises(ConfigError, match=r"main_window\.poll_interval_seconds"):
        load_config(path)


@pytest.mark.parametrize("field", ["width", "height"])
@pytest.mark.parametrize("bad_value", ["800", 800.5, True, None, 0, -1, 399])
def test_load_config_rejects_a_bad_nested_window_size(tmp_path, field, bad_value):
    path = write_config(tmp_path, _minimal(main_window={field: bad_value}))

    with pytest.raises(ConfigError, match=rf"main_window\.{field}"):
        load_config(path)


@pytest.mark.parametrize("bad_value", ["10", None, True, [10], -1])
def test_load_config_rejects_a_bad_nested_refresh_interval(tmp_path, bad_value):
    path = write_config(
        tmp_path, _minimal(add_service_window={"refresh_interval_seconds": bad_value})
    )

    with pytest.raises(ConfigError, match=r"add_service_window\.refresh_interval_seconds"):
        load_config(path)


@pytest.mark.parametrize("bad_value", [[100], [100, 200, 300], "100,200", [0, 200], [100, -1],
                                       [100.5, 200], [True, 200], {"a": 1}])
def test_load_config_rejects_bad_nested_splitter_sizes(tmp_path, bad_value):
    path = write_config(tmp_path, _minimal(main_window={"splitter_sizes": bad_value}))

    with pytest.raises(ConfigError, match=r"main_window\.splitter_sizes"):
        load_config(path)


def test_load_config_no_longer_requires_a_poll_interval(tmp_path):
    """poll_interval_seconds moved into an optional section, so a config without
    one is valid and takes the default rather than being rejected."""
    path = write_config(tmp_path, _minimal())

    result = load_config(path)

    assert result.main_window.poll_interval_seconds == 2


def test_load_config_ignores_the_old_flat_window_and_poll_keys(tmp_path):
    """The nested format is a hard cut: the pre-nesting keys are not read, and a
    config still carrying them loads with the defaults rather than their values."""
    path = write_config(tmp_path, _minimal(
        poll_interval_seconds=99,
        window_width=1600,
        window_height=1000,
        service_list_refresh_seconds=99,
        splitter_sizes=[111, 222],
    ))

    result = load_config(path)

    assert result.main_window == MainWindowConfig()
    assert result.add_service_window == AddServiceWindowConfig()


# -- update_config_section --

def test_update_config_section_writes_into_an_existing_section(tmp_path):
    path = write_config(tmp_path, _minimal(main_window={"width": 1400, "height": 900}))

    update_config_section(path, "main_window", {"height": 950})

    raw = json.loads(open(path, encoding="utf-8").read())
    assert raw["main_window"] == {"width": 1400, "height": 950}


def test_update_config_section_creates_a_section_that_is_not_there_yet(tmp_path):
    path = write_config(tmp_path, _minimal())

    update_config_section(path, "main_window", {"splitter_sizes": [300, 200]})

    raw = json.loads(open(path, encoding="utf-8").read())
    assert raw["main_window"] == {"splitter_sizes": [300, 200]}


def test_update_config_section_leaves_the_rest_of_the_file_alone(tmp_path):
    path = write_config(tmp_path, _minimal(
        add_service_window={"refresh_interval_seconds": 25}, unknown_key="kept"
    ))

    update_config_section(path, "main_window", {"width": 1400})

    raw = json.loads(open(path, encoding="utf-8").read())
    assert raw["add_service_window"] == {"refresh_interval_seconds": 25}
    assert raw["unknown_key"] == "kept"
    assert raw["services"] == [{"name": "Spooler"}]


def test_update_config_section_with_nothing_to_write_is_a_noop(tmp_path):
    path = write_config(tmp_path, _minimal())
    before = open(path, encoding="utf-8").read()

    update_config_section(path, "main_window", {})

    assert open(path, encoding="utf-8").read() == before


def test_update_config_section_reports_a_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        update_config_section(str(tmp_path / "nope.json"), "main_window", {"width": 1400})


def test_update_config_section_rejects_a_section_that_is_not_an_object(tmp_path):
    path = write_config(tmp_path, _minimal(main_window="nope"))

    with pytest.raises(ConfigError, match="main_window"):
        update_config_section(path, "main_window", {"width": 1400})


# -- update_config_sections --

def test_update_config_sections_writes_several_sections_in_one_go(tmp_path):
    """The close path saves the window geometry and both tables' widths; three
    separate rewrites would reformat the file three times over."""
    path = write_config(tmp_path, _minimal(main_window={"width": 1400, "height": 900}))

    update_config_sections(path, {
        "main_window": {"height": 950},
        "services_table": {"column_widths": {"Status": 130}},
        "processes_table": {"column_widths": {"PID": 85}},
    })

    raw = json.loads(open(path, encoding="utf-8").read())
    assert raw["main_window"] == {"width": 1400, "height": 950}
    assert raw["services_table"] == {"column_widths": {"Status": 130}}
    assert raw["processes_table"] == {"column_widths": {"PID": 85}}


def test_update_config_sections_skips_empty_field_dicts(tmp_path):
    """A section that did not change must not be created out of nothing."""
    path = write_config(tmp_path, _minimal())

    update_config_sections(path, {
        "main_window": {},
        "services_table": {"column_widths": {"Status": 130}},
    })

    raw = json.loads(open(path, encoding="utf-8").read())
    assert "main_window" not in raw
    assert raw["services_table"] == {"column_widths": {"Status": 130}}


def test_update_config_sections_with_nothing_to_write_is_a_noop(tmp_path):
    path = write_config(tmp_path, _minimal())
    before = open(path, encoding="utf-8").read()

    update_config_sections(path, {"main_window": {}, "services_table": {}})

    assert open(path, encoding="utf-8").read() == before


def test_update_config_sections_reports_a_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        update_config_sections(str(tmp_path / "nope.json"), {"main_window": {"width": 1400}})


# -- create_default_config --

def test_create_default_config_writes_a_file_that_loads(tmp_path):
    """The whole point is to get the app started, so whatever it writes has to
    survive the loader it was written for."""
    path = str(tmp_path / "config.json")

    create_default_config(path)

    assert load_config(path) == AppConfig(
        kill_timeout_seconds=30,
        log_file="service_control.log",
        services=[],
        main_window=MainWindowConfig(),
        add_service_window=AddServiceWindowConfig(),
    )


def test_create_default_config_starts_with_no_services(tmp_path):
    path = str(tmp_path / "config.json")

    create_default_config(path)

    assert json.loads(open(path, encoding="utf-8").read())["services"] == []


def test_load_config_defaults_maximized_to_false_when_absent(tmp_path):
    path = write_config(tmp_path, _minimal(main_window={"width": 1400}))

    result = load_config(path)

    assert result.main_window.maximized is False


def test_load_config_reads_whether_the_window_was_maximized(tmp_path):
    path = write_config(tmp_path, _minimal(main_window={"maximized": True}))

    assert load_config(path).main_window.maximized is True


def test_load_config_rejects_a_non_boolean_maximized(tmp_path):
    path = write_config(tmp_path, _minimal(main_window={"maximized": "yes"}))

    with pytest.raises(ConfigError, match="main_window.maximized"):
        load_config(path)


def test_load_config_defaults_the_form_to_full_when_absent(tmp_path):
    """Every config written before the compact window existed must keep loading,
    and it opens the way those configs always opened: full."""
    path = write_config(tmp_path, _minimal())

    assert load_config(path).main_window.form == "full"


def test_load_config_reads_the_form_the_session_last_used(tmp_path):
    path = write_config(tmp_path, _minimal(main_window={"form": "compact"}))

    assert load_config(path).main_window.form == "compact"


def test_load_config_rejects_an_unknown_form(tmp_path):
    path = write_config(tmp_path, _minimal(main_window={"form": "tiny"}))

    with pytest.raises(ConfigError, match="main_window.form"):
        load_config(path)


def test_create_default_config_starts_in_the_full_form(tmp_path):
    path = str(tmp_path / "config.json")

    create_default_config(path)

    raw = json.loads(open(path, encoding="utf-8").read())
    assert raw["main_window"]["form"] == "full"


def test_load_config_defaults_the_compact_row_caps_to_ten(tmp_path):
    """Ten rows a list is where the small window stops being small; configs
    written before the caps existed keep loading with them."""
    path = write_config(tmp_path, _minimal())

    result = load_config(path)

    assert result.main_window.compact_max_services == 10
    assert result.main_window.compact_max_processes == 10


def test_load_config_reads_the_compact_row_caps(tmp_path):
    path = write_config(tmp_path, _minimal(main_window={
        "compact_max_services": 4,
        "compact_max_processes": 2,
    }))

    result = load_config(path)

    assert result.main_window.compact_max_services == 4
    assert result.main_window.compact_max_processes == 2


@pytest.mark.parametrize("bad_value", [0, -3, "ten", 1.5, True, None])
def test_load_config_rejects_a_bad_compact_row_cap(tmp_path, bad_value):
    path = write_config(tmp_path, _minimal(main_window={"compact_max_services": bad_value}))

    with pytest.raises(ConfigError, match="compact_max_services"):
        load_config(path)


def test_load_config_defaults_both_table_sections_when_absent(tmp_path):
    """Configs written before the tables had their own sections must keep
    loading; an absent section is an empty one."""
    path = write_config(tmp_path, _minimal(main_window={"width": 1400}))

    result = load_config(path)

    assert result.services_table == TableConfig()
    assert result.processes_table == TableConfig()
    assert result.services_table.column_widths is None


def test_load_config_reads_each_tables_column_widths(tmp_path):
    """The tables' widths live in sections of their own, keyed by heading, so
    one table's widths can neither collide with nor leak into the other's."""
    path = write_config(tmp_path, _minimal(
        services_table={"column_widths": {"PID": 90, "Status": 140, "Startup": 95}},
        processes_table={"column_widths": {"PID": 85, "Status": 120}},
    ))

    result = load_config(path)

    assert result.services_table == TableConfig(
        column_widths={"PID": 90, "Status": 140, "Startup": 95}
    )
    assert result.processes_table == TableConfig(column_widths={"PID": 85, "Status": 120})


def test_load_config_one_table_section_without_the_other(tmp_path):
    path = write_config(tmp_path, _minimal(processes_table={"column_widths": {"Status": 120}}))

    result = load_config(path)

    assert result.services_table == TableConfig()
    assert result.processes_table.column_widths == {"Status": 120}


def test_load_config_ignores_flat_column_widths_from_the_previous_layout(tmp_path):
    """The widths lived under main_window for exactly one build; the move to
    per-table sections is a hard cut like the nesting one, and the old keys are
    not read rather than half-migrated."""
    path = write_config(tmp_path, _minimal(main_window={
        "column_widths": {"services.PID": 90, "processes.Status": 120},
    }))

    result = load_config(path)

    assert result.services_table.column_widths is None
    assert result.processes_table.column_widths is None


@pytest.mark.parametrize("section", ["services_table", "processes_table"])
@pytest.mark.parametrize("bad_value", ["nope", ["PID", 90], 90, True, None])
def test_load_config_rejects_column_widths_that_are_not_an_object(tmp_path, section, bad_value):
    path = write_config(tmp_path, _minimal(**{section: {"column_widths": bad_value}}))

    with pytest.raises(ConfigError, match=rf"{section}\.column_widths"):
        load_config(path)


@pytest.mark.parametrize("section", ["services_table", "processes_table"])
@pytest.mark.parametrize("bad_value", ["90", 90.5, True, None, 0, -10])
def test_load_config_rejects_bad_column_width_values(tmp_path, section, bad_value):
    path = write_config(tmp_path, _minimal(**{section: {"column_widths": {"PID": bad_value}}}))

    with pytest.raises(ConfigError, match=rf"{section}\.column_widths"):
        load_config(path)


def test_create_default_config_omits_the_table_sections(tmp_path):
    """The widths are the app's own state rather than a setting: the window
    writes them the first time it closes, into sections it creates itself."""
    path = str(tmp_path / "config.json")

    create_default_config(path)

    raw = json.loads(open(path, encoding="utf-8").read())
    assert "services_table" not in raw
    assert "processes_table" not in raw


def test_create_default_config_spells_out_the_settings_it_defaults(tmp_path):
    """A generated config is also how the settings are discovered, so the knobs
    are written out at their defaults rather than left implicit."""
    path = str(tmp_path / "config.json")

    create_default_config(path)

    raw = json.loads(open(path, encoding="utf-8").read())
    assert raw["main_window"] == {
        "poll_interval_seconds": 2,
        "form": "full",
        "compact_max_services": 10,
        "compact_max_processes": 10,
        "width": 1100,
        "height": 750,
        "maximized": False,
    }
    assert raw["add_service_window"] == {"refresh_interval_seconds": 10}


def test_create_default_config_omits_the_splitter_position(tmp_path):
    """That one is the app's own state rather than a setting, and the window
    writes it the first time it closes."""
    path = str(tmp_path / "config.json")

    create_default_config(path)

    raw = json.loads(open(path, encoding="utf-8").read())
    assert "splitter_sizes" not in raw["main_window"]


def test_create_default_config_refuses_to_overwrite(tmp_path):
    """It exists to bootstrap a missing file. Replacing a config someone already
    has is the one thing it must never do."""
    path = write_config(tmp_path, _minimal())
    before = open(path, encoding="utf-8").read()

    with pytest.raises(ConfigError, match="already exists"):
        create_default_config(path)

    assert open(path, encoding="utf-8").read() == before


def test_create_default_config_reports_a_directory_it_cannot_write_to(tmp_path):
    path = str(tmp_path / "no_such_directory" / "config.json")

    with pytest.raises(ConfigError, match="Could not write config file"):
        create_default_config(path)


# -- processes array ---------------------------------------------------------


def test_load_config_processes(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "processes": [{"path": "C:\\Sim\\bin\\worker.exe", "display_name": "Sim Worker"}],
    })

    result = load_config(path)

    assert result.processes == [
        ProcessConfig(path="C:\\Sim\\bin\\worker.exe", display_name="Sim Worker")
    ]


def test_load_config_processes_absent_is_empty(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
    })

    assert load_config(path).processes == []


def test_load_config_process_display_name_defaults_to_basename(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "processes": [{"path": "C:\\Sim\\bin\\worker.exe"}],
    })

    assert load_config(path).processes[0].display_name == "worker.exe"


def test_load_config_process_missing_path(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "processes": [{"display_name": "Nameless"}],
    })

    with pytest.raises(ConfigError, match="missing required field: path"):
        load_config(path)


def test_load_config_process_empty_path(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "processes": [{"path": "   "}],
    })

    with pytest.raises(ConfigError, match="non-empty path"):
        load_config(path)


def test_load_config_processes_not_a_list(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "processes": {"path": "C:\\w.exe"},
    })

    with pytest.raises(ConfigError, match="processes must be a list"):
        load_config(path)


def test_load_config_duplicate_process_path_ignores_case_and_separator(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "processes": [
            {"path": "C:\\Sim\\bin\\worker.exe"},
            {"path": "c:/sim/bin/worker.exe"},
        ],
    })

    with pytest.raises(ConfigError, match="duplicate process path"):
        load_config(path)


# -- add_process_window section and tables_splitter_sizes --


def test_load_config_add_process_window_defaults(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
    })

    assert load_config(path).add_process_window == AddProcessWindowConfig(
        refresh_interval_seconds=10
    )


def test_load_config_add_process_window_zero_disables_refresh(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "add_process_window": {"refresh_interval_seconds": 0},
    })

    assert load_config(path).add_process_window.refresh_interval_seconds == 0


def test_load_config_add_process_window_rejects_negative(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "add_process_window": {"refresh_interval_seconds": -1},
    })

    with pytest.raises(ConfigError, match="add_process_window.refresh_interval_seconds"):
        load_config(path)


def test_load_config_tables_splitter_sizes(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "main_window": {"tables_splitter_sizes": [300, 150]},
    })

    assert load_config(path).main_window.tables_splitter_sizes == [300, 150]


def test_load_config_tables_splitter_sizes_absent_is_none(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
    })

    assert load_config(path).main_window.tables_splitter_sizes is None


def test_load_config_tables_splitter_sizes_rejects_wrong_length(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "main_window": {"tables_splitter_sizes": [300]},
    })

    with pytest.raises(ConfigError, match="main_window.tables_splitter_sizes"):
        load_config(path)


def test_create_default_config_includes_processes_and_window(tmp_path):
    path = str(tmp_path / "config.json")

    create_default_config(path)

    written = json.loads(open(path, encoding="utf-8").read())
    assert written["processes"] == []
    assert written["add_process_window"] == {"refresh_interval_seconds": 10}
    # And it round-trips through the loader it was written for.
    assert load_config(path).processes == []


# -- process config write helpers --------------------------------------------


def _config_with_processes(tmp_path, processes):
    return write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "processes": processes,
    })


def test_append_processes_to_config(tmp_path):
    path = _config_with_processes(tmp_path, [])

    added = append_processes_to_config(
        path, [ProcessConfig(path="C:\\Sim\\bin\\worker.exe", display_name="Sim Worker")]
    )

    assert [p.path for p in added] == ["C:\\Sim\\bin\\worker.exe"]
    assert load_config(path).processes[0].display_name == "Sim Worker"


def test_append_processes_creates_a_missing_array(tmp_path):
    """A config written before this feature has no processes key at all, and
    adding the first process must not be a config error."""
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
    })

    append_processes_to_config(path, [ProcessConfig(path="C:\\w.exe", display_name="w.exe")])

    assert load_config(path).processes[0].path == "C:\\w.exe"


def test_append_processes_skips_one_already_there_under_another_spelling(tmp_path):
    path = _config_with_processes(tmp_path, [{"path": "C:\\Sim\\bin\\worker.exe"}])

    added = append_processes_to_config(
        path, [ProcessConfig(path="c:/sim/bin/worker.exe", display_name="Dup")]
    )

    assert added == []
    assert len(load_config(path).processes) == 1


def test_remove_process_from_config(tmp_path):
    path = _config_with_processes(tmp_path, [
        {"path": "C:\\Sim\\bin\\worker.exe"},
        {"path": "C:\\Sim\\bin\\tracer.exe"},
    ])

    assert remove_process_from_config(path, "c:/sim/bin/worker.exe") is True
    assert [p.path for p in load_config(path).processes] == ["C:\\Sim\\bin\\tracer.exe"]


def test_remove_process_absent_is_not_an_error(tmp_path):
    path = _config_with_processes(tmp_path, [])

    assert remove_process_from_config(path, "C:\\nope.exe") is False


def test_remove_process_when_array_missing(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
    })

    assert remove_process_from_config(path, "C:\\nope.exe") is False


def test_update_process_display_name(tmp_path):
    path = _config_with_processes(tmp_path, [{"path": "C:\\Sim\\bin\\worker.exe"}])

    assert update_process_display_name(path, "c:/sim/bin/worker.exe", "Renamed") is True
    assert load_config(path).processes[0].display_name == "Renamed"


def test_update_process_display_name_absent_is_not_an_error(tmp_path):
    path = _config_with_processes(tmp_path, [])

    assert update_process_display_name(path, "C:\\nope.exe", "X") is False


def test_process_writes_preserve_unmodelled_keys(tmp_path):
    path = write_config(tmp_path, {
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "processes": [],
        "something_we_do_not_model": {"keep": "me"},
    })

    append_processes_to_config(path, [ProcessConfig(path="C:\\w.exe", display_name="w.exe")])

    written = json.loads(open(path, encoding="utf-8").read())
    assert written["something_we_do_not_model"] == {"keep": "me"}


# --- directory writability probe ---------------------------------------------


def test_directory_is_writable_for_an_ordinary_directory(tmp_path):
    assert directory_is_writable(str(tmp_path)) is True


def test_directory_is_not_writable_when_it_does_not_exist(tmp_path):
    assert directory_is_writable(str(tmp_path / "missing")) is False


def test_directory_is_not_writable_when_creation_fails(tmp_path, monkeypatch):
    def denied(*args, **kwargs):
        raise PermissionError("access denied")

    monkeypatch.setattr("config.tempfile.mkstemp", denied)

    assert directory_is_writable(str(tmp_path)) is False


def test_the_probe_leaves_nothing_behind(tmp_path):
    directory_is_writable(str(tmp_path))

    assert list(tmp_path.iterdir()) == []
