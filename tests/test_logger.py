import logging
import os

import pytest

QT_AVAILABLE = True
try:
    from PySide6.QtWidgets import QApplication
except Exception:
    QT_AVAILABLE = False

from logger import setup_logging


@pytest.fixture(autouse=True)
def _qapp():
    if not QT_AVAILABLE:
        pytest.skip("PySide6 not importable in this environment")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(autouse=True)
def _clean_logger():
    yield
    logger = logging.getLogger("service_control")
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()


def test_setup_logging_writes_to_file(tmp_path):
    log_file = str(tmp_path / "app.log")
    setup_logging(log_file)

    logging.getLogger("service_control").info("hello world")

    with open(log_file) as f:
        content = f.read()
    assert "hello world" in content


def test_setup_logging_emits_qt_signal(tmp_path):
    log_file = str(tmp_path / "app.log")
    emitter = setup_logging(log_file)

    received = []
    emitter.log_emitted.connect(received.append)

    logging.getLogger("service_control").info("signal test")

    assert len(received) == 1
    assert "signal test" in received[0]


def test_setup_logging_includes_timestamp(tmp_path):
    log_file = str(tmp_path / "app.log")
    emitter = setup_logging(log_file)

    received = []
    emitter.log_emitted.connect(received.append)
    logging.getLogger("service_control").info("timestamped")

    # HH:MM:SS format somewhere in the line, before the message
    import re
    assert re.search(r"\d{2}:\d{2}:\d{2}", received[0])


def test_setup_logging_rotates_the_file(tmp_path, monkeypatch):
    """The log file is bounded: once the current file passes the size limit the
    previous one rolls to .1, so a session cannot grow it without end."""
    import logger as logger_module

    monkeypatch.setattr(logger_module, "_LOG_MAX_BYTES", 300)
    log_file = str(tmp_path / "app.log")
    setup_logging(log_file)
    log = logging.getLogger("service_control")
    for i in range(60):
        log.info("line %02d %s", i, "x" * 20)
    for handler in list(log.handlers):
        handler.flush()

    assert os.path.exists(log_file + ".1")
    with open(log_file) as f:
        assert "line 59" in f.read()


def test_setup_logging_survives_an_unopenable_log_file(tmp_path, monkeypatch):
    """A read-only folder or a file locked by another instance must not take the
    app down before it opens; logging carries on to the UI view alone."""
    import logger as logger_module

    def denied(*args, **kwargs):
        raise PermissionError("read-only folder")

    monkeypatch.setattr(logger_module, "RotatingFileHandler", denied)

    emitter = setup_logging(str(tmp_path / "app.log"))

    received = []
    emitter.log_emitted.connect(received.append)
    logging.getLogger("service_control").info("still seen")
    assert len(received) == 1
    assert "still seen" in received[0]
