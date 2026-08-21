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

from config import ServiceConfig
from service_manager import InstalledService
from ui.icons import ICON_BUTTON_STYLE, line_icon
from ui.tables import (
    NoFocusRectDelegate,
    elide_instead_of_wrapping,
    make_columns_resizable,
)
from worker import ActionWorker

_DISPLAY_COL, _NAME_COL, _DISMISS_COL = 0, 1, 2

# How long to wait for an in-flight enumeration to finish when the dialog closes.
_WORKER_SHUTDOWN_WAIT_MS = 3000

_DISMISS_BUTTON_WIDTH = 28

# Start width for the internal service name. Draggable, and the display name
# takes whatever is left.
_NAME_COLUMN_WIDTH = 220

# The native styles paint a selected row cell by cell, each with its own accent
# bar down its left edge, which reads as stripes rather than one selected row.
# Styling the item takes that painting away from the style and gives a flat band.
_TABLE_STYLE = """
QTableWidget::item:selected {
    background-color: palette(highlight);
    color: palette(highlighted-text);
}
"""


class AddServiceDialog(QDialog):
    """Picks services to add to the control list.

    Lists every service installed on the machine, filtered by a search box and by
    per-row dismissals. Dismissals live only as long as the dialog: they are a way
    to clear clutter while searching, not a saved preference.
    """

    def __init__(self, controller, existing_names: Set[str], refresh_seconds: float, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add Service")
        self.resize(700, 500)

        self._controller = controller
        self._existing_names = set(existing_names)
        self._all_services: List[InstalledService] = []
        self._dismissed: Set[str] = set()
        self._rows: List[InstalledService] = []
        self._load_worker = None
        self._loading = False

        self.services_to_add: List[ServiceConfig] = []

        self._build_ui()

        self.refresh_timer = QTimer(self)
        # 0 disables auto-refresh; the Refresh button still works.
        if refresh_seconds > 0:
            self.refresh_timer.setInterval(int(refresh_seconds * 1000))
            self.refresh_timer.timeout.connect(self._start_load)
            self.refresh_timer.start()

        self._start_load()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter services…")
        # Qt draws its own clear ("x") button inside the field.
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._rebuild_table)
        layout.addWidget(self.filter_edit)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Service", "Service Name", ""])
        self.table.horizontalHeader().setSectionResizeMode(
            _DISMISS_COL, QHeaderView.ResizeMode.ResizeToContents
        )
        self.table.verticalHeader().setVisible(False)
        # Qt bolds the header section above the current cell; there is nothing
        # a column heading needs to say about which row is selected.
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setStyleSheet(_TABLE_STYLE)
        self.table.setItemDelegate(NoFocusRectDelegate(self.table))
        elide_instead_of_wrapping(self.table)
        make_columns_resizable(
            self.table,
            elastic_column=_DISPLAY_COL,
            widths={_NAME_COL: _NAME_COLUMN_WIDTH},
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
        # Close is the only button here that cannot change the list, so it is the
        # safe thing for a stray Enter to land on.
        self.close_button.setFocus()

    def _start_load(self) -> None:
        # Guarded synchronously rather than via isRunning(): a just-started QThread
        # briefly reports not-running, which would let a second enumeration through.
        if self._loading:
            return
        self._loading = True
        # Deliberately not disabled while loading: Qt moves focus off a widget it
        # disables, so clicking Refresh used to bounce the focus to Close. The
        # _loading guard above already makes a second click a no-op.
        self.status_label.setText("Scanning…")

        worker = ActionWorker(self._controller.list_installed_services)
        worker.action_finished.connect(self._on_services_loaded)
        self._load_worker = worker
        worker.start()

    def _on_services_loaded(self, result) -> None:
        self._loading = False

        if isinstance(result, Exception):
            self.status_label.setText(f"Could not list services: {result}")
            return

        self.status_label.setText("")
        self._all_services = list(result)
        self._rebuild_table()

    def _rebuild_table(self) -> None:
        selected_name = self._selected_service_name()
        needle = self.filter_edit.text().strip().lower()

        self._rows = [
            svc for svc in self._all_services
            if svc.name not in self._dismissed and self._matches(svc, needle)
        ]

        # Rebuilding clears the selection row by row; suppress the churn and settle
        # the button states once at the end.
        self.table.blockSignals(True)
        self.table.setRowCount(len(self._rows))
        for row, svc in enumerate(self._rows):
            already_added = svc.name in self._existing_names

            display_item = QTableWidgetItem(svc.display_name)
            name_item = QTableWidgetItem(svc.name)
            for item in (display_item, name_item):
                if already_added:
                    item.setFlags(Qt.ItemFlag.NoItemFlags)
                    item.setToolTip("Already in the control list")
            self.table.setItem(row, _DISPLAY_COL, display_item)
            self.table.setItem(row, _NAME_COL, name_item)

            dismiss_button = QPushButton()
            dismiss_button.setObjectName("dismiss_button")
            dismiss_button.setIcon(
                line_icon(
                    "dismiss",
                    self.palette().color(QPalette.ColorRole.Text),
                    ratio=self.devicePixelRatio(),
                )
            )
            dismiss_button.setToolTip("Hide this service from the list")
            dismiss_button.setFixedWidth(_DISMISS_BUTTON_WIDTH)
            # A button that paints its own background would cover the row
            # highlight; only the glyph is drawn, so the highlight runs through.
            dismiss_button.setStyleSheet(ICON_BUTTON_STYLE)
            dismiss_button.clicked.connect(lambda _, n=svc.name: self._on_dismiss_clicked(n))
            self.table.setCellWidget(row, _DISMISS_COL, dismiss_button)
        self.table.blockSignals(False)

        # Clear first, then put the selection back only if that service is still
        # on screen. Left alone, the highlight stays on the position the old row
        # held and lands on whichever service now occupies it.
        self._clear_selection()
        if selected_name is not None:
            self._reselect(selected_name)
        self._update_button_states()

    @staticmethod
    def _matches(svc: InstalledService, needle: str) -> bool:
        if not needle:
            return True
        return needle in svc.display_name.lower() or needle in svc.name.lower()

    def _selected_service_name(self) -> Optional[str]:
        row = self.table.currentRow()
        if row < 0 or row >= len(self._rows):
            return None
        if not self.table.selectionModel().isRowSelected(row):
            return None
        return self._rows[row].name

    def _clear_selection(self) -> None:
        self.table.clearSelection()
        # The current cell outlives the selection and would be restored as one by
        # a later keypress, so it goes too.
        self.table.setCurrentCell(-1, -1)

    def _reselect(self, name: str) -> None:
        """Restore the selection after a rebuild, so an auto-refresh doesn't yank
        the row out from under the user mid-click."""
        for row, svc in enumerate(self._rows):
            if svc.name == name:
                self.table.selectRow(row)
                return

    def _on_dismiss_clicked(self, name: str) -> None:
        self._dismissed.add(name)
        self._rebuild_table()

    def _addable_rows(self) -> List[InstalledService]:
        return [svc for svc in self._rows if svc.name not in self._existing_names]

    def _update_button_states(self) -> None:
        self.add_button.setEnabled(self._selected_addable_service() is not None)
        self.add_all_button.setEnabled(bool(self._addable_rows()))

    def _selected_addable_service(self) -> Optional[InstalledService]:
        name = self._selected_service_name()
        if name is None or name in self._existing_names:
            return None
        return next((svc for svc in self._rows if svc.name == name), None)

    @staticmethod
    def _to_service_config(svc: InstalledService) -> ServiceConfig:
        return ServiceConfig(name=svc.name, display_name=svc.display_name)

    def _on_add_clicked(self) -> None:
        svc = self._selected_addable_service()
        if svc is None:
            return
        self.services_to_add = [self._to_service_config(svc)]
        self.accept()

    def _on_add_all_clicked(self) -> None:
        addable = self._addable_rows()
        if not addable:
            return
        self.services_to_add = [self._to_service_config(svc) for svc in addable]
        self.accept()

    def keyPressEvent(self, event) -> None:
        """Esc clears the selection rather than closing the dialog.

        This is a dialog you search in, and Esc is the reflex for "undo what I
        just picked". QDialog's default would reject the whole dialog and throw
        the filter and the dismissed rows away with it; Close and the window's X
        are the ways out."""
        if event.key() == Qt.Key.Key_Escape:
            self._clear_selection()
            event.accept()
            return
        super().keyPressEvent(event)

    def done(self, result: int) -> None:
        """Both accept() and reject() land here — closeEvent does not fire for a
        dialog dismissed by button, so the timer and worker are cleaned up here."""
        self.refresh_timer.stop()
        if self._load_worker is not None and self._load_worker.isRunning():
            self._load_worker.wait(_WORKER_SHUTDOWN_WAIT_MS)
        super().done(result)
