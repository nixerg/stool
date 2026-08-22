import logging
import sys
from logging.handlers import RotatingFileHandler

from PySide6.QtCore import QObject, Signal

# One megabyte holds months of ordinary use while bounding what a runaway error
# loop can write; three backups keep roughly a week of history before the
# oldest rolls off.
_LOG_MAX_BYTES = 1024 * 1024
_LOG_BACKUP_COUNT = 3


class QtLogEmitter(QObject):
    log_emitted = Signal(str)


class _QtLogHandler(logging.Handler):
    def __init__(self, emitter: QtLogEmitter):
        super().__init__()
        self._emitter = emitter

    def emit(self, record: logging.LogRecord) -> None:
        msg = self.format(record)
        self._emitter.log_emitted.emit(msg)


def setup_logging(log_file: str) -> QtLogEmitter:
    logger = logging.getLogger("service_control")
    logger.setLevel(logging.INFO)
    # Closed before being dropped: this runs more than once across a test
    # session, and an unclosed handle on the replaced file would keep it locked
    # on Windows.
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    formatter = logging.Formatter("%(asctime)s  %(message)s", datefmt="%H:%M:%S")

    try:
        file_handler = RotatingFileHandler(
            log_file,
            maxBytes=_LOG_MAX_BYTES,
            backupCount=_LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    except OSError as exc:
        # An unopenable log file -- a read-only folder, or the file locked by
        # another instance -- must not take the app down at startup; the caller
        # warns about the folder separately. Logging continues to the UI view
        # alone, which is where the user actually is. A GUI run has no console,
        # but stderr is where a source run or a packaged debug build looks.
        print(f"Could not open log file {log_file}: {exc}", file=sys.stderr)

    emitter = QtLogEmitter()
    qt_handler = _QtLogHandler(emitter)
    qt_handler.setFormatter(formatter)
    logger.addHandler(qt_handler)

    return emitter
