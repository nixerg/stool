"""What both Add dialogs are before they are pickers of anything in particular.

A filter box over a scanned-and-rescanned table, per-row dismissal that lasts
as long as the dialog, selection that survives an auto-refresh, Add / Add all /
Refresh / Close, Esc clearing the selection rather than closing. That
machinery lives here once; each concrete dialog supplies the columns, the
notion of one row's identity, and how a picked row becomes a config entry.
"""

from typing import Any, Callable, Hashable, List, Optional, Set

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLineEdit,
    QLabel,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
)

from ui.icons import ICON_BUTTON_STYLE, line_icon
from ui.tables import NoFocusRectDelegate, elide_instead_of_wrapping
from worker import ActionWorker

# How long to wait for an in-flight enumeration to finish when the dialog closes.
_WORKER_SHUTDOWN_WAIT_MS = 3000

_DISMISS_BUTTON_WIDTH = 28

# The native styles paint a selected row cell by cell, each with its own accent
# bar down its left edge, which reads as stripes rather than one selected row.
# Styling the item takes that painting away from the style and gives a flat band.
_TABLE_STYLE = """
QTableWidget::item:selected {
    background-color: palette(highlight);
    color: palette(highlighted-text);
}
"""


class PickerDialog(QDialog):
    """The machinery shared by the two Add dialogs; see the module docstring.

    Subclasses assign their own state AFTER calling super().__init__(): a
    shiboken-backed object has nowhere to put Python attributes until Qt's
    __init__ has run. That is safe because the hooks are first reached when the
    scan result arrives — a queued signal, deliverable only once an event loop
    runs — or when the user interacts, both strictly after the constructor
    returns."""

    def __init__(
        self,
        title: str,
        size: tuple,
        placeholder: str,
        noun: str,
        scan: Callable[[], list],
        refresh_seconds: float,
        parent=None,
    ):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(*size)

        self._scan = scan
        # "service" / "process": the one word by which the dialog says what it
        # could not list and what a dismissed row hides.
        self._noun = noun
        self._all_items: List[Any] = []
        # Dismissals last only as long as the dialog: they clear clutter while
        # searching, they are not a saved preference.
        self._dismissed: Set[Hashable] = set()
        self._rows: List[Any] = []
        self._load_worker = None
        self._loading = False

        # What Add and Add all chose, as config entries. The concrete dialogs
        # expose it under their long-standing names.
        self.to_add: List[Any] = []

        self._build_ui(placeholder)

        self.refresh_timer = QTimer(self)
        # 0 disables auto-refresh; the Refresh button still works.
        if refresh_seconds > 0:
            self.refresh_timer.setInterval(int(refresh_seconds * 1000))
            self.refresh_timer.timeout.connect(self._start_load)
            self.refresh_timer.start()

        self._start_load()

    # -- subclass contract --
    # Each hook below is one decision the two dialogs genuinely differ on;
    # everything else above them is shared machinery.

    def _setup_columns(self, table: QTableWidget) -> None:
        """Headers, resize modes and starting widths."""
        raise NotImplementedError

    def _fill_row(self, row: int, item) -> None:
        """Build every cell of one row, including its dismiss button."""
        raise NotImplementedError

    def _matches(self, item, needle: str) -> bool:
        raise NotImplementedError

    def _identity_of(self, item) -> Hashable:
        """What makes one row this row: a service name, or a PID."""
        raise NotImplementedError

    def _is_addable(self, item) -> bool:
        raise NotImplementedError

    def _configs_for(self, items: List[Any]) -> List[Any]:
        """Turn chosen rows into config entries. Add all hands over every
        addable row at once, so this is also where per-row duplicates collapse."""
        raise NotImplementedError

    def _usable(self, items: List[Any]) -> List[Any]:
        """Drop scan results that would only confuse the table. Default: all of
        them are usable."""
        return items

    # -- construction --

    def _build_ui(self, placeholder: str) -> None:
        layout = QVBoxLayout(self)

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText(placeholder)
        # Qt draws its own clear ("x") button inside the field.
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._rebuild_table)
        layout.addWidget(self.filter_edit)

        self.table = QTableWidget(0, 0)
        self._setup_columns(self.table)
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
        # Close is the only button here that cannot change the list, so it is
        # the safe thing for a stray Enter to land on.
        self.close_button.setFocus()

    def _make_dismiss_button(self, identity: Hashable) -> QPushButton:
        button = QPushButton()
        button.setObjectName("dismiss_button")
        button.setIcon(
            line_icon(
                "dismiss",
                self.palette().color(QPalette.ColorRole.Text),
                ratio=self.devicePixelRatio(),
            )
        )
        button.setToolTip(f"Hide this {self._noun} from the list")
        button.setFixedWidth(_DISMISS_BUTTON_WIDTH)
        # A button that paints its own background would cover the row
        # highlight; only the glyph is drawn, so the highlight runs through.
        button.setStyleSheet(ICON_BUTTON_STYLE)
        button.clicked.connect(lambda _, i=identity: self._on_dismiss_clicked(i))
        return button

    # -- scanning --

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

        worker = ActionWorker(self._scan)
        worker.action_finished.connect(self._on_scan_loaded)
        self._load_worker = worker
        worker.start()

    def _on_scan_loaded(self, result) -> None:
        self._loading = False

        if isinstance(result, Exception):
            self.status_label.setText(f"Could not list {self._noun}s: {result}")
            return

        self.status_label.setText("")
        self._all_items = self._usable(list(result))
        self._rebuild_table()

    # -- the table --

    def _rebuild_table(self) -> None:
        selected_id = self._selected_id()
        needle = self.filter_edit.text().strip().lower()

        self._rows = [
            item for item in self._all_items
            if self._identity_of(item) not in self._dismissed and self._matches(item, needle)
        ]

        # Rebuilding clears the selection row by row; suppress the churn and settle
        # the button states once at the end.
        self.table.blockSignals(True)
        self.table.setRowCount(len(self._rows))
        for row, item in enumerate(self._rows):
            self._fill_row(row, item)
        self.table.blockSignals(False)

        # Clear first, then put the selection back only if that item is still
        # on screen. Left alone, the highlight stays on the position the old row
        # held and lands on whichever item now occupies it.
        self._clear_selection()
        if selected_id is not None:
            self._reselect(selected_id)
        self._update_button_states()

    # -- selection --

    def _selected_id(self) -> Optional[Hashable]:
        row = self.table.currentRow()
        if row < 0 or row >= len(self._rows):
            return None
        if not self.table.selectionModel().isRowSelected(row):
            return None
        return self._identity_of(self._rows[row])

    def _clear_selection(self) -> None:
        self.table.clearSelection()
        # The current cell outlives the selection and would be restored as one by
        # a later keypress, so it goes too.
        self.table.setCurrentCell(-1, -1)

    def _reselect(self, identity: Hashable) -> None:
        """Restore the selection after a rebuild, so an auto-refresh doesn't yank
        the row out from under the user mid-click."""
        for row, item in enumerate(self._rows):
            if self._identity_of(item) == identity:
                self.table.selectRow(row)
                return

    # -- adding --

    def _addable_rows(self) -> List[Any]:
        return [item for item in self._rows if self._is_addable(item)]

    def _update_button_states(self) -> None:
        self.add_button.setEnabled(self._selected_addable_item() is not None)
        self.add_all_button.setEnabled(bool(self._addable_rows()))

    def _selected_addable_item(self) -> Optional[Any]:
        selected_id = self._selected_id()
        if selected_id is None:
            return None
        item = next(
            (it for it in self._rows if self._identity_of(it) == selected_id), None
        )
        if item is None or not self._is_addable(item):
            return None
        return item

    def _on_dismiss_clicked(self, identity: Hashable) -> None:
        self._dismissed.add(identity)
        self._rebuild_table()

    def _on_add_clicked(self) -> None:
        item = self._selected_addable_item()
        if item is None:
            return
        self.to_add = self._configs_for([item])
        self.accept()

    def _on_add_all_clicked(self) -> None:
        configs = self._configs_for(self._addable_rows())
        if not configs:
            return
        self.to_add = configs
        self.accept()

    # -- ways out --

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
