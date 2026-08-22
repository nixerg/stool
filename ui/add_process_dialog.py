import os
from typing import List, Set

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHeaderView, QTableWidget, QTableWidgetItem

from config import ProcessConfig
from process_manager import ProcessInfo, normalized_path
from ui.picker_dialog import PickerDialog
from ui.tables import make_columns_resizable

_NAME_COL, _PID_COL, _PATH_COL, _DISMISS_COL = 0, 1, 2, 3

# Start widths. Both columns are draggable, and the path takes what they leave,
# so these only have to be a sane opening bid rather than a fit for the widest
# name on the machine -- which is what made the path unreadable before.
_NAME_COLUMN_WIDTH = 160
_PID_COLUMN_WIDTH = 60

_UNREADABLE_TOOLTIP = "Path is not readable, so this process cannot be tracked"
_ALREADY_TRACKED_TOOLTIP = "Already in the process list"


class AddProcessDialog(PickerDialog):
    """Picks processes to add to the watch list.

    Lists every running process, one row per process. What gets added is the
    *source* — the executable — not the instance that was selected, because a
    source is the thing that survives the process exiting and restarting.
    """

    def __init__(self, controller, existing_paths: Set[str], refresh_seconds: float, parent=None):
        # Normalised already, by the caller.
        # Assigned after super().__init__(), not before — see PickerDialog.
        super().__init__(
            title="Add Process",
            size=(760, 500),
            placeholder="Filter processes…",
            noun="process",
            scan=controller.list_running_processes,
            refresh_seconds=refresh_seconds,
            parent=parent,
        )
        self._existing_paths = set(existing_paths)

    @property
    def processes_to_add(self) -> List[ProcessConfig]:
        return self.to_add

    def _setup_columns(self, table: QTableWidget) -> None:
        table.setColumnCount(4)
        table.setHorizontalHeaderLabels(["Name", "PID", "Path", ""])
        header = table.horizontalHeader()
        header.setSectionResizeMode(_DISMISS_COL, QHeaderView.ResizeMode.ResizeToContents)
        make_columns_resizable(
            table,
            elastic_column=_PATH_COL,
            widths={_NAME_COL: _NAME_COLUMN_WIDTH, _PID_COL: _PID_COLUMN_WIDTH},
        )

    def _usable(self, processes: List[ProcessInfo]) -> List[ProcessInfo]:
        # A protected process psutil can read neither the name nor the path of is
        # a bare PID between two blank cells. The named-but-unreadable ones stay:
        # those answer "yes, it is running, and no, you cannot track it".
        return [proc for proc in processes if proc.name or proc.path]

    def _fill_row(self, row: int, proc: ProcessInfo) -> None:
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

        self.table.setCellWidget(row, _DISMISS_COL, self._make_dismiss_button(proc.pid))

    def _matches(self, proc: ProcessInfo, needle: str) -> bool:
        if not needle:
            return True
        return needle in proc.name.lower() or needle in proc.path.lower()

    def _identity_of(self, proc: ProcessInfo) -> int:
        return proc.pid

    def _is_addable(self, proc: ProcessInfo) -> bool:
        # An unreadable path cannot be an identity, so it cannot be tracked.
        if not proc.path:
            return False
        return normalized_path(proc.path) not in self._existing_paths

    def _configs_for(self, processes: List[ProcessInfo]) -> List[ProcessConfig]:
        """Deduplicated by source: the rows are instances, but what is being
        added is the executable. Fourteen chrome.exe rows are one entry."""
        chosen: List[ProcessConfig] = []
        seen: Set[str] = set()
        for proc in processes:
            key = normalized_path(proc.path)
            if key in seen:
                continue
            seen.add(key)
            chosen.append(self._to_process_config(proc))
        return chosen

    @staticmethod
    def _to_process_config(proc: ProcessInfo) -> ProcessConfig:
        return ProcessConfig(path=proc.path, display_name=os.path.basename(proc.path))
