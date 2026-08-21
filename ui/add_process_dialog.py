import os
from typing import List, Optional, Set

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from config import ProcessConfig
from process_manager import ProcessInfo, normalized_path
from ui.icons import ICON_BUTTON_STYLE, line_icon
from ui.tables import (
    NoFocusRectDelegate,
    elide_instead_of_wrapping,
    make_columns_resizable,
)
from worker import ActionWorker

_NAME_COL, _PID_COL, _PATH_COL, _DISMISS_COL = 0, 1, 2, 3

# How long to wait for an in-flight enumeration to finish when the dialog closes.
_WORKER_SHUTDOWN_WAIT_MS = 3000

_DISMISS_BUTTON_WIDTH = 28

# Start widths. Both columns are draggable, and the path takes what they leave,
# so these only have to be a sane opening bid rather than a fit for the widest
# name on the machine -- which is what made the path unreadable before.
_NAME_COLUMN_WIDTH = 160
_PID_COLUMN_WIDTH = 60

_UNREADABLE_TOOLTIP = "Path is not readable, so this process cannot be tracked"
_ALREADY_TRACKED_TOOLTIP = "Already in the process list"

# Mirrors the Add Service dialog: the native styles paint a selected row cell by
# cell, each with its own accent bar, which reads as stripes rather than as one
# selected row.
_TABLE_STYLE = """
QTableWidget::item:selected {
    background-color: palette(highlight);
    color: palette(highlighted-text);
}
"""



class AddProcessDialog(QDialog):
    """Picks processes to add to the watch list.

    Lists every running process, one row per process. What gets added is the
    *source* — the executable — not the instance that was selected, because a
    source is the thing that survives the process exiting and restarting.
    """

    def __init__(self, controller, existing_paths: Set[str], refresh_seconds: float, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add Process")
        self.resize(760, 500)

        self._controller = controller
        # Normalised already, by the caller.
        self._existing_paths = set(existing_paths)
        self._all_processes: List[ProcessInfo] = []
        # Dismissals are per-PID and last only as long as the dialog: they clear
        # clutter while searching, they are not a saved preference.
        self._dismissed: Set[int] = set()
        self._rows: List[ProcessInfo] = []
        self._load_worker = None
        self._loading = False

        self.processes_to_add: List[ProcessConfig] = []

        self._build_ui()

        self.refresh_timer = QTimer(self)
        if refresh_seconds > 0:
            self.refresh_timer.setInterval(int(refresh_seconds * 1000))
            self.refresh_timer.timeout.connect(self._start_load)
            self.refresh_timer.start()

        self._start_load()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter processes…")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._rebuild_table)
        layout.addWidget(self.filter_edit)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Name", "PID", "Path", ""])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(_DISMISS_COL, QHeaderView.ResizeMode.ResizeToContents)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setStyleSheet(_TABLE_STYLE)
        self.table.setItemDelegate(NoFocusRectDelegate(self.table))
        elide_instead_of_wrapping(self.table)
        make_columns_resizable(
            self.table,
            elastic_column=_PATH_COL,
            widths={_NAME_COL: _NAME_COLUMN_WIDTH, _PID_COL: _PID_COLUMN_WIDTH},
        )
        self.table.itemSelectionChanged.connect(self._update_button_states)
        layout.addWidget(self.table)

        self.status_label = QLabel("")
        layout.addWidget(self.status_label)

        button_row = QHBoxLayout()
        self.add_button = QPushButton("Add")
        self.add_all_button = QPushButton("Add all")
        self.refresh_button = QPushButton("Refresh")
        self.close_button = QPushButton("Close")
        self.add_button.clicked.connect(self._on_add_clicked)
        self.add_all_button.clicked.connect(self._on_add_all_clicked)
        self.refresh_button.clicked.connect(self._start_load)
        self.close_button.clicked.connect(self.reject)
        for button in (self.add_button, self.add_all_button, self.refresh_button, self.close_button):
            button_row.addWidget(button)
        layout.addLayout(button_row)

        self._update_button_states()
        # Opening on Close rather than on the filter box: Close is the only button
        # here that cannot change the list, so it is the safe thing for a stray
        # Enter to land on.
        self.close_button.setFocus()

    def _start_load(self) -> None:
        # Guarded synchronously rather than via isRunning(): a just-started
        # QThread briefly reports not-running, letting a second scan through.
        if self._loading:
            return
        self._loading = True
        # Deliberately not disabled while loading: Qt moves focus off a widget it
        # disables, so clicking Refresh used to bounce the focus to Close. The
        # _loading guard above already makes a second click a no-op.
        self.status_label.setText("Scanning…")

        worker = ActionWorker(self._controller.list_running_processes)
        worker.action_finished.connect(self._on_processes_loaded)
        self._load_worker = worker
        worker.start()

    def _on_processes_loaded(self, result) -> None:
        self._loading = False

        if isinstance(result, Exception):
            self.status_label.setText(f"Could not list processes: {result}")
            return

        self.status_label.setText("")
        # A protected process psutil can read neither the name nor the path of is
        # a bare PID between two blank cells. The named-but-unreadable ones stay:
        # those answer "yes, it is running, and no, you cannot track it".
        self._all_processes = [proc for proc in result if proc.name or proc.path]
        self._rebuild_table()

    @staticmethod
    def _matches(proc: ProcessInfo, needle: str) -> bool:
        if not needle:
            return True
        return needle in proc.name.lower() or needle in proc.path.lower()

    def _is_addable(self, proc: ProcessInfo) -> bool:
        # An unreadable path cannot be an identity, so it cannot be tracked.
        if not proc.path:
            return False
        return normalized_path(proc.path) not in self._existing_paths

    def _rebuild_table(self) -> None:
        selected_pid = self._selected_pid()
        needle = self.filter_edit.text().strip().lower()

        self._rows = [
            proc for proc in self._all_processes
            if proc.pid not in self._dismissed and self._matches(proc, needle)
        ]

        self.table.blockSignals(True)
        self.table.setRowCount(len(self._rows))
        for row, proc in enumerate(self._rows):
            addable = self._is_addable(proc)
            reason = "" if addable else (
                _UNREADABLE_TOOLTIP if not proc.path else _ALREADY_TRACKED_TOOLTIP
            )
            items = {
                _NAME_COL: QTableWidgetItem(proc.name),
                _PID_COL: QTableWidgetItem(str(proc.pid)),
                _PATH_COL: QTableWidgetItem(proc.path),
            }
            items[_PID_COL].setTextAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            tooltips = {
                _NAME_COL: reason,
                _PID_COL: reason,
                # The path is the field that gets elided, so it always carries its
                # own full text; the reason, when there is one, follows it.
                _PATH_COL: "\n".join(part for part in (proc.path, reason) if part),
            }
            for column, item in items.items():
                if not addable:
                    item.setFlags(Qt.ItemFlag.NoItemFlags)
                item.setToolTip(tooltips[column])
                self.table.setItem(row, column, item)

            dismiss_button = QPushButton()
            dismiss_button.setObjectName("dismiss_button")
            dismiss_button.setIcon(
                line_icon(
                    "dismiss",
                    self.palette().color(QPalette.ColorRole.Text),
                    ratio=self.devicePixelRatio(),
                )
            )
            dismiss_button.setToolTip("Hide this process from the list")
            dismiss_button.setFixedWidth(_DISMISS_BUTTON_WIDTH)
            dismiss_button.setStyleSheet(ICON_BUTTON_STYLE)
            dismiss_button.clicked.connect(lambda _, p=proc.pid: self._on_dismiss_clicked(p))
            self.table.setCellWidget(row, _DISMISS_COL, dismiss_button)
        self.table.blockSignals(False)

        # Clear first, then restore only if that process is still on screen. Left
        # alone, the highlight stays on the position the old row held and lands
        # on whichever process now occupies it.
        self._clear_selection()
        if selected_pid is not None:
            self._reselect(selected_pid)
        self._update_button_states()

    def _selected_pid(self) -> Optional[int]:
        row = self.table.currentRow()
        if row < 0 or row >= len(self._rows):
            return None
        if not self.table.selectionModel().isRowSelected(row):
            return None
        return self._rows[row].pid

    def _clear_selection(self) -> None:
        self.table.clearSelection()
        self.table.setCurrentCell(-1, -1)

    def _reselect(self, pid: int) -> None:
        for row, proc in enumerate(self._rows):
            if proc.pid == pid:
                self.table.selectRow(row)
                return

    def _on_dismiss_clicked(self, pid: int) -> None:
        self._dismissed.add(pid)
        self._rebuild_table()

    def _addable_rows(self) -> List[ProcessInfo]:
        return [proc for proc in self._rows if self._is_addable(proc)]

    def _update_button_states(self) -> None:
        self.add_button.setEnabled(self._selected_addable_process() is not None)
        self.add_all_button.setEnabled(bool(self._addable_rows()))

    def _selected_addable_process(self) -> Optional[ProcessInfo]:
        pid = self._selected_pid()
        if pid is None:
            return None
        proc = next((p for p in self._rows if p.pid == pid), None)
        if proc is None or not self._is_addable(proc):
            return None
        return proc

    @staticmethod
    def _to_process_config(proc: ProcessInfo) -> ProcessConfig:
        return ProcessConfig(path=proc.path, display_name=os.path.basename(proc.path))

    def _on_add_clicked(self) -> None:
        proc = self._selected_addable_process()
        if proc is None:
            return
        self.processes_to_add = [self._to_process_config(proc)]
        self.accept()

    def _on_add_all_clicked(self) -> None:
        """Deduplicated by source: the rows are instances, but what is being
        added is the executable. Fourteen chrome.exe rows are one entry."""
        chosen: List[ProcessConfig] = []
        seen: Set[str] = set()
        for proc in self._addable_rows():
            key = normalized_path(proc.path)
            if key in seen:
                continue
            seen.add(key)
            chosen.append(self._to_process_config(proc))

        if not chosen:
            return
        self.processes_to_add = chosen
        self.accept()

    def keyPressEvent(self, event) -> None:
        """Esc clears the selection rather than closing the dialog — searching and
        dismissing rows is work you can lose. Close and the window's X are the
        ways out, as in the Add Service dialog."""
        if event.key() == Qt.Key.Key_Escape:
            self._clear_selection()
            event.accept()
            return
        super().keyPressEvent(event)

    def done(self, result: int) -> None:
        self.refresh_timer.stop()
        if self._load_worker is not None and self._load_worker.isRunning():
            self._load_worker.wait(_WORKER_SHUTDOWN_WAIT_MS)
        super().done(result)
