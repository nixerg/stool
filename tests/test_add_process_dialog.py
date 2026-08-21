import os

import pytest

QT_AVAILABLE = True
try:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPainter, QPixmap
    from PySide6.QtWidgets import (
        QApplication,
        QDialog,
        QHeaderView,
        QStyle,
        QStyleOptionViewItem,
    )
except Exception:
    QT_AVAILABLE = False

from process_manager import ProcessInfo, normalized_path


@pytest.fixture(autouse=True)
def _qapp():
    if not QT_AVAILABLE:
        pytest.skip("PySide6 not importable in this environment")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    yield app


_NAME_COL, _PID_COL, _PATH_COL, _DISMISS_COL = 0, 1, 2, 3

WORKER = "C:\\Sim\\bin\\worker.exe"
TRACER = "C:\\Sim\\bin\\tracer.exe"


class StubController:
    def __init__(self, processes=None, error=None):
        self.running = processes if processes is not None else [
            ProcessInfo(pid=4812, name="worker.exe", path=WORKER, create_time=1.0),
            ProcessInfo(pid=5104, name="worker.exe", path=WORKER, create_time=2.0),
            ProcessInfo(pid=900, name="tracer.exe", path=TRACER, create_time=3.0),
        ]
        self.error = error
        self.list_calls = 0

    def list_running_processes(self):
        self.list_calls += 1
        if self.error is not None:
            raise self.error
        return list(self.running)


def make_dialog(qtbot, controller=None, existing_paths=(), refresh_seconds=0):
    from ui.add_process_dialog import AddProcessDialog

    controller = controller or StubController()
    dialog = AddProcessDialog(controller, set(existing_paths), refresh_seconds)
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: controller.list_calls >= 1, timeout=2000)
    return dialog


def wait_for_rows(qtbot, dialog, count):
    qtbot.waitUntil(lambda: dialog.table.rowCount() == count, timeout=2000)


def test_lists_one_row_per_running_process(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)

    assert dialog.table.rowCount() == 3
    assert dialog.table.item(0, _PID_COL).text() == "4812"


def test_filter_narrows_by_name_and_path(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)

    dialog.filter_edit.setText("tracer")

    assert dialog.table.rowCount() == 1
    assert dialog.table.item(0, _NAME_COL).text() == "tracer.exe"


def test_add_selected_adds_the_source_not_the_instance(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)

    dialog.table.selectRow(0)
    dialog._on_add_clicked()

    assert [p.path for p in dialog.processes_to_add] == [WORKER]
    assert dialog.processes_to_add[0].display_name == "worker.exe"
    assert dialog.result() == QDialog.DialogCode.Accepted


def test_add_all_deduplicates_by_source(qtbot):
    """Rows are instances, but the thing being added is a source: two worker.exe
    rows must add one entry, not two."""
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)

    dialog._on_add_all_clicked()

    assert sorted(p.path for p in dialog.processes_to_add) == sorted([TRACER, WORKER])


def test_already_tracked_source_is_not_addable(qtbot):
    dialog = make_dialog(qtbot, existing_paths={normalized_path(WORKER)})
    wait_for_rows(qtbot, dialog, 3)

    dialog._on_add_all_clicked()

    assert [p.path for p in dialog.processes_to_add] == [TRACER]


def test_unreadable_path_is_listed_but_not_addable(qtbot):
    controller = StubController(processes=[
        ProcessInfo(pid=4, name="System", path="", create_time=0.0),
        ProcessInfo(pid=900, name="tracer.exe", path=TRACER, create_time=3.0),
    ])
    dialog = make_dialog(qtbot, controller=controller)
    wait_for_rows(qtbot, dialog, 2)

    assert dialog.table.rowCount() == 2
    dialog._on_add_all_clicked()
    assert [p.path for p in dialog.processes_to_add] == [TRACER]


def test_dismiss_hides_a_row(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)

    dialog._on_dismiss_clicked(4812)

    assert dialog.table.rowCount() == 2


def test_load_failure_is_shown_in_the_status_label(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)

    # Simulating a failure the stub controller cannot itself produce mid-test
    # (it always succeeds once constructed with error=None), so this is the one
    # place _on_processes_loaded is still driven directly.
    dialog._on_processes_loaded(RuntimeError("psutil exploded"))

    assert "psutil exploded" in dialog.status_label.text()


def test_process_with_neither_name_nor_path_is_not_listed(qtbot):
    """Windows keeps protected processes psutil can read nothing about. A row
    showing a bare PID between two blank cells answers no question -- unlike the
    named-but-unreadable System row below it, which at least says "yes, it is
    there, and no, you cannot track it"."""
    controller = StubController(processes=[
        ProcessInfo(pid=236, name="", path="", create_time=0.0),
        ProcessInfo(pid=4, name="System", path="", create_time=0.0),
        ProcessInfo(pid=900, name="tracer.exe", path=TRACER, create_time=3.0),
    ])
    dialog = make_dialog(qtbot, controller=controller)
    wait_for_rows(qtbot, dialog, 2)

    assert [dialog.table.item(row, _PID_COL).text() for row in range(2)] == ["4", "900"]


def test_pid_column_is_right_aligned(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)

    assert int(dialog.table.item(0, _PID_COL).textAlignment()) == int(
        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
    )
    # Pinned so that aligning every column right would fail rather than pass: the
    # number is the only field where the digits should line up.
    assert not int(dialog.table.item(0, _NAME_COL).textAlignment()) & int(
        Qt.AlignmentFlag.AlignRight
    )


def test_path_cell_carries_the_full_path_as_a_tooltip(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)

    assert dialog.table.item(0, _PATH_COL).toolTip() == WORKER


def test_an_untrackable_row_keeps_both_the_path_and_the_reason(qtbot):
    """The path tooltip and the "why is this greyed out" tooltip land on the same
    cell, so neither may evict the other."""
    dialog = make_dialog(qtbot, existing_paths={normalized_path(WORKER)})
    wait_for_rows(qtbot, dialog, 3)

    tooltip = dialog.table.item(0, _PATH_COL).toolTip()

    assert WORKER in tooltip
    assert "Already in the process list" in tooltip


def test_name_column_does_not_starve_the_path_column(qtbot):
    """Name used to size to its contents, so a single long process name could
    squeeze Path down to "C:..." however wide the dialog was."""
    controller = StubController(processes=[
        ProcessInfo(
            pid=1,
            name="an-unreasonably-long-process-name-indeed.exe",
            path=WORKER,
            create_time=0.0,
        ),
    ])
    dialog = make_dialog(qtbot, controller=controller)
    wait_for_rows(qtbot, dialog, 1)

    header = dialog.table.horizontalHeader()

    assert header.sectionResizeMode(_NAME_COL) == QHeaderView.ResizeMode.Interactive
    assert header.sectionSize(_PATH_COL) > header.sectionSize(_NAME_COL)


def test_the_clicked_cell_is_painted_without_a_focus_rectangle(qtbot):
    """Selecting a row already paints the whole row. The native styles outline the
    one cell that was clicked on top of that, which reads as a second selection
    nested inside the first."""
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)

    option = QStyleOptionViewItem()
    option.state |= QStyle.StateFlag.State_HasFocus
    pixmap = QPixmap(120, 24)
    painter = QPainter(pixmap)
    try:
        dialog.table.itemDelegate().paint(
            painter, option, dialog.table.model().index(0, _NAME_COL)
        )
    finally:
        painter.end()

    assert not (option.state & QStyle.StateFlag.State_HasFocus)


def test_the_dialog_opens_with_the_focus_on_close(qtbot):
    """Close is the only button here that cannot change the list, so it is the
    safe place for a stray Enter to land."""
    dialog = make_dialog(qtbot)
    dialog.show()
    qtbot.waitExposed(dialog)

    assert dialog.focusWidget() is dialog.close_button


def test_refreshing_does_not_bounce_the_focus_to_close(qtbot):
    """Clicking Refresh focuses it, and Qt moves focus off any widget it disables
    -- so disabling the button for the duration of the scan handed the focus
    straight to Close."""
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)
    dialog.show()
    qtbot.waitExposed(dialog)
    dialog.refresh_button.setFocus()

    dialog.refresh_button.click()

    assert dialog.focusWidget() is dialog.refresh_button


def test_the_path_column_elides_rather_than_wrapping(qtbot):
    dialog = make_dialog(qtbot)

    assert dialog.table.wordWrap() is False
