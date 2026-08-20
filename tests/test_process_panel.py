import os

import pytest

QT_AVAILABLE = True
try:
    from PySide6.QtWidgets import QApplication, QLabel, QPushButton
except Exception:
    QT_AVAILABLE = False

from config import ProcessConfig
from process_manager import ProcessInfo, normalized_path


@pytest.fixture(autouse=True)
def _qapp():
    if not QT_AVAILABLE:
        pytest.skip("PySide6 not importable in this environment")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    yield app


_NAME_COL, _PID_COL, _STATUS_COL, _REMOVE_COL = 0, 1, 2, 3

WORKER = "C:\\Sim\\bin\\worker.exe"
TRACER = "C:\\Sim\\bin\\tracer.exe"
WORKER_KEY = normalized_path(WORKER)
TRACER_KEY = normalized_path(TRACER)


class StubController:
    def __init__(self):
        self.killed = []

    def kill(self, pid, label):
        from controller import ActionResult

        self.killed.append((pid, label))
        return ActionResult(label, "kill", True, f"killed PID {pid}")

    def list_running_processes(self):
        return []


def instance(pid, path=WORKER, create_time=0.0):
    return ProcessInfo(
        pid=pid, name=os.path.basename(path), path=path, create_time=create_time
    )


def make_panel(tmp_path, processes=None):
    from ui.process_panel import ProcessPanel

    if processes is None:
        processes = [ProcessConfig(path=WORKER, display_name="Sim Worker")]
    panel = ProcessPanel(
        StubController(), list(processes), str(tmp_path / "config.json"), 0
    )
    # RULING R5: isVisible() is False for any widget whose window was never
    # shown, and the trash-button tests below assert on it. Showing the panel
    # is free under the offscreen platform.
    panel.show()
    return panel


def row_texts(panel, row):
    pid_widget = panel.table.cellWidget(row, _PID_COL)
    return (
        panel.table.item(row, _NAME_COL).text(),
        pid_widget.findChild(QLabel, "pid_label").text(),
        panel.table.item(row, _STATUS_COL).text(),
    )


def trash_visible(panel, row):
    widget = panel.table.cellWidget(row, _REMOVE_COL)
    return widget.findChild(QPushButton, "remove_button").isVisible()


def test_a_tracked_source_with_nothing_running_shows_one_placeholder(tmp_path):
    panel = make_panel(tmp_path)

    panel.apply_poll({WORKER_KEY: []})

    assert panel.table.rowCount() == 1
    assert row_texts(panel, 0) == ("Sim Worker", "—", "Not exist")


def test_one_instance_shows_one_row(tmp_path):
    panel = make_panel(tmp_path)

    panel.apply_poll({WORKER_KEY: [instance(4812)]})

    assert panel.table.rowCount() == 1
    assert row_texts(panel, 0) == ("Sim Worker", "4812", "Running")


def test_second_instance_appends_a_row_with_a_blank_name(tmp_path):
    panel = make_panel(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0)]})

    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})

    assert panel.table.rowCount() == 2
    assert row_texts(panel, 0) == ("Sim Worker", "4812", "Running")
    assert row_texts(panel, 1) == ("", "5104", "Running")


def test_only_the_first_row_of_a_group_carries_the_trash_button(tmp_path):
    panel = make_panel(tmp_path)

    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})

    assert trash_visible(panel, 0) is True
    assert trash_visible(panel, 1) is False


def test_one_of_two_exiting_removes_only_that_row(tmp_path):
    panel = make_panel(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})
    kept = panel.table.cellWidget(0, _PID_COL)

    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0)]})

    assert panel.table.rowCount() == 1
    assert row_texts(panel, 0) == ("Sim Worker", "4812", "Running")
    # The surviving row keeps its widgets: rebuilding every row every tick would
    # destroy the cell widget under the pointer.
    assert panel.table.cellWidget(0, _PID_COL) is kept


def test_the_last_instance_exiting_leaves_the_row_as_a_placeholder(tmp_path):
    panel = make_panel(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812)]})

    panel.apply_poll({WORKER_KEY: []})

    assert panel.table.rowCount() == 1
    assert row_texts(panel, 0) == ("Sim Worker", "—", "Not exist")


def test_a_process_starting_reuses_the_placeholder_row(tmp_path):
    panel = make_panel(tmp_path)
    panel.apply_poll({WORKER_KEY: []})

    panel.apply_poll({WORKER_KEY: [instance(4812)]})

    assert panel.table.rowCount() == 1
    assert row_texts(panel, 0) == ("Sim Worker", "4812", "Running")


def test_the_oldest_exiting_hands_the_name_and_trash_to_the_next_row(tmp_path):
    panel = make_panel(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})

    panel.apply_poll({WORKER_KEY: [instance(5104, create_time=2.0)]})

    assert panel.table.rowCount() == 1
    assert row_texts(panel, 0) == ("Sim Worker", "5104", "Running")
    assert trash_visible(panel, 0) is True


def test_two_sources_are_grouped_in_config_order(tmp_path):
    panel = make_panel(tmp_path, processes=[
        ProcessConfig(path=WORKER, display_name="Sim Worker"),
        ProcessConfig(path=TRACER, display_name="Tracer"),
    ])

    panel.apply_poll({
        WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)],
        TRACER_KEY: [instance(900, path=TRACER, create_time=3.0)],
    })

    assert [row_texts(panel, r)[0] for r in range(3)] == ["Sim Worker", "", "Tracer"]
    assert [row_texts(panel, r)[1] for r in range(3)] == ["4812", "5104", "900"]


def test_instances_are_ordered_by_create_time_not_pid(tmp_path):
    """A restarted process can be handed a lower PID than one already running.
    Ordering by PID would shuffle a row that did not change."""
    panel = make_panel(tmp_path)

    panel.apply_poll({WORKER_KEY: [instance(9000, create_time=1.0), instance(120, create_time=2.0)]})

    assert [row_texts(panel, r)[1] for r in range(2)] == ["9000", "120"]


def test_kill_button_is_disabled_on_a_placeholder(tmp_path):
    panel = make_panel(tmp_path)

    panel.apply_poll({WORKER_KEY: []})

    pid_widget = panel.table.cellWidget(0, _PID_COL)
    assert pid_widget.findChild(QPushButton, "kill_button").isEnabled() is False


def test_tracked_returns_the_config_list(tmp_path):
    panel = make_panel(tmp_path)

    assert [p.path for p in panel.tracked()] == [WORKER]
