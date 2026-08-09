import argparse
import logging
import sys
from typing import List, Optional

from PySide6.QtWidgets import QApplication

from config import load_config
from controller import ServiceController
from logger import setup_logging
from service_manager import WindowsServiceBackend
from ui.main_window import MainWindow


def is_admin() -> bool:
    import ctypes
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def relaunch_as_admin() -> None:
    import ctypes
    params = " ".join(f'"{a}"' for a in sys.argv[1:])
    ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, f'"{sys.argv[0]}" {params}', None, 1)


def parse_args(argv: List[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Windows Services Control")
    parser.add_argument("--config", default="config.json")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    args = parse_args(argv)

    if sys.platform == "win32" and not is_admin():
        relaunch_as_admin()
        return 0

    app_config = load_config(args.config)
    log_emitter = setup_logging(app_config.log_file)
    logger = logging.getLogger("service_control")
    backend = WindowsServiceBackend()
    controller = ServiceController(backend, app_config.kill_timeout_seconds, logger)

    app = QApplication(sys.argv)
    window = MainWindow(app_config, controller, log_emitter)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
