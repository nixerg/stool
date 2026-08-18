import json
import sys
import types

from main import is_admin, parse_args, main


def write_config(tmp_path, log_file):
    # Built with json.dumps, not string interpolation: on Windows a real path is
    # full of backslashes, which are invalid JSON escapes.
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({
        "kill_timeout_seconds": 30,
        "poll_interval_seconds": 2,
        "log_file": log_file,
        "services": [{"name": "Spooler"}],
    }))
    return config_path


def test_parse_args_default_config_path():
    args = parse_args([])
    assert args.config == "config.json"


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
        def __init__(self, app_config, controller, log_emitter, config_path):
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
        def __init__(self, app_config, controller, log_emitter, config_path):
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
    def __init__(self, app_config, controller, log_emitter, config_path):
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

    exit_code = main([])

    assert exit_code != 0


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

import os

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


def test_parse_args_uses_the_frozen_default(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    exe = tmp_path / "ServiceControl.exe"
    monkeypatch.setattr(sys, "executable", str(exe))

    assert parse_args([]).config == str(tmp_path / "config.json")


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
