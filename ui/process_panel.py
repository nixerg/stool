"""The processes table: sources the user watches, and their running instances.

Kept out of MainWindow, which is already long. The panel owns its table, its
rendering and (from Task 8) its dialog and config writes; the window hands it
poll results and listens for `changed`."""

import logging
from typing import Dict, List, Optional, Tuple

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPalette
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from config import ProcessConfig
from process_manager import ProcessInfo, ProcessStatus, normalized_path
from ui.icons import ICON_BUTTON_STYLE, line_icon

_NAME_COL, _PID_COL, _STATUS_COL, _REMOVE_COL = 0, 1, 2, 3

_STATUS_COLORS = {
    ProcessStatus.RUNNING: QColor("green"),
    # The same grey a service that is not installed gets: both mean "there is
    # nothing here to act on".
    ProcessStatus.NOT_EXIST: QColor("gray"),
}

# Matched to the services table so the two read as one surface.
_ROW_BUTTON_SIZE = 24
_ROW_BUTTON_GAP = 6
_PID_DIGITS = 6
_PID_CELL_PADDING = 16

_KILL_TOOLTIP = "Kill this process"

# A row is identified by its source and the PID in it; None is the placeholder.
RowKey = Tuple[str, Optional[int]]


class ProcessPanel(QWidget):
    """Renders tracked processes and emits `changed` when the window should
    re-poll — after an add, a removal, or a kill."""

    changed = Signal()

    def __init__(
        self,
        controller,
        processes: List[ProcessConfig],
        config_path: str,
        refresh_interval_seconds: float,
        parent=None,
    ):
        super().__init__(parent)
        self._controller = controller
        self._processes = processes
        self._config_path = config_path
        self._refresh_interval_seconds = refresh_interval_seconds
        self._logger = logging.getLogger("service_control")

        # The rows currently on screen, in table order.
        self._rows: List[RowKey] = []
        # Last poll's instances, keyed by normalised path.
        self._groups: Dict[str, List[ProcessInfo]] = {}
        # PIDs with a kill in flight.
        self._busy_pids: set = set()
        self._workers: list = []

        self._build_ui()
        self._render()

    # -- construction --

    def _build_ui(self) -> None:
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Name", "PID", "Status", ""])
        self.table.horizontalHeader().setSectionResizeMode(_NAME_COL, QHeaderView.ResizeMode.Stretch)
        for column in (_STATUS_COL, _REMOVE_COL):
            self.table.horizontalHeader().setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        # The PID cells hold widgets, and ResizeToContents measures items only.
        self.table.horizontalHeader().setSectionResizeMode(_PID_COL, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(_PID_COL, self._pid_column_width())
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.DoubleClicked)
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.table.itemChanged.connect(self._on_item_changed)

        add_row = QHBoxLayout()
        self.add_process_button = QPushButton("+  Add Process")
        self.add_process_button.setToolTip("Add a running process to this list")
        self.add_process_button.clicked.connect(self._on_add_process_clicked)
        add_row.addWidget(self.add_process_button)
        add_row.addStretch()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.table)
        layout.addLayout(add_row)

    def _pid_column_width(self) -> int:
        return (
            self.fontMetrics().horizontalAdvance("0" * _PID_DIGITS)
            + _ROW_BUTTON_SIZE
            + 2 * _ROW_BUTTON_GAP
            + _PID_CELL_PADDING
        )

    def _icon(self, name: str) -> QIcon:
        return line_icon(
            name, self.palette().color(QPalette.ColorRole.Text), ratio=self.devicePixelRatio()
        )

    def _icon_button(self, object_name: str, icon_name: str, tooltip: str) -> QPushButton:
        button = QPushButton()
        button.setObjectName(object_name)
        button.setIcon(self._icon(icon_name))
        button.setToolTip(tooltip)
        button.setFixedSize(_ROW_BUTTON_SIZE, _ROW_BUTTON_SIZE)
        button.setStyleSheet(ICON_BUTTON_STYLE)
        return button

    # -- public API --

    def tracked(self) -> List[ProcessConfig]:
        return self._processes

    def apply_poll(self, groups: Dict[str, List[ProcessInfo]]) -> None:
        self._groups = dict(groups)
        self._render()

    # -- rendering --

    def _desired_rows(self) -> List[RowKey]:
        """Sources in config order, each expanded to its instances or, when it
        has none, to a single placeholder.

        This is the whole group lifecycle. An instance exiting shrinks the list;
        the last one exiting leaves the placeholder; a process starting on an
        idle source takes the placeholder's place; a second one lands at the end
        of the group because the backend orders by start time. None of those are
        special cases here."""
        desired: List[RowKey] = []
        for proc in self._processes:
            key = normalized_path(proc.path)
            instances = self._groups.get(key, [])
            if instances:
                desired.extend((key, inst.pid) for inst in instances)
            else:
                desired.append((key, None))
        return desired

    def _render(self) -> None:
        """Diff the table towards the desired rows, then refresh every cell.

        Diffed rather than rebuilt: rebuilding every row on every poll would
        destroy the cell widget under the pointer twice a second, killing hover
        and tooltips, and would close a rename editor as fast as it opened."""
        desired = self._desired_rows()
        wanted = set(desired)

        # Drop rows that are gone. Backwards, so the indices stay valid.
        for index in range(len(self._rows) - 1, -1, -1):
            if self._rows[index] not in wanted:
                self.table.removeRow(index)
                self._rows.pop(index)

        # Insert what is new. Survivors are already in the desired relative
        # order — both orders come from config order then start time — so
        # comparing position by position is enough.
        for index, key in enumerate(desired):
            if index >= len(self._rows) or self._rows[index] != key:
                self.table.insertRow(index)
                self._rows.insert(index, key)
                self._build_row(index, key)

        for index in range(len(self._rows)):
            self._refresh_row(index)

    def _build_row(self, row: int, key: RowKey) -> None:
        source_path, pid = key

        self.table.blockSignals(True)
        name_item = QTableWidgetItem("")
        self.table.setItem(row, _NAME_COL, name_item)
        status_item = QTableWidgetItem("")
        status_item.setFlags(status_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.table.setItem(row, _STATUS_COL, status_item)
        self.table.blockSignals(False)

        pid_widget = QWidget()
        pid_layout = QHBoxLayout(pid_widget)
        pid_layout.setContentsMargins(_ROW_BUTTON_GAP, 0, _ROW_BUTTON_GAP, 0)
        pid_label = QLabel("—")
        pid_label.setObjectName("pid_label")
        pid_layout.addWidget(pid_label)
        pid_layout.addStretch()
        kill_button = self._icon_button("kill_button", "kill", _KILL_TOOLTIP)
        kill_button.clicked.connect(lambda _, k=key: self._on_kill_clicked(k))
        pid_layout.addWidget(kill_button)
        self.table.setCellWidget(row, _PID_COL, pid_widget)

        remove_widget = QWidget()
        remove_layout = QHBoxLayout(remove_widget)
        remove_layout.setContentsMargins(_ROW_BUTTON_GAP, 0, _ROW_BUTTON_GAP, 0)
        remove_button = self._icon_button(
            "remove_button", "remove", "Remove this process from the list"
        )
        remove_button.clicked.connect(lambda _, p=source_path: self._on_remove_clicked(p))
        remove_layout.addWidget(remove_button)
        self.table.setCellWidget(row, _REMOVE_COL, remove_widget)

    def _is_first_of_group(self, row: int) -> bool:
        """The group's top row. Positional, so when the oldest instance exits the
        next row inherits the name and the trash button."""
        if row == 0:
            return True
        return self._rows[row - 1][0] != self._rows[row][0]

    def _config_for(self, source_path: str) -> Optional[ProcessConfig]:
        for proc in self._processes:
            if normalized_path(proc.path) == source_path:
                return proc
        return None

    def _refresh_row(self, row: int) -> None:
        source_path, pid = self._rows[row]
        proc = self._config_for(source_path)
        if proc is None:
            return
        first = self._is_first_of_group(row)

        name_item = self.table.item(row, _NAME_COL)
        self.table.blockSignals(True)
        # The name on the group's first row only. The blank is what makes the
        # grouping visible without a separator, and it is why the source-level
        # controls belong on the first row too.
        name_item.setText(proc.display_name if first else "")
        name_item.setToolTip(proc.path if first else "")
        flags = name_item.flags()
        if first:
            name_item.setFlags(flags | Qt.ItemFlag.ItemIsEditable)
        else:
            name_item.setFlags(flags & ~Qt.ItemFlag.ItemIsEditable)
        self.table.blockSignals(False)

        status = ProcessStatus.RUNNING if pid is not None else ProcessStatus.NOT_EXIST
        status_item = self.table.item(row, _STATUS_COL)
        status_item.setText(status.value)
        status_item.setForeground(_STATUS_COLORS[status])

        pid_widget = self.table.cellWidget(row, _PID_COL)
        pid_widget.findChild(QLabel, "pid_label").setText(str(pid) if pid is not None else "—")
        kill_button = pid_widget.findChild(QPushButton, "kill_button")
        kill_button.setEnabled(pid is not None and pid not in self._busy_pids)

        # Hidden rather than absent on continuation rows, so a row that becomes
        # its group's first does not need its widgets rebuilt.
        remove_button = self.table.cellWidget(row, _REMOVE_COL).findChild(
            QPushButton, "remove_button"
        )
        remove_button.setVisible(first)

    # -- handlers, completed in Task 8 --

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        pass

    def _on_add_process_clicked(self) -> None:
        pass

    def _on_remove_clicked(self, source_path: str) -> None:
        pass

    def _on_kill_clicked(self, key: RowKey) -> None:
        pass
