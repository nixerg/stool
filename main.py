import argparse
import logging
import os
import sys
from typing import List, Optional

from PySide6.QtWidgets import QApplication, QMessageBox

from config import ConfigError, load_config
from controller import ServiceController
from logger import setup_logging
from service_manager import WindowsServiceBackend
from ui.main_window import MainWindow

# ShellExecuteW returns a value <= 32 to indicate failure (e.g. SE_ERR_ACCESSDENIED
# == 5 when the user cancels the UAC prompt).
_SHELL_EXECUTE_MAX_ERROR = 32


def is_admin() -> bool:
    import ctypes
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def relaunch_as_admin() -> int:
    """Relaunch this script elevated. Returns the raw ShellExecuteW result
    (<= 32 means the relaunch failed)."""
    import ctypes
    # Resolve to an absolute path and pass an explicit working directory: the
    # elevated process does not reliably inherit this process's CWD.
    script_path = os.path.abspath(sys.argv[0])
    working_dir = os.path.dirname(script_path)
    params = " ".join(f'"{a}"' for a in sys.argv[1:])
    return ctypes.windll.shell32.ShellExecuteW(
        None, "runas", sys.executable, f'"{script_path}" {params}', working_dir, 1
    )


def parse_args(argv: List[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Windows Services Control")
    parser.add_argument("--config", default="config.json")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    args = parse_args(argv)

    if sys.platform == "win32" and not is_admin():
        result = relaunch_as_admin()
        if result <= _SHELL_EXECUTE_MAX_ERROR:
            return 1
        return 0

    # Built before loading config so a config failure can be reported in a dialog
    # rather than as an invisible traceback in a console that may not exist.
    app = QApplication(sys.argv)

    try:
        app_config = load_config(args.config)
    except ConfigError as exc:
        QMessageBox.critical(None, "Configuration Error", str(exc))
        return 1

    # A relative log_file is resolved against the config file's directory, not the
    # process CWD, so the log lands next to the config that named it.
    config_dir = os.path.dirname(os.path.abspath(args.config))
    log_path = app_config.log_file
    if not os.path.isabs(log_path):
        log_path = os.path.join(config_dir, log_path)

    log_emitter = setup_logging(log_path)
    logger = logging.getLogger("service_control")
    backend = WindowsServiceBackend()
    controller = ServiceController(backend, app_config.kill_timeout_seconds, logger)

    window = MainWindow(app_config, controller, log_emitter, args.config)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
