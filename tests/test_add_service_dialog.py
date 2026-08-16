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
