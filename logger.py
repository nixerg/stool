import logging

from PySide6.QtCore import QObject, Signal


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
    logger.handlers.clear()

    formatter = logging.Formatter("%(asctime)s  %(message)s", datefmt="%H:%M:%S")

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    emitter = QtLogEmitter()
    qt_handler = _QtLogHandler(emitter)
    qt_handler.setFormatter(formatter)
    logger.addHandler(qt_handler)

    return emitter
