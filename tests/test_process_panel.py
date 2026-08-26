import json
import os

import pytest

QT_AVAILABLE = True
try:
    from PySide6.QtCore import QCoreApplication, QEvent, Qt
    from PySide6.QtWidgets import QApplication, QLabel, QMessageBox, QPushButton
except Exception:
    QT_AVAILABLE = False

from config import ProcessConfig, load_config
from process_manager import ProcessInfo, normalized_path


@pytest.fixture(autouse=True)
def _qapp():
    if not QT_AVAILABLE:
        pytest.skip("PySide6 not importable in this environment")
    app = QApplication.instance() or QApplication([])
    yield app


# The panels the factories below built, so the fixture can take them down
# through Qt at the end of the test instead of leaving them to Python.
_PANELS = []


@pytest.fixture(autouse=True)
def _dispose_panels(_qapp):
    """Close this test's panels and deliver the deletes they have queued, while
    the panels are still alive to receive them.

    Removing a table row does not destroy the row's cell widgets. Qt posts a
    deferred delete for each one, and the event waits in the queue until an
    event loop runs -- which nothing in this file does. The events therefore
    outlive the test, and the panel that owns their targets is collected by
    Python at whatever later moment the interpreter picks. That moment turned
    out to be inside a *later* test's event loop, and delivering the queued
    deletes after the panel had gone read freed memory: running this file before
    test_main_window.py killed the interpreter with an access violation in the
    first test that waited on a signal.

    Draining the queue here leaves nothing behind to deliver. Every other widget
    in the suite gets the same treatment from qtbot.addWidget, which closes and
    deletes what it was given; the panels are built by plain helpers rather than
    handed to qtbot, so they get it here."""
    yield
    for panel in _PANELS:
        panel.close()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    _PANELS.clear()


_NAME_COL, _PID_COL, _STATUS_COL, _ACTIONS_COL, _REMOVE_COL = 0, 1, 2, 3, 4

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
    _PANELS.append(panel)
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


def reveal_visible(panel, row):
    widget = panel.table.cellWidget(row, _ACTIONS_COL)
    return widget.findChild(QPushButton, "reveal_button").isVisible()


def toggle_visible(panel, row):
    return panel.group_count_visible(row)


def click_toggle(panel, row=0):
    """Fold or unfold a source's group by clicking its instance count the way a
    mouse would -- one press and release inside the count's zone on the
    viewport -- so the tests go through the panel's real input path rather than
    poking `_expanded`."""
    from PySide6.QtTest import QTest

    QTest.mouseClick(
        panel.table.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        panel.group_count_rect(row).center(),
    )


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


def test_a_multi_instance_source_collapses_to_its_oldest_row_by_default(tmp_path):
    """Collapsed is the resting state: a program that runs copies of itself by
    design would otherwise flood the table, so until the user unfolds a source
    only its oldest instance -- the one shown first anyway -- gets a row."""
    panel = make_panel(tmp_path)

    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})

    assert panel.table.rowCount() == 1
    assert row_texts(panel, 0) == ("Sim Worker", "4812", "Running")


def test_expand_reveals_all_instances_and_collapse_returns_to_the_oldest(tmp_path):
    panel = make_panel(tmp_path)
    panel.apply_poll({
        WORKER_KEY: [
            instance(4812, create_time=1.0),
            instance(5104, create_time=2.0),
            instance(3333, create_time=3.0),
        ]
    })

    click_toggle(panel)

    # Oldest first even though 3333 sorts before them by PID: order comes from
    # start time, so a restarted process does not shuffle the rows.
    assert panel.table.rowCount() == 3
    assert [row_texts(panel, r)[1] for r in range(3)] == ["4812", "5104", "3333"]
    # Only the group's main row carries the name; continuation rows stay blank.
    assert [row_texts(panel, r)[0] for r in range(3)] == ["Sim Worker", "", ""]

    click_toggle(panel)

    assert panel.table.rowCount() == 1
    assert row_texts(panel, 0) == ("Sim Worker", "4812", "Running")


def test_an_instance_starting_while_expanded_appends_a_blank_named_row(tmp_path):
    """A group already unfolded grows through the ordinary diff: the newcomer
    lands at the end of the group -- start time order -- unnamed, like every row
    below the main one."""
    panel = make_panel(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})
    click_toggle(panel)

    panel.apply_poll({
        WORKER_KEY: [
            instance(4812, create_time=1.0),
            instance(5104, create_time=2.0),
            instance(6000, create_time=3.0),
        ]
    })

    assert panel.table.rowCount() == 3
    assert [row_texts(panel, r)[0] for r in range(3)] == ["Sim Worker", "", ""]
    assert [row_texts(panel, r)[1] for r in range(3)] == ["4812", "5104", "6000"]


def test_placeholder_and_single_instance_groups_offer_no_toggle(tmp_path):
    """A toggle over nothing -- or over exactly one instance -- would promise an
    expansion it cannot perform."""
    panel = make_panel(tmp_path, processes=[
        ProcessConfig(path=WORKER, display_name="Sim Worker"),
        ProcessConfig(path=TRACER, display_name="Tracer"),
    ])

    panel.apply_poll({WORKER_KEY: [], TRACER_KEY: [instance(900, path=TRACER)]})

    assert panel.table.rowCount() == 2
    assert row_texts(panel, 0) == ("Sim Worker", "—", "Not exist")
    assert toggle_visible(panel, 0) is False
    assert toggle_visible(panel, 1) is False


def test_a_source_running_several_instances_counts_them_beside_its_name(tmp_path):
    """The count is the whole mark. Nothing is drawn ahead of the name and no
    zone is reserved there: a source running more than one copy of itself says
    how many after its name, and that count is what folds and unfolds it."""
    panel = make_panel(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})

    assert panel.group_count_text(0) == "(2)"
    # The item keeps the clean display name: the count is painted after it, so
    # the rename editor never opens with the count in the box and no commit
    # path has to strip it back off.
    assert panel.table.item(0, _NAME_COL).text() == "Sim Worker"

    rect = panel.group_count_rect(0)
    cell = panel.table.visualItemRect(panel.table.item(0, _NAME_COL))
    assert rect is not None
    # After the name, not ahead of it, and inside the cell it belongs to.
    assert rect.left() > cell.left()
    assert rect.right() <= cell.right()


def test_the_count_is_drawn_and_the_name_starts_flush(tmp_path):
    """Geometry agreeing with itself is not proof anything reached the screen.
    This renders the viewport: ink lands inside the count's own rectangle, and
    the name now starts at the very left of its cell -- the zone the glyph used
    to reserve ahead of it is gone, not merely unpainted."""
    from PySide6.QtGui import QImage

    def ink(image, rect):
        return sum(
            image.pixelColor(x, y).name() != "#ffffff"
            for x in range(max(0, rect.left()), min(image.width(), rect.right() + 1))
            for y in range(max(0, rect.top()), min(image.height(), rect.bottom() + 1))
        )

    panel = make_panel(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})

    viewport = panel.table.viewport()
    image = QImage(viewport.size(), QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.white)
    viewport.render(image)

    assert ink(image, panel.group_count_rect(0)) > 0, "the count was not drawn"

    # The name's first glyph, within a few pixels of the cell's left edge --
    # where the old reserved zone kept it from ever starting.
    cell = panel.table.visualItemRect(panel.table.item(0, _NAME_COL))
    flush = cell.adjusted(0, 0, -(cell.width() - 8), 0)
    assert ink(image, flush) > 0, "the name is still inset"


def test_the_count_follows_what_the_last_poll_found(tmp_path):
    """It is a readout of the group, not a label written once: instances coming
    and going move the number the same poll that moves the rows."""
    panel = make_panel(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})
    assert panel.group_count_text(0) == "(2)"

    panel.apply_poll({WORKER_KEY: [
        instance(4812, create_time=1.0),
        instance(5104, create_time=2.0),
        instance(6120, create_time=3.0),
    ]})
    assert panel.group_count_text(0) == "(3)"


def test_a_lone_instance_is_not_counted(tmp_path):
    """One is not a group. A placeholder and a single instance carry no count,
    and nothing at the end of their name answers a click -- there is nothing
    there to fold."""
    from ui.process_panel import _NameCellDelegate

    panel = make_panel(tmp_path)
    panel.apply_poll({WORKER_KEY: []})

    assert panel.group_count_text(0) is None
    assert panel.group_count_visible(0) is False
    assert panel.group_count_rect(0) is None
    assert isinstance(panel.table.itemDelegateForColumn(_NAME_COL), _NameCellDelegate)

    panel.apply_poll({WORKER_KEY: [instance(4812)]})
    assert panel.group_count_visible(0) is False


def test_a_double_click_on_the_name_still_renames_in_place(qtbot, tmp_path):
    """The count is painted, so the name item underneath stays untouched and
    editable -- this pins that dropping the glyph and the zone it reserved has
    not regressed the established double-click rename, and that the editor now
    opens flush with the text it edits."""
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QLineEdit

    panel = make_panel(tmp_path)
    qtbot.addWidget(panel)

    rect = panel.table.visualItemRect(panel.table.item(0, _NAME_COL))
    pos = QPoint(rect.left() + 8, rect.center().y())
    # A real double click is two clicks: Qt delivers press, release, then the
    # double click -- sending only the last never starts an edit.
    QTest.mousePress(panel.table.viewport(), Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.NoModifier, pos)
    QTest.mouseRelease(panel.table.viewport(), Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier, pos)
    QTest.mouseDClick(panel.table.viewport(), Qt.MouseButton.LeftButton,
                      Qt.KeyboardModifier.NoModifier, pos)

    editor = panel.table.findChild(QLineEdit)
    assert editor is not None
    assert editor.geometry().left() == rect.left()


def test_a_double_click_on_the_count_never_opens_the_editor(tmp_path):
    """The count owns its clicks: the full double-click sequence over it folds
    and unfolds the group without any of it landing on the table as an edit
    request on the name beside it."""
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QLineEdit

    panel = make_panel(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})
    center = panel.group_count_rect(0).center()

    # press, release, press, double click, release -- what a real fast
    # double click delivers.
    QTest.mousePress(panel.table.viewport(), Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.NoModifier, center)
    QTest.mouseRelease(panel.table.viewport(), Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier, center)
    QTest.mousePress(panel.table.viewport(), Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.NoModifier, center)
    QTest.mouseDClick(panel.table.viewport(), Qt.MouseButton.LeftButton,
                      Qt.KeyboardModifier.NoModifier, center)
    QTest.mouseRelease(panel.table.viewport(), Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier, center)

    assert panel.table.findChild(QLineEdit) is None
    # Two presses over the count: expanded, then folded back.
    assert panel.table.rowCount() == 1


def test_the_vertical_scrollbar_width_is_held_from_the_start(tmp_path):
    """Held open from the first frame: a bar that appears only when unfolding
    pushes rows past the window's height would shrink the viewport by its own
    width as it arrived, shoving every column sideways mid-interaction."""
    panel = make_panel(tmp_path)

    assert panel.table.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOn


def test_instances_dropping_to_one_while_expanded_auto_collapses(tmp_path):
    """An expanded view of one instance has lost its point. The group folds of
    its own accord rather than keeping a shape the facts no longer support."""
    panel = make_panel(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})
    click_toggle(panel)
    assert panel.table.rowCount() == 2

    panel.apply_poll({WORKER_KEY: [instance(5104, create_time=2.0)]})

    # The survivor keeps its widgets -- its RowKey survived the diff -- but it
    # is the main row now, and with one instance there is nothing to expand.
    assert panel.table.rowCount() == 1
    assert row_texts(panel, 0) == ("Sim Worker", "5104", "Running")
    assert trash_visible(panel, 0) is True
    assert reveal_visible(panel, 0) is True
    assert toggle_visible(panel, 0) is False


def test_an_expanded_group_rides_out_identical_polls_without_churn(tmp_path):
    """The poll tick re-renders twice a second; expansion must neither reset nor
    rebuild rows, or the cell widgets under the pointer die with every tick."""
    panel = make_panel(tmp_path)
    poll = {WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]}
    panel.apply_poll(poll)
    click_toggle(panel)
    kept_pid_widget = panel.table.cellWidget(1, _PID_COL)

    panel.apply_poll(dict(poll))
    panel.apply_poll(dict(poll))

    assert panel.table.rowCount() == 2
    assert panel.table.cellWidget(1, _PID_COL) is kept_pid_widget


def test_killing_a_child_row_still_targets_that_instance(tmp_path, monkeypatch):
    """The kill button is per-instance, so it must work below the main row too --
    unfolding a group may not take away the way to end one specific PID."""
    panel, controller, _ = make_panel_with_config(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})
    click_toggle(panel)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)

    panel._on_kill_clicked((WORKER_KEY, 5104))
    for worker in list(panel._workers):
        worker.wait(3000)

    assert controller.killed == [(5104, "Sim Worker")]


def test_only_the_first_row_of_a_group_carries_the_trash_button(tmp_path):
    panel = make_panel(tmp_path)

    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})
    # Continuation rows exist only while the group is unfolded.
    click_toggle(panel)

    assert trash_visible(panel, 0) is True
    assert trash_visible(panel, 1) is False


def test_only_the_first_row_of_a_group_carries_the_reveal_button(tmp_path):
    """The button opens the source's folder, so it is a source-level control --
    one set of them per group is what keeps a group reading as one thing."""
    panel = make_panel(tmp_path)

    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})
    click_toggle(panel)

    assert reveal_visible(panel, 0) is True
    assert reveal_visible(panel, 1) is False


def test_the_actions_column_sizes_itself_to_its_buttons(tmp_path):
    """Like the trash column: it holds no text to reveal, and being draggable
    would only let it be dragged narrow enough to clip its button."""
    from PySide6.QtWidgets import QHeaderView

    panel = make_panel(tmp_path)

    header = panel.table.horizontalHeader()
    assert panel.table.horizontalHeaderItem(_ACTIONS_COL).text() == "Actions"
    assert header.sectionResizeMode(_ACTIONS_COL) == QHeaderView.ResizeMode.ResizeToContents


def test_the_reveal_button_opens_the_configured_source_location(tmp_path, monkeypatch):
    """The folder belongs to the configured source, not to any running row: a
    placeholder row opens it just as a running one does."""
    exe = tmp_path / "worker.exe"
    # The file has to exist -- a missing path is refused with a dialog instead.
    exe.write_bytes(b"MZ")
    # Configured spelled with forward slashes on purpose: Explorer's /select
    # needs backslashes, and the panel is what has to normalise that.
    panel = make_panel(
        tmp_path,
        processes=[ProcessConfig(path=str(exe).replace("\\", "/"), display_name="Sim Worker")],
    )
    opened = []
    monkeypatch.setattr("ui.process_panel.reveal_in_explorer", lambda p: opened.append(p))

    panel.table.cellWidget(0, _ACTIONS_COL).findChild(QPushButton, "reveal_button").click()

    assert opened == [os.path.normpath(str(exe))]


def test_a_source_missing_from_disk_is_refused_with_a_message(tmp_path, monkeypatch):
    """Explorer handed a missing path opens wherever it likes last -- which reads
    as the button having done nothing. Saying the file is gone does not."""
    gone = tmp_path / "no_such_dir" / "missing.exe"
    panel = make_panel(tmp_path, processes=[ProcessConfig(path=str(gone), display_name="Ghost")])
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a))
    opened = []
    monkeypatch.setattr("ui.process_panel.reveal_in_explorer", lambda p: opened.append(p))

    panel.table.cellWidget(0, _ACTIONS_COL).findChild(QPushButton, "reveal_button").click()

    assert opened == []
    assert len(warned) == 1


def test_one_of_two_exiting_removes_only_that_row(tmp_path):
    panel = make_panel(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})
    click_toggle(panel)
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


def test_the_oldest_exiting_while_collapsed_leaves_the_new_oldest_whole(tmp_path):
    """The trickiest spot in the collapsed model: the displayed row IS the oldest
    instance, so when it exits the survivor takes over the row -- by a rebuild,
    because the RowKey's PID changed. Everything source-level must land on the
    rebuilt row rather than staying behind on the PID that exited."""
    panel = make_panel(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})

    panel.apply_poll({WORKER_KEY: [instance(5104, create_time=2.0)]})

    assert panel.table.rowCount() == 1
    assert row_texts(panel, 0) == ("Sim Worker", "5104", "Running")
    assert trash_visible(panel, 0) is True
    assert reveal_visible(panel, 0) is True
    # One instance left, so there is nothing left to expand either.
    assert toggle_visible(panel, 0) is False


def test_two_sources_are_grouped_in_config_order(tmp_path):
    panel = make_panel(tmp_path, processes=[
        ProcessConfig(path=WORKER, display_name="Sim Worker"),
        ProcessConfig(path=TRACER, display_name="Tracer"),
    ])

    panel.apply_poll({
        WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)],
        TRACER_KEY: [instance(900, path=TRACER, create_time=3.0)],
    })
    click_toggle(panel)

    assert [row_texts(panel, r)[0] for r in range(3)] == ["Sim Worker", "", "Tracer"]
    assert [row_texts(panel, r)[1] for r in range(3)] == ["4812", "5104", "900"]


def test_instances_are_ordered_by_create_time_not_pid(tmp_path):
    """A restarted process can be handed a lower PID than one already running.
    Ordering by PID would shuffle a row that did not change."""
    panel = make_panel(tmp_path)

    panel.apply_poll({WORKER_KEY: [instance(9000, create_time=1.0), instance(120, create_time=2.0)]})
    click_toggle(panel)

    assert [row_texts(panel, r)[1] for r in range(2)] == ["9000", "120"]


def test_kill_button_is_disabled_on_a_placeholder(tmp_path):
    panel = make_panel(tmp_path)

    panel.apply_poll({WORKER_KEY: []})

    pid_widget = panel.table.cellWidget(0, _PID_COL)
    assert pid_widget.findChild(QPushButton, "kill_button").isEnabled() is False


def test_tracked_returns_the_config_list(tmp_path):
    panel = make_panel(tmp_path)

    assert [p.path for p in panel.tracked()] == [WORKER]


def write_config_file(tmp_path, processes):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "kill_timeout_seconds": 30,
        "log_file": "service_control.log",
        "services": [],
        "processes": processes,
    }))
    return str(path)


def make_panel_with_config(tmp_path, processes=None):
    from ui.process_panel import ProcessPanel

    if processes is None:
        processes = [ProcessConfig(path=WORKER, display_name="Sim Worker")]
    config_path = write_config_file(
        tmp_path, [{"path": p.path, "display_name": p.display_name} for p in processes]
    )
    controller = StubController()
    panel = ProcessPanel(controller, list(processes), config_path, 0)
    _PANELS.append(panel)
    return panel, controller, config_path


def test_rename_writes_display_name_and_relabels_the_group(tmp_path, monkeypatch):
    panel, _, config_path = make_panel_with_config(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})
    click_toggle(panel)

    panel.table.item(0, _NAME_COL).setText("Renamed")

    assert load_config(config_path).processes[0].display_name == "Renamed"
    assert row_texts(panel, 0)[0] == "Renamed"
    assert row_texts(panel, 1)[0] == ""


def test_rename_to_empty_reverts(tmp_path):
    panel, _, config_path = make_panel_with_config(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812)]})

    panel.table.item(0, _NAME_COL).setText("   ")

    assert row_texts(panel, 0)[0] == "Sim Worker"
    assert load_config(config_path).processes[0].display_name == "Sim Worker"


def test_remove_drops_the_whole_group_and_the_config_entry(tmp_path, monkeypatch):
    panel, _, config_path = make_panel_with_config(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]})
    # Removed while expanded, so the assertion covers every unfolded row going,
    # not just the one the placeholder contract would show.
    click_toggle(panel)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes
    )
    fired = []
    panel.changed.connect(lambda: fired.append(True))

    panel._on_remove_clicked(WORKER_KEY)

    assert panel.table.rowCount() == 0
    assert load_config(config_path).processes == []
    assert fired == [True]


def test_remove_declined_changes_nothing(tmp_path, monkeypatch):
    panel, _, config_path = make_panel_with_config(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812)]})
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)

    panel._on_remove_clicked(WORKER_KEY)

    assert panel.table.rowCount() == 1
    assert len(load_config(config_path).processes) == 1


def test_kill_confirms_then_kills(tmp_path, monkeypatch):
    panel, controller, _ = make_panel_with_config(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812)]})
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)

    panel._on_kill_clicked((WORKER_KEY, 4812))
    for worker in list(panel._workers):
        worker.wait(3000)

    assert controller.killed == [(4812, "Sim Worker")]


def test_wait_for_workers_drains_an_in_flight_kill(tmp_path, monkeypatch):
    """The panel is a child widget and never gets a close event of its own, so
    the window drains its kill threads through this. Dropping the last reference
    to a running QThread aborts the process."""
    panel, controller, _ = make_panel_with_config(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812)]})
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)

    panel._on_kill_clicked((WORKER_KEY, 4812))
    panel.wait_for_workers(3000)

    assert all(not worker.isRunning() for worker in panel._workers)
    assert controller.killed == [(4812, "Sim Worker")]


def test_kill_declined_kills_nothing(tmp_path, monkeypatch):
    panel, controller, _ = make_panel_with_config(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812)]})
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)

    panel._on_kill_clicked((WORKER_KEY, 4812))

    assert controller.killed == []


def test_kill_does_nothing_if_the_pid_went_away_while_confirming(tmp_path, monkeypatch):
    """The confirmation runs a nested event loop, so polls keep landing behind
    it. If that process exited and the source respawned, the PID the user agreed
    to kill may now be a different process."""
    panel, controller, _ = make_panel_with_config(tmp_path)
    panel.apply_poll({WORKER_KEY: [instance(4812)]})

    def confirm_and_repoll(*args, **kwargs):
        panel.apply_poll({WORKER_KEY: [instance(5104)]})
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", confirm_and_repoll)

    panel._on_kill_clicked((WORKER_KEY, 4812))

    # Asserted before draining, and on the worker list rather than on
    # controller.killed: without this the guard could be deleted entirely and the
    # test would still pass, because the kill thread has not appended yet.
    assert panel._workers == []
    for worker in list(panel._workers):
        worker.wait(3000)
    assert controller.killed == []


def test_add_process_appends_and_persists(tmp_path):
    panel, _, config_path = make_panel_with_config(tmp_path, processes=[])
    fired = []
    panel.changed.connect(lambda: fired.append(True))

    panel._add_processes([ProcessConfig(path=TRACER, display_name="tracer.exe")])

    assert [p.path for p in panel.tracked()] == [TRACER]
    assert [p.path for p in load_config(config_path).processes] == [TRACER]
    assert fired == [True]


def test_add_process_skips_one_already_tracked(tmp_path):
    panel, _, _ = make_panel_with_config(tmp_path)

    panel._add_processes([ProcessConfig(path="c:/sim/bin/worker.exe", display_name="Dup")])

    assert len(panel.tracked()) == 1


def test_the_text_columns_are_draggable(qtbot, tmp_path):
    """Same as the service table above it: Status had no drag handle, so the name
    column could not be given room without widening the window."""
    from PySide6.QtWidgets import QHeaderView

    panel = make_panel(tmp_path)
    qtbot.addWidget(panel)
    header = panel.table.horizontalHeader()

    assert header.sectionResizeMode(1) == QHeaderView.ResizeMode.Interactive
    assert header.sectionResizeMode(2) == QHeaderView.ResizeMode.Interactive
    assert header.sectionResizeMode(0) == QHeaderView.ResizeMode.Stretch


def test_the_table_elides_rather_than_wrapping(qtbot, tmp_path):
    panel = make_panel(tmp_path)
    qtbot.addWidget(panel)

    assert panel.table.wordWrap() is False


def test_the_processes_table_is_captioned(tmp_path):
    """The caption is half of what tells the user this table is a different set
    of controls from the services above it; the splitter rule is the other half."""
    panel = make_panel(tmp_path)

    heading = panel.findChild(QLabel, "section_heading")
    assert heading.text() == "Processes"
    layout = panel.layout()
    assert layout.indexOf(heading) < layout.indexOf(panel.table)


def test_folding_a_group_reports_the_rows_changed_without_asking_for_a_poll(tmp_path):
    """Two signals with different jobs: `changed` means "the data is stale, poll
    again", which folding never is. `rows_changed` means "the row widgets moved",
    which the window needs so its Tab walk can follow them."""
    panel = make_panel(tmp_path)
    panel.apply_poll({
        WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]
    })

    polls, rows = [], []
    panel.changed.connect(lambda: polls.append(1))
    panel.rows_changed.connect(lambda: rows.append(1))

    click_toggle(panel)

    assert polls == []
    assert rows == [1]


def test_only_a_left_click_works_the_group_count(tmp_path):
    """The count is a button in everything but construction, and every real
    button in these tables answers the left button alone. Reading the press
    without checking which button sent it let a right-click -- a context-menu
    gesture -- fold the group under the pointer."""
    from PySide6.QtTest import QTest

    panel = make_panel(tmp_path)
    panel.apply_poll({
        WORKER_KEY: [instance(4812, create_time=1.0), instance(5104, create_time=2.0)]
    })
    assert panel.table.rowCount() == 1

    QTest.mouseClick(
        panel.table.viewport(),
        Qt.MouseButton.RightButton,
        Qt.KeyboardModifier.NoModifier,
        panel.group_count_rect(0).center(),
    )

    assert panel.table.rowCount() == 1

    # The same spot under the left button still works.
    click_toggle(panel)
    assert panel.table.rowCount() == 2
