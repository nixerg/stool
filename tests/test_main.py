import os
import sys
import types

import pytest

from main import is_admin, parse_args, main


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

    config_path = tmp_path / "config.json"
    config_path.write_text(
        '{"kill_timeout_seconds": 30, "poll_interval_seconds": 2, '
        '"log_file": "%s", "services": [{"name": "Spooler"}]}' % str(tmp_path / "app.log")
    )

    built = {}

    class FakeApp:
        def __init__(self, argv):
            pass

        def exec(self):
            return 0

    class FakeWindow:
        def __init__(self, app_config, controller, log_emitter):
            built["app_config"] = app_config

        def show(self):
            pass

    monkeypatch.setattr("main.QApplication", FakeApp)
    monkeypatch.setattr("main.MainWindow", FakeWindow)

    exit_code = main(["--config", str(config_path)])

    assert exit_code == 0
    assert built["app_config"].services[0].name == "Spooler"
