import json
import logging
import sys
import types

import pytest

from main import is_admin, parse_args, main


def write_config(tmp_path, log_file):
    # Built with json.dumps, not string interpolation: on Windows a real path is
    # full of backslashes, which are invalid JSON escapes.
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({
        "kill_timeout_seconds": 30,
        "log_file": log_file,
        "services": [{"name": "Spooler"}],
    }))
    return config_path


def test_parse_args_custom_config_path():
    args = parse_args(["--config", "custom.json"])
    assert args.config == "custom.json"


def test_is_admin_true_on_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    fake_windll = types.SimpleNamespace(shell32=types.SimpleNamespace(IsUserAnAdmin=lambda: 1))
    import ctypes
    monkeypatch.setattr(ctypes, "windll", fake_windll, raising=False)

    assert is_admin() is True


def test_is_admin_false_on_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    fake_windll = types.SimpleNamespace(shell32=types.SimpleNamespace(IsUserAnAdmin=lambda: 0))
    import ctypes
    monkeypatch.setattr(ctypes, "windll", fake_windll, raising=False)

    assert is_admin() is False


def test_is_admin_false_when_check_raises(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    import ctypes

    class Raising:
        def __getattr__(self, name):
            raise OSError("no windll here")

    monkeypatch.setattr(ctypes, "windll", Raising(), raising=False)

    assert is_admin() is False


def test_main_skips_elevation_check_on_non_windows(monkeypatch, tmp_path):
    """On non-Windows platforms (this dev/test environment), main() must not
    attempt the Windows-only elevation dance, and should proceed straight to
    loading config and building the app."""
    monkeypatch.setattr(sys, "platform", "linux")

    config_path = write_config(tmp_path, str(tmp_path / "app.log"))

    built = {}

    class FakeApp:
        def __init__(self, argv):
            pass

        def exec(self):
            return 0

    class FakeWindow:
        def __init__(self, app_config, controller, log_emitter, config_path, process_controller=None):
            built["app_config"] = app_config
            built["config_path"] = config_path

        def show(self):
            pass

    monkeypatch.setattr("main.QApplication", FakeApp)
    monkeypatch.setattr("main.MainWindow", FakeWindow)

    exit_code = main(["--config", str(config_path)])

    assert exit_code == 0
    assert built["app_config"].services[0].name == "Spooler"


def test_main_passes_the_config_path_to_the_window(monkeypatch, tmp_path):
    """The window writes newly added services back to the config file it was
    started from, so it needs the resolved --config path, not the default."""
    monkeypatch.setattr(sys, "platform", "linux")

    config_path = write_config(tmp_path, str(tmp_path / "app.log"))
    built = {}

    class RecordingWindow:
        def __init__(self, app_config, controller, log_emitter, config_path, process_controller=None):
            built["config_path"] = config_path

        def show(self):
            pass

    monkeypatch.setattr("main.QApplication", FakeApp)
    monkeypatch.setattr("main.MainWindow", RecordingWindow)

    main(["--config", str(config_path)])

    assert built["config_path"] == str(config_path)


class FakeApp:
    def __init__(self, argv):
        pass

    def exec(self):
        return 0


class FakeWindow:
    def __init__(self, app_config, controller, log_emitter, config_path, process_controller=None):
        pass

    def show(self):
        pass


def test_main_relaunches_as_admin_and_exits_zero_on_success(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr("main.is_admin", lambda: False)

    calls = []

    def fake_relaunch(config_path):
        calls.append(config_path)
        return 42  # ShellExecuteW returns > 32 on success

    monkeypatch.setattr("main.relaunch_as_admin", fake_relaunch)

    exit_code = main([])

    # The elevated child gets an explicit working directory, so it must be told
    # which config to use rather than re-deriving a relative default there.
    assert calls == ["config.json"]
    assert exit_code == 0


def test_main_returns_nonzero_when_relaunch_fails(monkeypatch):
    """ShellExecuteW returns <= 32 on failure, e.g. 5 (SE_ERR_ACCESSDENIED) when
    the user cancels the UAC prompt — that must not look like a successful run."""
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr("main.is_admin", lambda: False)
    monkeypatch.setattr("main.relaunch_as_admin", lambda config_path: 5)
    fake_message_box(monkeypatch)

    exit_code = main([])

    assert exit_code != 0


def fake_message_box(monkeypatch):
    boxes = []
    import ctypes
    monkeypatch.setattr(
        ctypes,
        "windll",
        types.SimpleNamespace(user32=types.SimpleNamespace(MessageBoxW=lambda *a: boxes.append(a))),
        raising=False,
    )
    return boxes


def test_main_explains_a_failed_relaunch_instead_of_vanishing(monkeypatch):
    """There is no console after an elevated relaunch attempt and no QApplication
    yet, so a failed one must put its own dialog up before exiting."""
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr("main.is_admin", lambda: False)
    monkeypatch.setattr("main.relaunch_as_admin", lambda config_path: 5)
    boxes = fake_message_box(monkeypatch)

    assert main([]) == 1
    assert len(boxes) == 1
    assert "administrator" in boxes[0][1].lower()


def test_main_treats_a_cancelled_uac_prompt_as_a_failed_relaunch(monkeypatch):
    """For the runas verb ShellExecuteW reports a declined elevation prompt as
    ERROR_CANCELLED (1223), which is above the <= 32 failure threshold — without
    the special case it reads as success and the app exits 0 having done nothing."""
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr("main.is_admin", lambda: False)
    monkeypatch.setattr("main.relaunch_as_admin", lambda config_path: 1223)
    boxes = fake_message_box(monkeypatch)

    assert main([]) != 0
    assert len(boxes) == 1
    assert "permission" in boxes[0][1].lower()


# --- single instance ----------------------------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="named mutexes are a Windows mechanism")
def test_a_second_acquire_of_the_instance_mutex_is_refused(tmp_path):
    from main import acquire_single_instance, release_single_instance

    config = str(tmp_path / "config.json")
    try:
        assert acquire_single_instance(config) is True
        assert acquire_single_instance(config) is False
    finally:
        release_single_instance()


@pytest.mark.skipif(sys.platform != "win32", reason="named mutexes are a Windows mechanism")
def test_releasing_the_instance_mutex_lets_the_next_acquire_through(tmp_path):
    """Windows reclaims the mutex when a real process exits; releasing is what
    the tests do in its place."""
    from main import acquire_single_instance, release_single_instance

    config = str(tmp_path / "config.json")
    try:
        assert acquire_single_instance(config) is True
    finally:
        release_single_instance()

    try:
        assert acquire_single_instance(config) is True
    finally:
        release_single_instance()


def test_main_refuses_to_start_when_another_instance_holds_the_lock(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("main.acquire_single_instance", lambda config_path: False)
    monkeypatch.setattr("main.QApplication", FakeApp)
    shown = capture_message_boxes(monkeypatch)
    built = {}

    class RecordingWindow(FakeWindow):
        def __init__(self, app_config, controller, log_emitter, config_path, process_controller=None):
            built["window"] = True

        def show(self):
            pass

    monkeypatch.setattr("main.MainWindow", RecordingWindow)
    config_path = write_config(tmp_path, str(tmp_path / "app.log"))

    exit_code = main(["--config", str(config_path)])

    # The user asked for an instance and one is running, so this is not an
    # error -- but no second window may come up.
    assert exit_code == 0
    assert built == {}
    assert len(shown) == 1
    assert shown[0][0] == "Already Running"


def test_main_warns_when_the_config_folder_is_not_writable(monkeypatch, tmp_path):
    """An exe left in a read-only folder would otherwise swallow every add,
    removal and rename silently: the session ends and nothing was kept."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("main.directory_is_writable", lambda path: False)
    monkeypatch.setattr("main.QApplication", FakeApp)
    monkeypatch.setattr("main.MainWindow", FakeWindow)
    shown = capture_message_boxes(monkeypatch)

    config_path = write_config(tmp_path, str(tmp_path / "app.log"))
    built = {}

    class RecordingWindow(FakeWindow):
        def __init__(self, app_config, controller, log_emitter, config_path, process_controller=None):
            built["window"] = True

        def show(self):
            pass

    monkeypatch.setattr("main.MainWindow", RecordingWindow)

    assert main(["--config", str(config_path)]) == 0
    assert len(shown) == 1
    assert shown[0][0] == "Read-only Folder"
    assert str(tmp_path) in shown[0][1]
    # The warning is not a refusal to open.
    assert built["window"] is True


def test_main_does_not_warn_when_the_config_folder_is_writable(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("main.QApplication", FakeApp)
    monkeypatch.setattr("main.MainWindow", FakeWindow)
    shown = capture_message_boxes(monkeypatch)

    config_path = write_config(tmp_path, str(tmp_path / "app.log"))

    assert main(["--config", str(config_path)]) == 0
    assert shown == []


def _unexpected_relaunch():
    raise AssertionError("relaunch_as_admin must not be called when already admin")


def test_main_does_not_relaunch_when_already_admin(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr("main.is_admin", lambda: True)
    monkeypatch.setattr("main.relaunch_as_admin", _unexpected_relaunch)
    monkeypatch.setattr("main.QApplication", FakeApp)
    monkeypatch.setattr("main.MainWindow", FakeWindow)

    config_path = write_config(tmp_path, str(tmp_path / "app.log"))

    assert main(["--config", str(config_path)]) == 0


def test_main_shows_message_box_and_exits_nonzero_on_config_error(monkeypatch, tmp_path):
    """A GUI app must not die with an invisible traceback — especially after an
    elevated relaunch, where the console vanishes instantly."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("main.QApplication", FakeApp)
    monkeypatch.setattr("main.MainWindow", FakeWindow)

    shown = []
    fake_message_box = types.SimpleNamespace(
        critical=lambda parent, title, text: shown.append((title, text))
    )
    monkeypatch.setattr("main.QMessageBox", fake_message_box)

    bad_config = tmp_path / "config.json"
    bad_config.write_text("{not valid json")

    exit_code = main(["--config", str(bad_config)])

    assert exit_code == 1
    assert len(shown) == 1
    assert shown[0][0] == "Configuration Error"
    assert "invalid JSON" in shown[0][1]


def test_main_resolves_relative_log_file_against_config_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("main.QApplication", FakeApp)
    monkeypatch.setattr("main.MainWindow", FakeWindow)

    log_paths = []

    def fake_setup_logging(path):
        log_paths.append(path)
        from logger import QtLogEmitter

        return QtLogEmitter()

    monkeypatch.setattr("main.setup_logging", fake_setup_logging)

    config_dir = tmp_path / "conf"
    config_dir.mkdir()
    config_path = write_config(config_dir, "service_control.log")

    main(["--config", str(config_path)])

    assert log_paths == [str(config_dir / "service_control.log")]


def test_main_leaves_absolute_log_file_untouched(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("main.QApplication", FakeApp)
    monkeypatch.setattr("main.MainWindow", FakeWindow)

    log_paths = []

    def fake_setup_logging(path):
        log_paths.append(path)
        from logger import QtLogEmitter

        return QtLogEmitter()

    monkeypatch.setattr("main.setup_logging", fake_setup_logging)

    absolute_log = tmp_path / "elsewhere.log"
    config_path = write_config(tmp_path, str(absolute_log))

    main(["--config", str(config_path)])

    assert log_paths == [str(absolute_log)]


# --- frozen (PyInstaller) behaviour -----------------------------------------


from main import default_config_path, relaunch_as_admin


def test_default_config_path_is_relative_when_running_from_source(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)

    assert default_config_path() == "config.json"


def test_default_config_path_sits_next_to_the_exe_when_frozen(monkeypatch, tmp_path):
    """A packaged exe is launched from wherever the user's shortcut points, so a
    bare relative path would look for config.json in an unrelated directory."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    exe = tmp_path / "ServiceControl.exe"
    monkeypatch.setattr(sys, "executable", str(exe))

    assert default_config_path() == str(tmp_path / "config.json")


def test_explicit_config_flag_still_wins_when_frozen(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "ServiceControl.exe"))

    assert parse_args(["--config", "other.json"]).config == "other.json"


def fake_shell_execute(monkeypatch):
    calls = []

    def shell_execute_w(hwnd, verb, file, params, directory, show):
        calls.append({
            "verb": verb,
            "file": file,
            "params": params,
            "directory": directory,
        })
        return 42

    import ctypes

    monkeypatch.setattr(
        ctypes,
        "windll",
        types.SimpleNamespace(shell32=types.SimpleNamespace(ShellExecuteW=shell_execute_w)),
        raising=False,
    )
    return calls


def test_relaunch_from_source_passes_the_script_to_the_interpreter(monkeypatch, tmp_path):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(sys, "executable", r"C:\Python\python.exe")
    script = tmp_path / "main.py"
    monkeypatch.setattr(sys, "argv", [str(script), "--config", "custom.json"])
    calls = fake_shell_execute(monkeypatch)

    assert relaunch_as_admin() == 42
    assert calls[0]["verb"] == "runas"
    assert calls[0]["file"] == r"C:\Python\python.exe"
    assert str(script) in calls[0]["params"]
    assert "--config" in calls[0]["params"]
    assert calls[0]["directory"] == str(tmp_path)


def test_relaunch_when_frozen_reruns_the_exe_without_a_script_argument(monkeypatch, tmp_path):
    """When frozen, sys.executable IS the app. Passing sys.argv[0] along would make
    the relaunched exe treat its own path as a positional argument."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    exe = tmp_path / "ServiceControl.exe"
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(sys, "argv", [str(exe), "--config", "custom.json"])
    calls = fake_shell_execute(monkeypatch)

    assert relaunch_as_admin() == 42
    assert calls[0]["file"] == str(exe)
    assert str(exe) not in calls[0]["params"]
    assert calls[0]["params"] == '"--config" "custom.json"'
    assert calls[0]["directory"] == str(tmp_path)


def test_relaunch_when_frozen_with_no_arguments(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    exe = tmp_path / "ServiceControl.exe"
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(sys, "argv", [str(exe)])
    calls = fake_shell_execute(monkeypatch)

    relaunch_as_admin()

    assert calls[0]["params"] == ""


# --- starting without a config ----------------------------------------------


def capture_message_boxes(monkeypatch):
    """Stand in for QMessageBox. Without this a config error reaches the real
    one, which aborts the process outright when there is no QApplication."""
    shown = []
    monkeypatch.setattr("main.QMessageBox", types.SimpleNamespace(
        critical=lambda parent, title, text: shown.append((title, text)),
        warning=lambda parent, title, text: shown.append((title, text)),
    ))
    return shown


def test_main_writes_a_default_config_when_the_default_path_is_missing(monkeypatch, tmp_path):
    """Nothing to read from is not a reason to refuse to open. The app writes a
    starting point and comes up with an empty list."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("main.QApplication", FakeApp)
    capture_message_boxes(monkeypatch)
    built = {}

    class RecordingWindow(FakeWindow):
        def __init__(self, app_config, controller, log_emitter, config_path, process_controller=None):
            built["app_config"] = app_config

        def show(self):
            pass

    monkeypatch.setattr("main.MainWindow", RecordingWindow)

    exit_code = main([])

    assert exit_code == 0
    assert (tmp_path / "config.json").is_file()
    assert built["app_config"].services == []


def test_a_config_written_at_startup_is_the_one_the_window_is_given(monkeypatch, tmp_path):
    """The window writes services back to the file it was started from, so the
    generated one has to be that file."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("main.QApplication", FakeApp)
    capture_message_boxes(monkeypatch)
    built = {}

    class RecordingWindow(FakeWindow):
        def __init__(self, app_config, controller, log_emitter, config_path, process_controller=None):
            built["config_path"] = config_path

        def show(self):
            pass

    monkeypatch.setattr("main.MainWindow", RecordingWindow)

    main([])

    from config import append_services_to_config, ServiceConfig
    append_services_to_config(
        built["config_path"], [ServiceConfig(name="Spooler", display_name="Print Spooler")]
    )
    raw = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert [e["name"] for e in raw["services"]] == ["Spooler"]


def test_main_does_not_touch_a_default_config_that_is_already_there(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("main.QApplication", FakeApp)
    monkeypatch.setattr("main.MainWindow", FakeWindow)
    capture_message_boxes(monkeypatch)
    write_config(tmp_path, str(tmp_path / "app.log"))
    before = (tmp_path / "config.json").read_text(encoding="utf-8")

    exit_code = main([])

    assert exit_code == 0
    assert (tmp_path / "config.json").read_text(encoding="utf-8") == before


def test_main_still_refuses_an_explicit_config_path_that_is_missing(monkeypatch, tmp_path):
    """--config names a specific file. Creating it instead would turn a typo into
    a fresh empty config and lose the one that was meant."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("main.QApplication", FakeApp)
    monkeypatch.setattr("main.MainWindow", FakeWindow)
    shown = capture_message_boxes(monkeypatch)
    missing = tmp_path / "typo.json"

    exit_code = main(["--config", str(missing)])

    assert exit_code == 1
    assert missing.exists() is False
    assert "not found" in shown[0][1]


def test_main_reports_a_default_config_it_could_not_write(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("main.QApplication", FakeApp)
    monkeypatch.setattr("main.MainWindow", FakeWindow)
    shown = capture_message_boxes(monkeypatch)

    from config import ConfigError

    def boom(path):
        raise ConfigError("config.json is read-only")

    monkeypatch.setattr("main.create_default_config", boom)

    exit_code = main([])

    assert exit_code == 1
    assert shown[0] == ("Configuration Error", "config.json is read-only")


def test_parse_args_leaves_the_config_path_unset_when_it_is_not_given(monkeypatch):
    """main resolves the default itself, because it also has to know whether the
    path was named -- only an unnamed one is created when it is missing."""
    assert parse_args([]).config is None


def test_main_falls_back_to_the_default_config_path(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("main.QApplication", FakeApp)
    write_config(tmp_path, str(tmp_path / "app.log"))
    built = {}

    class RecordingWindow(FakeWindow):
        def __init__(self, app_config, controller, log_emitter, config_path, process_controller=None):
            built["config_path"] = config_path

        def show(self):
            pass

    monkeypatch.setattr("main.MainWindow", RecordingWindow)

    main([])

    assert built["config_path"] == "config.json"


def test_main_resolves_the_frozen_default_before_creating_it(monkeypatch, tmp_path):
    """A frozen app's default sits next to the exe, not in whatever directory the
    shortcut happened to start it from."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "ServiceControl.exe"))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setattr("main.QApplication", FakeApp)
    monkeypatch.setattr("main.MainWindow", FakeWindow)
    capture_message_boxes(monkeypatch)

    exit_code = main([])

    assert exit_code == 0
    assert (tmp_path / "config.json").is_file()


def test_main_builds_a_process_controller(monkeypatch, tmp_path):
    """The window is useless without one: every process row would stay blank."""
    monkeypatch.setattr(sys, "platform", "linux")

    config_path = write_config(tmp_path, str(tmp_path / "app.log"))
    built = {}

    class RecordingWindow:
        def __init__(self, app_config, controller, log_emitter, config_path,
                     process_controller=None):
            built["process_controller"] = process_controller

        def show(self):
            pass

    monkeypatch.setattr("main.QApplication", FakeApp)
    monkeypatch.setattr("main.MainWindow", RecordingWindow)

    main(["--config", str(config_path)])

    # Typed, not merely non-None: ServiceController stores its logger on the same
    # attribute name, so handing the window the wrong controller would otherwise
    # satisfy both this test and the logger-identity one below.
    from process_controller import ProcessController

    assert isinstance(built["process_controller"], ProcessController)


def test_process_controller_shares_the_service_logger(monkeypatch, tmp_path):
    """Otherwise process log lines land in a logger the app's log view never reads."""
    monkeypatch.setattr(sys, "platform", "linux")

    config_path = write_config(tmp_path, str(tmp_path / "app.log"))
    built = {}

    class RecordingWindow:
        def __init__(self, app_config, controller, log_emitter, config_path,
                     process_controller=None):
            built["process_controller"] = process_controller

        def show(self):
            pass

    monkeypatch.setattr("main.QApplication", FakeApp)
    monkeypatch.setattr("main.MainWindow", RecordingWindow)

    main(["--config", str(config_path)])

    assert built["process_controller"]._logger is logging.getLogger("service_control")


def test_read_only_warning_keeps_the_log_clause_when_the_log_lives_in_the_folder(
    monkeypatch, tmp_path
):
    """The default case: a relative log_file resolves into the config folder, so a
    read-only folder really does mean nothing gets logged."""
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("main.directory_is_writable", lambda path: False)
    monkeypatch.setattr("main.QApplication", FakeApp)
    monkeypatch.setattr("main.MainWindow", FakeWindow)
    shown = capture_message_boxes(monkeypatch)

    config_path = write_config(tmp_path, "app.log")

    assert main(["--config", str(config_path)]) == 0
    assert shown[0][0] == "Read-only Folder"
    assert "log" in shown[0][1].lower()


def test_read_only_warning_drops_the_log_clause_when_the_log_lives_elsewhere(
    monkeypatch, tmp_path
):
    """An absolute log_file outside the config folder keeps working when that
    folder is read-only. Claiming logging is dead sends the user looking for a
    problem that is not there."""
    config_dir = tmp_path / "cfg"
    config_dir.mkdir()
    log_dir = tmp_path / "logs"
    log_dir.mkdir()

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("main.directory_is_writable", lambda path: False)
    monkeypatch.setattr("main.QApplication", FakeApp)
    monkeypatch.setattr("main.MainWindow", FakeWindow)
    shown = capture_message_boxes(monkeypatch)

    config_path = write_config(config_dir, str(log_dir / "app.log"))

    assert main(["--config", str(config_path)]) == 0
    assert shown[0][0] == "Read-only Folder"
    # The config warning still stands; only the claim about the log is dropped.
    assert str(config_dir) in shown[0][1]
    assert "log" not in shown[0][1].lower()


@pytest.mark.skipif(sys.platform != "win32", reason="named mutexes are a Windows mechanism")
def test_two_different_configs_are_two_different_instances(tmp_path):
    """--config exists precisely to drive a different set of services. Two
    instances on two configs are not duplicates of one another: they poll
    different services and write different files, so one must not lock out the
    other."""
    from main import acquire_single_instance, release_single_instance

    try:
        assert acquire_single_instance(str(tmp_path / "a.json")) is True
        assert acquire_single_instance(str(tmp_path / "b.json")) is True
    finally:
        release_single_instance()


@pytest.mark.skipif(sys.platform != "win32", reason="named mutexes are a Windows mechanism")
def test_the_same_config_spelled_two_ways_is_one_instance(tmp_path):
    """The lock is on the file, not on the spelling. A relative path, a
    different case and a detour through .. all name the same config, and all
    have to land on the same mutex."""
    from main import acquire_single_instance, release_single_instance

    absolute = str(tmp_path / "config.json")
    roundabout = str(tmp_path / "sub" / ".." / "CONFIG.json")
    try:
        assert acquire_single_instance(absolute) is True
        assert acquire_single_instance(roundabout) is False
    finally:
        release_single_instance()
