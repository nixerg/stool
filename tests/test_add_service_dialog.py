import os

import pytest

QT_AVAILABLE = True
try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QDialog, QPushButton
except Exception:
    QT_AVAILABLE = False

from config import ServiceConfig
from service_manager import InstalledService


@pytest.fixture(autouse=True)
def _qapp():
    if not QT_AVAILABLE:
        pytest.skip("PySide6 not importable in this environment")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    yield app


_DISPLAY_COL, _NAME_COL, _DISMISS_COL = 0, 1, 2


class StubController:
    def __init__(self, services=None, error=None):
        self.installed = services if services is not None else [
            InstalledService(name="Alpha", display_name="Alpha Service"),
            InstalledService(name="Beta", display_name="Beta Service"),
            InstalledService(name="Spooler", display_name="Print Spooler"),
        ]
        self.error = error
        self.list_calls = 0

    def list_installed_services(self):
        self.list_calls += 1
        if self.error is not None:
            raise self.error
        return list(self.installed)


def make_dialog(qtbot, controller=None, existing_names=(), refresh_seconds=0):
    from ui.add_service_dialog import AddServiceDialog

    controller = controller or StubController()
    dialog = AddServiceDialog(controller, set(existing_names), refresh_seconds)
    qtbot.addWidget(dialog)
    qtbot.waitUntil(lambda: controller.list_calls >= 1, timeout=2000)
    return dialog


def displayed_names(dialog):
    return [
        dialog.table.item(row, _NAME_COL).text()
        for row in range(dialog.table.rowCount())
    ]


def wait_for_rows(qtbot, dialog, count):
    qtbot.waitUntil(lambda: dialog.table.rowCount() == count, timeout=2000)


def test_dialog_lists_every_installed_service(qtbot):
    dialog = make_dialog(qtbot)

    wait_for_rows(qtbot, dialog, 3)
    assert displayed_names(dialog) == ["Alpha", "Beta", "Spooler"]
    assert dialog.table.item(2, _DISPLAY_COL).text() == "Print Spooler"


def test_filter_edit_has_a_clear_button(qtbot):
    dialog = make_dialog(qtbot)

    assert dialog.filter_edit.isClearButtonEnabled() is True


def test_typing_in_filter_narrows_the_list(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)

    dialog.filter_edit.setText("Beta")

    assert displayed_names(dialog) == ["Beta"]


def test_filter_is_case_insensitive(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)

    dialog.filter_edit.setText("bEtA")

    assert displayed_names(dialog) == ["Beta"]


def test_filter_matches_display_name_as_well_as_service_name(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)

    dialog.filter_edit.setText("Print")

    assert displayed_names(dialog) == ["Spooler"]


def test_clearing_the_filter_restores_the_full_list(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)
    dialog.filter_edit.setText("Beta")

    dialog.filter_edit.clear()

    assert displayed_names(dialog) == ["Alpha", "Beta", "Spooler"]


def test_dismiss_button_removes_the_row(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)

    dialog.table.cellWidget(1, _DISMISS_COL).click()

    assert displayed_names(dialog) == ["Alpha", "Spooler"]


def test_dismissed_service_stays_hidden_when_the_filter_changes(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)
    dialog.table.cellWidget(1, _DISMISS_COL).click()

    dialog.filter_edit.setText("e")
    dialog.filter_edit.clear()

    assert displayed_names(dialog) == ["Alpha", "Spooler"]


def test_dismissed_service_stays_hidden_after_a_refresh(qtbot):
    controller = StubController()
    dialog = make_dialog(qtbot, controller)
    wait_for_rows(qtbot, dialog, 3)
    dialog.table.cellWidget(1, _DISMISS_COL).click()

    dialog.refresh_button.click()
    qtbot.waitUntil(lambda: controller.list_calls >= 2, timeout=2000)

    assert displayed_names(dialog) == ["Alpha", "Spooler"]


def test_refresh_reapplies_the_active_filter(qtbot):
    controller = StubController()
    dialog = make_dialog(qtbot, controller)
    wait_for_rows(qtbot, dialog, 3)
    dialog.filter_edit.setText("Alpha")

    dialog.refresh_button.click()
    qtbot.waitUntil(lambda: controller.list_calls >= 2, timeout=2000)

    assert displayed_names(dialog) == ["Alpha"]


def test_refresh_picks_up_newly_installed_services(qtbot):
    controller = StubController()
    dialog = make_dialog(qtbot, controller)
    wait_for_rows(qtbot, dialog, 3)

    controller.installed.append(InstalledService(name="Gamma", display_name="Gamma Service"))
    dialog.refresh_button.click()

    wait_for_rows(qtbot, dialog, 4)
    assert "Gamma" in displayed_names(dialog)


def test_already_added_service_is_shown_but_not_selectable(qtbot):
    dialog = make_dialog(qtbot, existing_names=["Beta"])
    wait_for_rows(qtbot, dialog, 3)

    beta_item = dialog.table.item(1, _DISPLAY_COL)
    assert beta_item.text() == "Beta Service"
    assert bool(beta_item.flags() & Qt.ItemFlag.ItemIsSelectable) is False
    assert bool(beta_item.flags() & Qt.ItemFlag.ItemIsEnabled) is False


def test_selecting_an_already_added_service_leaves_add_disabled(qtbot):
    dialog = make_dialog(qtbot, existing_names=["Beta"])
    wait_for_rows(qtbot, dialog, 3)

    dialog.table.selectRow(1)

    assert dialog.add_button.isEnabled() is False


def test_add_button_is_disabled_until_a_row_is_selected(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)

    assert dialog.add_button.isEnabled() is False

    dialog.table.selectRow(0)

    assert dialog.add_button.isEnabled() is True


def test_add_button_accepts_with_the_selected_service(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)
    dialog.table.selectRow(2)

    dialog.add_button.click()

    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.services_to_add == [
        ServiceConfig(name="Spooler", display_name="Print Spooler")
    ]


def test_add_all_accepts_with_every_visible_service(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)

    dialog.add_all_button.click()

    assert [svc.name for svc in dialog.services_to_add] == ["Alpha", "Beta", "Spooler"]


def test_add_all_only_adds_services_matching_the_filter(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)
    dialog.filter_edit.setText("Service")

    dialog.add_all_button.click()

    assert [svc.name for svc in dialog.services_to_add] == ["Alpha", "Beta"]


def test_add_all_skips_dismissed_services(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)
    dialog.table.cellWidget(0, _DISMISS_COL).click()

    dialog.add_all_button.click()

    assert [svc.name for svc in dialog.services_to_add] == ["Beta", "Spooler"]


def test_add_all_skips_already_added_services(qtbot):
    dialog = make_dialog(qtbot, existing_names=["Beta"])
    wait_for_rows(qtbot, dialog, 3)

    dialog.add_all_button.click()

    assert [svc.name for svc in dialog.services_to_add] == ["Alpha", "Spooler"]


def test_add_all_is_disabled_when_nothing_addable_is_visible(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)

    dialog.filter_edit.setText("no such service")

    assert dialog.add_all_button.isEnabled() is False


def test_add_all_is_disabled_when_every_visible_service_is_already_added(qtbot):
    dialog = make_dialog(qtbot, existing_names=["Alpha", "Beta", "Spooler"])
    wait_for_rows(qtbot, dialog, 3)

    assert dialog.add_all_button.isEnabled() is False


def test_close_button_rejects_without_adding_anything(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)

    dialog.close_button.click()

    assert dialog.result() == QDialog.DialogCode.Rejected
    assert dialog.services_to_add == []


def test_enumeration_failure_is_reported_in_the_status_label(qtbot):
    controller = StubController(error=RuntimeError("access denied"))
    dialog = make_dialog(qtbot, controller)

    qtbot.waitUntil(lambda: "access denied" in dialog.status_label.text(), timeout=2000)
    assert dialog.table.rowCount() == 0


def test_dialog_recovers_when_a_later_refresh_succeeds(qtbot):
    controller = StubController(error=RuntimeError("access denied"))
    dialog = make_dialog(qtbot, controller)
    qtbot.waitUntil(lambda: "access denied" in dialog.status_label.text(), timeout=2000)

    controller.error = None
    dialog.refresh_button.click()

    wait_for_rows(qtbot, dialog, 3)
    assert dialog.status_label.text() == ""


def test_auto_refresh_reloads_on_the_configured_interval(qtbot):
    controller = StubController()
    dialog = make_dialog(qtbot, controller, refresh_seconds=0.1)

    qtbot.waitUntil(lambda: controller.list_calls >= 3, timeout=5000)
    assert dialog.refresh_timer.isActive() is True


def test_auto_refresh_interval_comes_from_config(qtbot):
    dialog = make_dialog(qtbot, refresh_seconds=25)

    assert dialog.refresh_timer.interval() == 25000


def test_zero_refresh_seconds_disables_auto_refresh(qtbot):
    controller = StubController()
    dialog = make_dialog(qtbot, controller, refresh_seconds=0)

    assert dialog.refresh_timer.isActive() is False
    qtbot.wait(150)
    assert controller.list_calls == 1


def test_auto_refresh_keeps_the_current_selection(qtbot):
    controller = StubController()
    dialog = make_dialog(qtbot, controller, refresh_seconds=0.1)
    wait_for_rows(qtbot, dialog, 3)
    dialog.table.selectRow(1)

    qtbot.waitUntil(lambda: controller.list_calls >= 3, timeout=5000)

    assert dialog.table.item(1, _NAME_COL).isSelected() is True
    assert dialog.add_button.isEnabled() is True


def test_overlapping_refreshes_are_skipped_while_one_is_in_flight(qtbot):
    import threading

    release = threading.Event()
    controller = StubController()
    original = controller.list_installed_services

    def blocking():
        release.wait(5)
        return original()

    controller.list_installed_services = blocking
    from ui.add_service_dialog import AddServiceDialog

    dialog = AddServiceDialog(controller, set(), 0)
    qtbot.addWidget(dialog)

    dialog.refresh_button.click()
    dialog.refresh_button.click()
    release.set()

    qtbot.waitUntil(lambda: dialog.table.rowCount() == 3, timeout=5000)
    assert controller.list_calls == 1


def test_dismiss_buttons_are_present_on_every_row(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)

    for row in range(3):
        assert isinstance(dialog.table.cellWidget(row, _DISMISS_COL), QPushButton)


# --- row highlight and Esc --------------------------------------------------


def render_table(dialog):
    """Paint the table into an image.

    Rendering is the only way to see this: the model reports every column of the
    row as selected either way — what was wrong is that an opaque cell widget
    painted over the highlight."""
    from PySide6.QtGui import QImage

    viewport = dialog.table.viewport()
    image = QImage(viewport.size(), QImage.Format.Format_ARGB32)
    image.fill(Qt.GlobalColor.white)
    viewport.render(image)
    return image


def cell_colors(dialog, image, row, col):
    """The colours across the horizontal middle of one cell."""
    rect = dialog.table.visualRect(dialog.table.model().index(row, col))
    y = rect.center().y()
    return [image.pixelColor(x, y).name() for x in range(rect.left(), rect.right() + 1)]


def background_color(colors):
    """The colour a cell is mostly painted in — text glyphs are the minority.

    Read out of the render rather than from the palette: an offscreen window is
    not the active one, so which palette group Qt highlights with varies."""
    from collections import Counter

    return Counter(colors).most_common(1)[0][0]


def test_selected_row_is_highlighted_across_every_column(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)
    dialog.show()
    qtbot.waitExposed(dialog)

    dialog.table.selectRow(1)
    image = render_table(dialog)

    selected = background_color(cell_colors(dialog, image, 1, _DISPLAY_COL))
    assert selected != background_color(cell_colors(dialog, image, 0, _DISPLAY_COL)), \
        "the selected row is not painted differently from an unselected one at all"

    # Mostly, not merely somewhere in the cell: an opaque button leaves a few
    # highlighted pixels either side of itself, which is the gap being fixed.
    for col in (_NAME_COL, _DISMISS_COL):
        assert background_color(cell_colors(dialog, image, 1, col)) == selected, \
            f"column {col} is not highlighted"


def test_unselected_rows_are_not_highlighted(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)
    dialog.show()
    qtbot.waitExposed(dialog)

    dialog.table.selectRow(1)
    image = render_table(dialog)

    selected = background_color(cell_colors(dialog, image, 1, _DISPLAY_COL))
    assert background_color(cell_colors(dialog, image, 0, _DISMISS_COL)) != selected


def test_dismiss_button_still_works_when_its_row_is_selected(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)

    dialog.table.selectRow(1)
    dialog.table.cellWidget(1, _DISMISS_COL).click()

    assert displayed_names(dialog) == ["Alpha", "Spooler"]


def test_escape_clears_the_selection_without_closing(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)
    dialog.show()
    qtbot.waitExposed(dialog)
    dialog.table.selectRow(1)
    finished = []
    dialog.finished.connect(finished.append)

    qtbot.keyClick(dialog, Qt.Key.Key_Escape)

    assert dialog.table.selectedItems() == []
    assert dialog.isVisible() is True
    assert finished == [], "Esc closed the dialog"


def test_escape_with_nothing_selected_still_leaves_the_dialog_open(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)
    dialog.show()
    qtbot.waitExposed(dialog)

    qtbot.keyClick(dialog, Qt.Key.Key_Escape)

    assert dialog.isVisible() is True


def test_escape_leaves_the_add_button_disabled_again(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)
    dialog.show()
    qtbot.waitExposed(dialog)
    dialog.table.selectRow(1)
    assert dialog.add_button.isEnabled() is True

    qtbot.keyClick(dialog, Qt.Key.Key_Escape)

    assert dialog.add_button.isEnabled() is False


def test_dismiss_button_is_a_line_icon_rather_than_a_glyph(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)

    button = dialog.table.cellWidget(0, _DISMISS_COL)

    assert button.text() == ""
    assert button.icon().isNull() is False


def test_the_selection_is_one_flat_band_with_no_accent_bar(qtbot):
    """The native styles mark each selected cell with a short accent bar down its
    left edge, so a selected row reads as a row of stripes rather than one band.

    The dismiss column is the one with no text in it, so every pixel across it is
    background: the accent colour must either fill it or be absent, never appear
    as a couple of pixels of bar."""
    from PySide6.QtGui import QColor

    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)
    dialog.show()
    qtbot.waitExposed(dialog)

    dialog.table.selectRow(1)
    image = render_table(dialog)

    accent = dialog.table.palette().highlight().color()
    colors = cell_colors(dialog, image, 1, _DISMISS_COL)
    accented = sum(1 for name in colors if _close_to(QColor(name), accent))

    assert accented == 0 or accented > len(colors) * 0.6, (
        f"the accent colour covers {accented} of {len(colors)} pixels — a bar, not a band"
    )


def _close_to(color, reference, tolerance=30):
    return all(
        abs(a - b) <= tolerance
        for a, b in zip(
            (color.red(), color.green(), color.blue()),
            (reference.red(), reference.green(), reference.blue()),
        )
    )


def test_filtering_out_the_selected_service_clears_the_selection(qtbot):
    """Otherwise the highlight is left behind on whichever row inherits that
    position, and the Add button acts on something you cannot see."""
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)
    dialog.table.selectRow(1)

    dialog.filter_edit.setText("Alpha")

    assert dialog.table.selectedItems() == []
    assert dialog.table.currentRow() == -1
    assert dialog.add_button.isEnabled() is False


def test_filtering_keeps_a_selection_that_still_matches(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)
    dialog.table.selectRow(1)

    dialog.filter_edit.setText("e")

    assert dialog.table.item(dialog.table.currentRow(), _NAME_COL).text() == "Beta"
    assert dialog.add_button.isEnabled() is True


def test_no_row_is_left_highlighted_after_the_selection_is_filtered_out(qtbot):
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)
    dialog.show()
    qtbot.waitExposed(dialog)
    dialog.table.selectRow(1)
    selected = background_color(cell_colors(dialog, render_table(dialog), 1, _DISMISS_COL))

    dialog.filter_edit.setText("Alpha")
    image = render_table(dialog)

    assert background_color(cell_colors(dialog, image, 0, _DISMISS_COL)) != selected


def test_dialog_header_does_not_bold_its_sections(qtbot):
    dialog = make_dialog(qtbot)

    assert dialog.table.horizontalHeader().highlightSections() is False


def test_the_table_paints_no_focus_rectangle(qtbot):
    """Same reason as the process dialog: row selection is the only highlight
    this table should draw."""
    from ui.tables import NoFocusRectDelegate

    dialog = make_dialog(qtbot)

    assert isinstance(dialog.table.itemDelegate(), NoFocusRectDelegate)


def test_the_service_name_column_is_draggable(qtbot):
    from PySide6.QtWidgets import QHeaderView

    dialog = make_dialog(qtbot)
    header = dialog.table.horizontalHeader()

    assert header.sectionResizeMode(_NAME_COL) == QHeaderView.ResizeMode.Interactive
    assert header.sectionResizeMode(_DISPLAY_COL) == QHeaderView.ResizeMode.Stretch


def test_the_dialog_opens_with_the_focus_on_close(qtbot):
    dialog = make_dialog(qtbot)
    dialog.show()
    qtbot.waitExposed(dialog)

    assert dialog.focusWidget() is dialog.close_button


def test_refreshing_does_not_bounce_the_focus_to_close(qtbot):
    """Qt moves focus off any widget it disables, so disabling Refresh for the
    duration of the scan handed the focus straight to Close."""
    dialog = make_dialog(qtbot)
    wait_for_rows(qtbot, dialog, 3)
    dialog.show()
    qtbot.waitExposed(dialog)
    dialog.refresh_button.setFocus()

    dialog.refresh_button.click()

    assert dialog.focusWidget() is dialog.refresh_button


def test_the_table_elides_rather_than_wrapping(qtbot):
    dialog = make_dialog(qtbot)

    assert dialog.table.wordWrap() is False
