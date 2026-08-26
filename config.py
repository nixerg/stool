import json
import os
import tempfile
from dataclasses import dataclass, field

from process_manager import normalized_path


class ConfigError(Exception):
    pass


@dataclass
class ServiceConfig:
    name: str
    display_name: str
    kill_timeout_seconds: float | None = None
    start_timeout_seconds: float | None = None


@dataclass
class ProcessConfig:
    """An executable the user is watching. Identified by its path, because the
    thing being tracked is the image, not any one process started from it."""

    path: str
    display_name: str


@dataclass
class MainWindowConfig:
    """Settings owned by the main window. Grouped under their own section so they
    cannot be confused with the Add Service window's, which reads the same way at
    a glance but ticks to a different clock."""

    # How often the status and PID columns are re-read.
    poll_interval_seconds: float = 2
    # Which of the window's two forms was last used: "full" (tables, log and
    # every control) or "compact" (the small window). The app writes it back the
    # moment it is switched, so the next start opens the same one.
    form: str = "full"
    # How many service and process rows, at most, shape the compact window's
    # height. Beyond these the lists scroll instead -- ten rows is where the
    # small window stops being small.
    compact_max_services: int = 10
    compact_max_processes: int = 10
    width: int = 1100
    height: int = 750
    # Heights of the table pane and the log pane, written back on close.
    # None means "no saved split yet"; the window picks its own proportions.
    splitter_sizes: list[int] | None = None
    # Heights of the services table and the processes table inside the top pane.
    # None means "no saved split yet", as with splitter_sizes.
    tables_splitter_sizes: list[int] | None = None
    # Whether the window was maximized when it last closed. Width and height are
    # still saved alongside -- they are the size a restored (un-maximized)
    # window comes back at.
    maximized: bool = False


@dataclass
class TableConfig:
    """Settings owned by one of the two tables. One class for both: unlike the
    two windows' refresh intervals, nothing about a column width ticks to a
    different clock depending on which table it sizes, so the sections differ
    only in where they live, not in what they mean."""

    # Widths of this table's draggable columns, keyed by heading text --
    # "Status" -- rather than index, so reordering a column cannot quietly hand
    # one column's width to another. None means "nothing saved yet"; entries
    # naming no living column are ignored when restored.
    column_widths: dict[str, int] | None = None


@dataclass
class AddServiceWindowConfig:
    """Settings owned by the Add Service window."""

    # How often the dialog re-enumerates installed services. 0 = off.
    refresh_interval_seconds: float = 10


@dataclass
class AddProcessWindowConfig:
    """Settings owned by the Add Process window."""

    # How often the dialog re-enumerates running processes. 0 = off.
    refresh_interval_seconds: float = 10


@dataclass
class AppConfig:
    kill_timeout_seconds: float
    log_file: str
    services: list[ServiceConfig]
    # How long a start may take to show as running before it counts as failed.
    # Optional rather than required so configs written before it existed still load.
    start_timeout_seconds: float = 30
    # Both sections are optional: every key in them has a default, so a config can
    # leave either out entirely -- which is what lets a generated one stay minimal.
    main_window: MainWindowConfig = field(default_factory=MainWindowConfig)
    add_service_window: AddServiceWindowConfig = field(default_factory=AddServiceWindowConfig)
    add_process_window: AddProcessWindowConfig = field(default_factory=AddProcessWindowConfig)
    # Optional for the same reason the array is: a config predating this feature
    # must still construct.
    processes: list[ProcessConfig] = field(default_factory=list)
    # Each table's own settings section, holding what the window writes back on
    # close. Optional like every section: a config predating them has nothing to
    # say and takes the defaults.
    services_table: TableConfig = field(default_factory=TableConfig)
    processes_table: TableConfig = field(default_factory=TableConfig)


_REQUIRED_TOP_LEVEL_FIELDS = ("kill_timeout_seconds", "log_file", "services")

# Below this the table columns and the log view stop being readable. Public
# because the window checks it before saving its own size back.
MIN_WINDOW_DIMENSION = 400

# The window forms the app can be in. The compact one is the small window: the
# two lists as lamps and buttons, nothing else.
WINDOW_FORMS = ("full", "compact")

# The two required top-level settings have no dataclass default to borrow, so a
# generated config needs its own starting values for them.
_DEFAULT_KILL_TIMEOUT_SECONDS = 30
_DEFAULT_LOG_FILE = "service_control.log"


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


def _window_dimension(section: dict, key: str, field_description: str, default: int) -> int:
    if key not in section:
        return default
    value = section[key]
    # bool is a subclass of int, but `true` is not a meaningful pixel count.
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"Config field {field_description} must be an integer, got: {value!r}")
    if value < MIN_WINDOW_DIMENSION:
        raise ConfigError(
            f"Config field {field_description} must be at least {MIN_WINDOW_DIMENSION}, "
            f"got: {value!r}"
        )
    return value


def _maximized(section: dict) -> bool:
    """Whether the window was maximized when it last closed. Written by the app
    itself, but validated like everything else: a hand-edited non-boolean would
    otherwise reach setWindowState as garbage."""
    value = section.get("maximized", MainWindowConfig.maximized)
    if not isinstance(value, bool):
        raise ConfigError(f"Config field main_window.maximized must be a boolean, got: {value!r}")
    return value


def _window_form(section: dict) -> str:
    """Which form the window opens in. Written by the app itself, but validated
    like everything else: a hand-edited or truncated value must not reach the
    window as garbage it would have to guess at."""
    value = section.get("form", MainWindowConfig.form)
    if value not in WINDOW_FORMS:
        forms = " or ".join(repr(form) for form in WINDOW_FORMS)
        raise ConfigError(f"Config field main_window.form must be {forms}, got: {value!r}")
    return value


def _positive_int(section: dict, key: str, default: int) -> int:
    """A whole number of rows, at least one -- the compact window's caps. A
    fraction or a zero would make a window that fits nothing."""
    value = section.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"Config field main_window.{key} must be an integer, got: {value!r}")
    if value < 1:
        raise ConfigError(f"Config field main_window.{key} must be at least 1, got: {value!r}")
    return value


def _splitter_sizes(section: dict, key: str = "splitter_sizes") -> list[int] | None:
    """Parse a persisted pair of pane heights. These values are written by the app
    itself, but they are still validated: a hand-edited or truncated one would
    otherwise reach QSplitter.setSizes() as garbage."""
    field_description = f"main_window.{key}"
    if key not in section:
        return None
    value = section[key]
    if not isinstance(value, list) or len(value) != 2:
        raise ConfigError(
            f"Config field {field_description} must be a list of two integers, got: {value!r}"
        )
    for size in value:
        # bool is a subclass of int, but `true` is not a meaningful pixel count.
        if isinstance(size, bool) or not isinstance(size, int):
            raise ConfigError(
                f"Config field {field_description} must contain integers, got: {size!r}"
            )
        if size <= 0:
            raise ConfigError(
                f"Config field {field_description} must contain positive sizes, got: {size!r}"
            )
    return list(value)


def _column_widths(section: dict, section_name: str) -> dict[str, int] | None:
    """Parse one table's persisted column widths. Written by the app itself, but
    validated like everything else: a hand-edited or truncated value would
    otherwise reach QHeaderView.setColumnWidth() as garbage. Keys naming no
    column this build knows are not an error -- they are simply never looked up
    on restore."""
    field_description = f"{section_name}.column_widths"
    if "column_widths" not in section:
        return None
    value = section["column_widths"]
    if not isinstance(value, dict):
        raise ConfigError(f"Config field {field_description} must be an object, got: {value!r}")
    widths = {}
    for key, width in value.items():
        # bool is a subclass of int, but `true` is not a meaningful pixel count.
        if isinstance(width, bool) or not isinstance(width, int):
            raise ConfigError(
                f"Config field {field_description} must contain integer widths, got: {width!r}"
            )
        if width <= 0:
            raise ConfigError(
                f"Config field {field_description} must contain positive widths, got: {width!r}"
            )
        widths[key] = width
    return widths


def _table_config(raw: dict, name: str) -> TableConfig:
    """Parse one table's settings section. An absent section is an empty one."""
    return TableConfig(column_widths=_column_widths(_section(raw, name), name))


def _section(raw: dict, name: str) -> dict:
    """Pull out one settings section. An absent section is an empty one -- every
    key it could hold has a default."""
    if name not in raw:
        return {}
    value = raw[name]
    if not isinstance(value, dict):
        raise ConfigError(f"Config field {name} must be an object, got: {value!r}")
    return value


def _main_window_config(raw: dict) -> MainWindowConfig:
    section = _section(raw, "main_window")

    poll_interval = section.get("poll_interval_seconds", MainWindowConfig.poll_interval_seconds)
    _validate_positive_number(poll_interval, "main_window.poll_interval_seconds")

    return MainWindowConfig(
        poll_interval_seconds=poll_interval,
        form=_window_form(section),
        compact_max_services=_positive_int(
            section, "compact_max_services", MainWindowConfig.compact_max_services
        ),
        compact_max_processes=_positive_int(
            section, "compact_max_processes", MainWindowConfig.compact_max_processes
        ),
        width=_window_dimension(section, "width", "main_window.width", MainWindowConfig.width),
        height=_window_dimension(section, "height", "main_window.height", MainWindowConfig.height),
        splitter_sizes=_splitter_sizes(section),
        tables_splitter_sizes=_splitter_sizes(section, "tables_splitter_sizes"),
        maximized=_maximized(section),
    )


def _add_service_window_config(raw: dict) -> AddServiceWindowConfig:
    section = _section(raw, "add_service_window")

    # 0 disables the dialog's auto-refresh, so this one may be zero.
    refresh_interval = section.get(
        "refresh_interval_seconds", AddServiceWindowConfig.refresh_interval_seconds
    )
    _validate_non_negative_number(refresh_interval, "add_service_window.refresh_interval_seconds")

    return AddServiceWindowConfig(refresh_interval_seconds=refresh_interval)


def _add_process_window_config(raw: dict) -> AddProcessWindowConfig:
    section = _section(raw, "add_process_window")

    # 0 disables the dialog's auto-refresh, so this one may be zero.
    refresh_interval = section.get(
        "refresh_interval_seconds", AddProcessWindowConfig.refresh_interval_seconds
    )
    _validate_non_negative_number(refresh_interval, "add_process_window.refresh_interval_seconds")

    return AddProcessWindowConfig(refresh_interval_seconds=refresh_interval)


def _processes(raw: dict) -> list[ProcessConfig]:
    """Parse the optional `processes` array.

    Optional, unlike `services`: every config written before processes existed
    has no such key and must keep loading."""
    if "processes" not in raw:
        return []

    entries = raw["processes"]
    if not isinstance(entries, list):
        raise ConfigError(f"Config field processes must be a list, got: {entries!r}")

    processes = []
    seen_paths = set()
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ConfigError(f"Process at index {i} must be an object, got: {entry!r}")
        if "path" not in entry:
            raise ConfigError(f"Process at index {i} is missing required field: path")
        path = entry["path"]
        if not isinstance(path, str) or not path.strip():
            raise ConfigError(f"Process at index {i} must have a non-empty path, got: {path!r}")

        # Compared normalised so two spellings of one file cannot both be tracked
        # and then fight over the same rows.
        key = normalized_path(path)
        if key in seen_paths:
            raise ConfigError(f"Config lists duplicate process path: {path}")
        seen_paths.add(key)

        processes.append(ProcessConfig(
            path=path,
            display_name=entry.get("display_name") or os.path.basename(path),
        ))
    return processes


def load_config(path: str) -> AppConfig:
    if not os.path.isfile(path):
        raise ConfigError(f"Config file not found: {path}")

    # Every caller catches ConfigError and nothing else, so an unreadable or
    # wrongly-encoded file has to arrive as one too -- a config saved from Notepad
    # as UTF-16 otherwise takes down the startup dialog that would have named it.
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Config file contains invalid JSON: {exc}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Could not read config file {path}: {exc}") from exc

    # Not named `field`: that is the dataclasses import this module also uses.
    for required_field in _REQUIRED_TOP_LEVEL_FIELDS:
        if required_field not in raw:
            raise ConfigError(f"Config is missing required field: {required_field}")

    _validate_positive_number(raw["kill_timeout_seconds"], "kill_timeout_seconds")

    start_timeout = raw.get("start_timeout_seconds", AppConfig.start_timeout_seconds)
    _validate_positive_number(start_timeout, "start_timeout_seconds")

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
        start_timeout_seconds=start_timeout,
        log_file=raw["log_file"],
        services=services,
        main_window=_main_window_config(raw),
        add_service_window=_add_service_window_config(raw),
        add_process_window=_add_process_window_config(raw),
        processes=_processes(raw),
        services_table=_table_config(raw, "services_table"),
        processes_table=_table_config(raw, "processes_table"),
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


def directory_is_writable(path: str) -> bool:
    """Can this process create a file in `path`?

    Answered by doing what _write_json_atomically does — creating and deleting
    a temp file there — because os.access(W_OK) on Windows reports on the
    read-only attribute, which says little about whether a write would succeed.
    A missing directory counts as unwritable: there is nothing there to write
    into."""
    try:
        fd, tmp_path = tempfile.mkstemp(dir=path, prefix=".writable-", suffix=".tmp")
    except OSError:
        return False
    os.close(fd)
    try:
        os.remove(tmp_path)
    except OSError:
        # The probe wrote its answer already; a temp file that will not delete
        # is the cleaner's problem, not the caller's.
        pass
    return True


def create_default_config(path: str) -> None:
    """Write a starting config: every setting at its default, and no services.

    A generated config is also how the settings get discovered, so the knobs are
    written out explicitly rather than left to the loader's defaults. What the
    app owns rather than the user -- the splitter position -- is left out; the
    window writes that the first time it closes.

    Refuses to overwrite. This exists to bootstrap a missing file, and replacing
    a config someone already has is the one thing it must never do."""
    if os.path.exists(path):
        raise ConfigError(f"Config file already exists: {path}")

    _write_json_atomically(path, {
        "kill_timeout_seconds": _DEFAULT_KILL_TIMEOUT_SECONDS,
        "start_timeout_seconds": AppConfig.start_timeout_seconds,
        "log_file": _DEFAULT_LOG_FILE,
        "main_window": {
            "poll_interval_seconds": MainWindowConfig.poll_interval_seconds,
            "form": MainWindowConfig.form,
            "compact_max_services": MainWindowConfig.compact_max_services,
            "compact_max_processes": MainWindowConfig.compact_max_processes,
            "width": MainWindowConfig.width,
            "height": MainWindowConfig.height,
            "maximized": MainWindowConfig.maximized,
        },
        "add_service_window": {
            "refresh_interval_seconds": AddServiceWindowConfig.refresh_interval_seconds,
        },
        "add_process_window": {
            "refresh_interval_seconds": AddProcessWindowConfig.refresh_interval_seconds,
        },
        "services": [],
        "processes": [],
    })


def _read_raw_config(path: str) -> dict:
    """Load the config file as plain JSON, for the write paths.

    They edit the raw document rather than re-serialising a loaded AppConfig so
    that any key this module does not model survives the round trip."""
    if not os.path.isfile(path):
        raise ConfigError(f"Config file not found: {path}")

    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Config file contains invalid JSON: {exc}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"Could not read config file {path}: {exc}") from exc


def _array_for_write(raw: dict, array_key: str, optional: bool, message: str):
    """The named array from a raw config document, ready to be edited.

    `optional` covers `processes`, which a config predating it simply does not
    have: absent means empty rather than malformed. `services` is required, so an
    absent array there is a config error like any other."""
    entries = raw.get(array_key)
    if entries is None and optional:
        return None
    if not isinstance(entries, list):
        raise ConfigError(message)
    return entries


def _append_to_array(path, array_key, items, to_entry, identity_of, plural, optional=False):
    if not items:
        return []

    raw = _read_raw_config(path)
    entries = _array_for_write(
        raw, array_key, optional,
        f"Config field {array_key} must be a list before {plural} can be added",
    )
    if entries is None:
        entries = []
        raw[array_key] = entries

    seen = {identity_of(e) for e in entries if isinstance(e, dict)}
    added = []
    for item in items:
        entry = to_entry(item)
        key = identity_of(entry)
        if key in seen:
            continue
        seen.add(key)
        entries.append(entry)
        added.append(item)

    if not added:
        return []

    _write_json_atomically(path, raw)
    return added


def _remove_from_array(path, array_key, matches, noun, optional=False):
    raw = _read_raw_config(path)
    entries = _array_for_write(
        raw, array_key, optional,
        f"Config field {array_key} must be a list before a {noun} can be removed",
    )
    if entries is None:
        return False

    remaining = [e for e in entries if not (isinstance(e, dict) and matches(e))]
    if len(remaining) == len(entries):
        return False

    raw[array_key] = remaining
    _write_json_atomically(path, raw)
    return True


def _update_entry_field(path, array_key, matches, field_name, value, noun, optional=False):
    raw = _read_raw_config(path)
    entries = _array_for_write(
        raw, array_key, optional,
        f"Config field {array_key} must be a list before a {noun} can be renamed",
    )
    if entries is None:
        return False

    for entry in entries:
        if isinstance(entry, dict) and matches(entry):
            entry[field_name] = value
            _write_json_atomically(path, raw)
            return True
    return False


def _service_identity(entry: dict):
    return entry.get("name")


def _service_matches(name: str):
    return lambda entry: entry.get("name") == name


def append_services_to_config(path: str, services: list[ServiceConfig]) -> list[ServiceConfig]:
    """Append services to the `services` array of an existing config file.

    Returns the services actually written; names already present are skipped."""
    return _append_to_array(
        path, "services", services, _service_to_entry, _service_identity, "services"
    )


def remove_service_from_config(path: str, name: str) -> bool:
    """Drop the entry with this service name from the `services` array.

    Returns True if an entry was removed, False if the name was not there — a
    service the user removed before it was ever persisted is not an error."""
    return _remove_from_array(path, "services", _service_matches(name), "service")


def update_service_display_name(path: str, name: str, display_name: str) -> bool:
    """Set the display_name of the entry with this service name.

    Returns True if an entry was rewritten, False if the name was not there — the
    same tolerance remove_service_from_config has, for a service renamed before it
    was ever persisted."""
    return _update_entry_field(
        path, "services", _service_matches(name), "display_name", display_name, "service"
    )


def _process_to_entry(proc: ProcessConfig) -> dict:
    return {"path": proc.path, "display_name": proc.display_name}


def _process_identity(entry: dict) -> str:
    return normalized_path(entry.get("path") or "")


def _process_matches(process_path: str):
    key = normalized_path(process_path)
    return lambda entry: _process_identity(entry) == key


def append_processes_to_config(path: str, processes: list[ProcessConfig]) -> list[ProcessConfig]:
    """Append processes to the `processes` array, creating it if the config
    predates the array. Paths already present — under any spelling — are skipped."""
    return _append_to_array(
        path, "processes", processes, _process_to_entry, _process_identity,
        "processes", optional=True,
    )


def remove_process_from_config(path: str, process_path: str) -> bool:
    return _remove_from_array(
        path, "processes", _process_matches(process_path), "process", optional=True
    )


def update_process_display_name(path: str, process_path: str, display_name: str) -> bool:
    return _update_entry_field(
        path, "processes", _process_matches(process_path), "display_name", display_name,
        "process", optional=True,
    )


def update_config_sections(path: str, sections: dict[str, dict]) -> None:
    """Set keys inside several sections of the config file in one read-modify-write,
    leaving the rest of the file -- and each section's other keys -- untouched.

    Used for the state the app itself owns and writes back on close: the window
    geometry, the splitter positions, the tables' column widths. One write rather
    than one per section, because rewriting the config reformats it, and closing
    the window must not reformat it once per thing that moved. A section is
    created if it is not there yet: a generated config leaves out what it has no
    value for. Sections with empty field dicts are skipped."""
    fields_by_name = {name: fields for name, fields in sections.items() if fields}
    if not fields_by_name:
        return

    raw = _read_raw_config(path)
    for section, fields in fields_by_name.items():
        existing = raw.get(section, {})
        if not isinstance(existing, dict):
            raise ConfigError(
                f"Config field {section} must be an object before it can be written to"
            )
        existing.update(fields)
        raw[section] = existing
    _write_json_atomically(path, raw)


def update_config_section(path: str, section: str, fields: dict) -> None:
    """Set keys inside one section of the config file, leaving the rest of the
    file -- and the section's other keys -- untouched."""
    update_config_sections(path, {section: fields})
