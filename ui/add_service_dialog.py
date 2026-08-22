from typing import List, Set

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHeaderView, QTableWidget, QTableWidgetItem

from config import ServiceConfig
from service_manager import InstalledService
from ui.picker_dialog import PickerDialog
from ui.tables import make_columns_resizable

_DISPLAY_COL, _NAME_COL, _DISMISS_COL = 0, 1, 2

# Start width for the internal service name. Draggable, and the display name
# takes whatever is left.
_NAME_COLUMN_WIDTH = 220


class AddServiceDialog(PickerDialog):
    """Picks services to add to the control list.

    Lists every service installed on the machine, filtered by a search box and by
    per-row dismissals. Dismissals live only as long as the dialog: they are a way
    to clear clutter while searching, not a saved preference.
    """

    def __init__(self, controller, existing_names: Set[str], refresh_seconds: float, parent=None):
        # Assigned after super().__init__(), not before — see PickerDialog.
        super().__init__(
            title="Add Service",
            size=(700, 500),
            placeholder="Filter services…",
            noun="service",
            scan=controller.list_installed_services,
            refresh_seconds=refresh_seconds,
            parent=parent,
        )
        self._existing_names = set(existing_names)

    @property
    def services_to_add(self) -> List[ServiceConfig]:
        return self.to_add

    def _setup_columns(self, table: QTableWidget) -> None:
        table.setColumnCount(3)
        table.setHorizontalHeaderLabels(["Service", "Service Name", ""])
        table.horizontalHeader().setSectionResizeMode(
            _DISMISS_COL, QHeaderView.ResizeMode.ResizeToContents
        )
        make_columns_resizable(
            table,
            elastic_column=_DISPLAY_COL,
            widths={_NAME_COL: _NAME_COLUMN_WIDTH},
        )

    def _fill_row(self, row: int, svc: InstalledService) -> None:
        already_added = svc.name in self._existing_names

        display_item = QTableWidgetItem(svc.display_name)
        name_item = QTableWidgetItem(svc.name)
        for item in (display_item, name_item):
            if already_added:
                item.setFlags(Qt.ItemFlag.NoItemFlags)
                item.setToolTip("Already in the control list")
        self.table.setItem(row, _DISPLAY_COL, display_item)
        self.table.setItem(row, _NAME_COL, name_item)

        self.table.setCellWidget(row, _DISMISS_COL, self._make_dismiss_button(svc.name))

    def _matches(self, svc: InstalledService, needle: str) -> bool:
        if not needle:
            return True
        return needle in svc.display_name.lower() or needle in svc.name.lower()

    def _identity_of(self, svc: InstalledService) -> str:
        return svc.name

    def _is_addable(self, svc: InstalledService) -> bool:
        return svc.name not in self._existing_names

    def _configs_for(self, services: List[InstalledService]) -> List[ServiceConfig]:
        # Names are unique on the machine, so there is nothing to deduplicate.
        return [self._to_service_config(svc) for svc in services]

    @staticmethod
    def _to_service_config(svc: InstalledService) -> ServiceConfig:
        return ServiceConfig(name=svc.name, display_name=svc.display_name)
