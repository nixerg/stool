import argparse
import hashlib
import logging
import os
import sys

from PySide6.QtWidgets import QApplication, QMessageBox

from config import ConfigError, create_default_config, directory_is_writable, load_config
from controller import ServiceController
from logger import setup_logging
from process_controller import ProcessController
from process_manager import PsutilProcessBackend
from service_manager import WindowsServiceBackend
from ui.main_window import MainWindow

# ShellExecuteW returns a value <= 32 to indicate failure (e.g. SE_ERR_ACCESSDENIED
# == 5 when the user cancels the UAC prompt).
_SHELL_EXECUTE_MAX_ERROR = 32
# ...but for the "runas" verb a declined elevation prompt is reported as
# ERROR_CANCELLED instead, which is above that threshold and must not be read
# as the instance handle of a successful launch.
_ERROR_CANCELLED = 1223

# The named mutex a second instance of the app finds and refuses to start
# behind. The Local\ prefix scopes the name to this login session: another
# user's instance is theirs, not a duplicate of this one.
_SINGLE_INSTANCE_MUTEX_PREFIX = r"Local\ServiceControlSingleInstance"
_ERROR_ALREADY_EXISTS = 183
_mutex_handles: list = []


def _mutex_name_for(config_path: str) -> str:
    """The lock is on the config file, not on the session.

    --config exists to drive a different set of services, so two instances on
    two configs are two different apps as far as this one is concerned: they
    poll different services and write different files. A path cannot go into a
    mutex name as-is -- backslash is the object namespace separator -- so it
    goes in as a digest of its normalized form, which also makes a relative
    path, a different case and a detour through .. all name one lock."""
    key = os.path.normcase(os.path.abspath(config_path))
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
    return f"{_SINGLE_INSTANCE_MUTEX_PREFIX}-{digest}"


def acquire_single_instance(config_path: str) -> bool:
    """True when this is the only running instance driving `config_path`.

    The mutex is held for the process's lifetime and Windows reclaims it when
    the process exits -- even a crashed one -- so a stale lock cannot outlive
    its owner. Called only by the process that actually runs the UI: the
    non-admin parent of an elevated relaunch has already exited by then, so it
    can never hold the lock against its own child."""
    if sys.platform != "win32":
        return True
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.CreateMutexW(None, False, _mutex_name_for(config_path))
    if not handle:
        # The mutex could not be created at all -- rare, and a guard must not
        # keep the app from starting. Failing open.
        return True
    if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        # Someone else owns it. The handle opened here must be closed rather
        # than kept: a held reference keeps the mutex object alive, and every
        # later acquire would then find it taken long after the owner left.
        kernel32.CloseHandle(handle)
        return False
    _mutex_handles.append(handle)
    return True


def release_single_instance() -> None:
    """Let go of every mutex held. Only tests need this -- a real process holds
    one lock until it exits -- but tests acquire several, so this drops them
    all."""
    if not _mutex_handles:
        return
    import ctypes

    while _mutex_handles:
        ctypes.windll.kernel32.CloseHandle(_mutex_handles.pop())


def _relaunch_succeeded(result: int) -> bool:
    return _SHELL_EXECUTE_MAX_ERROR < result != _ERROR_CANCELLED


def _report_relaunch_failure(result: int) -> None:
    """Say why nothing opened, then leave.

    This runs before any QApplication exists -- the app is only built once
    elevated -- so there is no QMessageBox to call and no console for a
    traceback to land in; MessageBoxW works without either."""
    import ctypes

    if result == _ERROR_CANCELLED:
        detail = "Administrator permission was not granted."
    else:
        detail = f"Windows refused to start the app (error {result})."
    ctypes.windll.user32.MessageBoxW(
        None,
        f"{detail}\n\n"
        "Windows Services Control needs administrator rights to control services.",
        "Windows Services Control",
        0x00000010,  # MB_ICONERROR
    )


def is_admin() -> bool:
    import ctypes
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def is_frozen() -> bool:
    """True when running from a PyInstaller-built exe rather than from source."""
    return getattr(sys, "frozen", False)


def default_config_path() -> str:
    """Where to look for config.json when --config is not given.

    From source that is the process CWD, as before. From a packaged exe it is the
    directory holding the exe: the app is launched from a shortcut or a Start menu
    entry whose working directory has nothing to do with where it was installed."""
    if is_frozen():
        return os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "config.json")
    return "config.json"


def relaunch_as_admin(config_path: str | None = None) -> int:
    """Relaunch this app elevated. Returns the raw ShellExecuteW result
    (<= 32 means the relaunch failed)."""
    import ctypes

    params = " ".join(f'"{a}"' for a in sys.argv[1:])
    if config_path is not None and "--config" not in sys.argv[1:]:
        # The child is given an explicit working directory below, so leaving it to
        # re-derive the relative default would resolve against that rather than
        # against this process's CWD -- the elevated run would then read, and write
        # back, a different file than the one this run was pointed at.
        resolved = os.path.abspath(config_path)
        params = f'{params} "--config" "{resolved}"'.strip()
    if is_frozen():
        # sys.executable is the app itself here, so there is no script to pass —
        # handing it sys.argv[0] would make the relaunched exe read its own path
        # as a positional argument.
        target = os.path.abspath(sys.executable)
        arguments = params
    else:
        target = sys.executable
        script_path = os.path.abspath(sys.argv[0])
        arguments = f'"{script_path}" {params}'

    # Pass an explicit working directory: the elevated process does not reliably
    # inherit this process's CWD.
    working_dir = os.path.dirname(os.path.abspath(sys.argv[0]))
    return ctypes.windll.shell32.ShellExecuteW(
        None, "runas", target, arguments, working_dir, 1
    )


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Windows Services Control")
    # No default filled in here: main has to tell an explicit --config from the
    # absence of one, because only an unnamed path is created when it is missing.
    parser.add_argument("--config", default=None)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    args = parse_args(argv)
    config_was_named = args.config is not None
    config_path = args.config if config_was_named else default_config_path()

    if sys.platform == "win32" and not is_admin():
        result = relaunch_as_admin(config_path)
        if not _relaunch_succeeded(result):
            # A declined prompt or a refused relaunch otherwise closes the app
            # with nothing on screen and no console to explain it.
            _report_relaunch_failure(result)
            return 1
        return 0

    # Built before loading config so a config failure can be reported in a dialog
    # rather than as an invisible traceback in a console that may not exist.
    app = QApplication(sys.argv)

    # Before the config is read: a second launch should be told "already
    # running" rather than first being told its config is broken.
    if not acquire_single_instance(config_path):
        QMessageBox.warning(
            None,
            "Already Running",
            "Windows Services Control is already running in this session on "
            f"this configuration:\n\n{os.path.abspath(config_path)}\n\n"
            "Two instances would poll the same services twice and fight over "
            "the same file. A different --config opens in its own window.",
        )
        return 0

    try:
        # Nothing to read from is not a reason to refuse to open: write a
        # starting point and come up with an empty list. Only for the default
        # path -- an explicit --config names a particular file, and quietly
        # creating it would turn a typo into a fresh empty config.
        if not config_was_named and not os.path.exists(config_path):
            create_default_config(config_path)
        app_config = load_config(config_path)
    except ConfigError as exc:
        QMessageBox.critical(None, "Configuration Error", str(exc))
        return 1

    # A relative log_file is resolved against the config file's directory, not the
    # process CWD, so the log lands next to the config that named it.
    config_dir = os.path.dirname(os.path.abspath(config_path))
    log_path = app_config.log_file
    if not os.path.isabs(log_path):
        log_path = os.path.join(config_dir, log_path)

    # Every add, removal, rename and layout change is written back next to this
    # file, and the log lands there too. A read-only home -- an exe left in a
    # read-only folder or on a share -- must be named before the user wonders
    # why nothing survives a restart, but it is not a reason to refuse to open:
    # controlling the services still works.
    if not directory_is_writable(config_dir):
        message = (
            f"The folder holding the configuration is not writable:\n\n"
            f"{config_dir}\n\n"
            "Services can still be controlled, but changes made here will last "
            "only for this session"
        )
        # Only the default, relative log_file lands in this folder. An absolute
        # log_file pointing somewhere else goes on working, and saying otherwise
        # sends the user hunting a problem that is not there.
        log_dir = os.path.dirname(os.path.abspath(log_path))
        if os.path.normcase(log_dir) == os.path.normcase(config_dir):
            message += ", and nothing will be written to the log."
        else:
            message += "."
        QMessageBox.warning(None, "Read-only Folder", message)

    log_emitter = setup_logging(log_path)
    logger = logging.getLogger("service_control")
    backend = WindowsServiceBackend()
    controller = ServiceController(
        backend,
        app_config.kill_timeout_seconds,
        logger,
        start_timeout=app_config.start_timeout_seconds,
    )

    process_controller = ProcessController(PsutilProcessBackend(), logger)

    window = MainWindow(
        app_config, controller, log_emitter, config_path, process_controller
    )
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
