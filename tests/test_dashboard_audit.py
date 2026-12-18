"""Dashboard regressions using isolated storage and real Qt widgets."""

from unittest.mock import MagicMock

import pytest
import threading
from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QDialog, QLabel, QPushButton

from core import storage
from core.services import HistoryService
from ui.components import CardsView
from ui.controllers.history_controller import HistoryController


@pytest.fixture
def history(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", str(tmp_path / "history.db"))
    storage.init_db()
    view = CardsView()
    controller = HistoryController(HistoryService(), view.cards_layout)
    yield controller
    view.deleteLater()


def test_pinned_delete_keeps_the_card_and_selection(history):
    item = storage.add_item("text", "pinned clip")
    storage.toggle_pin(item)
    history.reload()
    history.on_card_clicked(item, Qt.KeyboardModifier.ControlModifier)
    history.on_delete(item)
    assert storage.get_item_by_id(item)
    assert item in history.cards and item in history.selected_ids


def test_collection_search_and_tag_filters_are_combined(history):
    coll = storage.create_collection("Work")
    expected = storage.add_item("text", "matching project")
    wrong_text = storage.add_item("text", "another project")
    wrong_tag = storage.add_item("text", "matching untagged")
    outside = storage.add_item("text", "matching outside")
    for item in (expected, wrong_text, wrong_tag):
        storage.move_to_collection(item, coll)
    for item in (expected, wrong_text, outside):
        storage.add_tag(item, "work")
    history.filter_by_collection(coll)
    history.filter_by_tag("work")
    history.on_search_text_changed("matching")
    assert set(history.cards) == {expected}


@pytest.mark.parametrize("kind", ["text", "image", "video"])
def test_live_captures_respect_the_current_collection(history, kind):
    coll = storage.create_collection("Work")
    history.filter_by_collection(coll)
    item = storage.add_item(kind, f"outside-{kind}")
    getattr(history, f"on_{kind}_captured")(item, f"outside-{kind}")
    assert not history.cards


def test_live_capture_respects_search_and_tag(history):
    history.filter_by_tag("work")
    history.on_search_text_changed("matching")
    wrong = storage.add_item("text", "unrelated")
    history.on_text_captured(wrong, "unrelated")
    assert not history.cards
    matching = storage.add_item("text", "matching clip")
    storage.add_tag(matching, "work")
    history.on_text_captured(matching, "matching clip")
    assert set(history.cards) == {matching}


def test_deleting_a_loaded_row_does_not_skip_the_next_page(history):
    ids = {storage.add_item("text", f"clip {i}") for i in range(65)}
    history.reload()
    removed = next(iter(history.cards))
    history.on_delete(removed)
    history.load_more()
    history.load_more()
    assert set(history.cards) == ids - {removed}


def test_refresh_preserves_selection_and_keyboard_focus(history):
    item = storage.add_item("text", "selected clip")
    history.reload()
    history.on_card_clicked(item, Qt.KeyboardModifier.ControlModifier)
    history.set_card_focus(history._visible_cards(), 0)
    history.refresh_item(item)
    assert history.selected_ids == {item}
    assert history.cards[item].property("selected") == "true"
    assert history.cards[item].property("focused") == "true"


def test_tag_actions_update_the_card_after_storage_succeeds(history):
    from ui.widgets.tag_chip import TagChip

    item = storage.add_item("text", "tagged clip")
    history.reload()
    history.on_tag_added(item, "work")
    history.on_tag_added(item, "work")
    chips = history.cards[item]._tag_row.findChildren(TagChip)
    assert [chip.tag for chip in chips] == ["#work"]
    history.on_tag_removed(item, "work")
    assert history.cards[item]._tag_row._chip_row.count() == 1  # stretch only


def test_history_limit_applies_to_storage_outside_the_active_filter(history):
    coll = storage.create_collection("Empty collection")
    ids = [storage.add_item("text", f"clip {i}") for i in range(65)]
    storage.toggle_pin(ids[0])
    storage.mark_secret(ids[1], True)
    history.filter_by_collection(coll)
    history.enforce_history_limit(3)
    items = storage.get_all_items(limit=100)
    assert (
        len([i for i in items if not i["is_pinned"] and not i["is_secret"]])
        == 3
    )
    assert storage.get_item_by_id(ids[0]) and storage.get_item_by_id(ids[1])


def test_manual_reorder_survives_reload(history):
    for i in range(3):
        storage.add_item("text", f"clip {i}")
    history.reload()
    view = history._cards_layout.parentWidget().cards_view
    before = [card.item_id for card in history._visible_cards()]
    history.on_card_reordered(before[-1], before[0], view)
    expected = [before[-1], *before[:-1]]
    assert [card.item_id for card in history._visible_cards()] == expected
    history.reload()
    assert [card.item_id for card in history._visible_cards()] == expected


def test_clip_previews_render_literal_text(history):
    item = storage.add_item("text", "<b>literal clip</b>")
    history.reload()
    label = history.cards[item].findChild(QLabel, "ItemText")
    assert label.textFormat() == Qt.TextFormat.PlainText


def test_stealth_mode_does_not_expose_a_hidden_locked_dashboard(
    mock_dashboard,
):
    mock_dashboard.security_controller.lock()
    mock_dashboard._set_stealth(True)
    assert mock_dashboard.isHidden()


def test_purge_worker_records_failure_instead_of_raising(qapp):
    from ui.purge_easter_egg import _PurgeWorker

    worker = _PurgeWorker(MagicMock(side_effect=OSError("disk failure")))
    worker.run()
    assert isinstance(worker.error, OSError)


def test_purge_does_not_accept_while_a_worker_is_running(qapp):
    from ui.purge_easter_egg import PurgeEasterEggDialog

    dialog = PurgeEasterEggDialog(lambda: None)
    dialog._worker = MagicMock()
    dialog._worker.isRunning.return_value = True
    dialog._safe_close()
    assert dialog.result() != QDialog.DialogCode.Accepted
    dialog.reject()
    dialog.deleteLater()


@pytest.mark.parametrize("failure", [False, True])
def test_purge_stays_responsive_and_waits_for_real_completion(qapp, failure):
    from ui.purge_easter_egg import PurgeEasterEggDialog

    ready, release = threading.Event(), threading.Event()
    responsive = []

    def work():
        ready.set()
        assert release.wait(3), "The GUI blocked while waiting for purge"
        if failure:
            raise OSError("database write failed")

    dialog = PurgeEasterEggDialog(work)
    dialog._T_PURGE_START = 0
    dialog._T_DONE_LABEL = 5
    dialog._T_FADE_OUT = 10
    dialog._FADE_OUT_MS = 1

    def heartbeat():
        if not ready.is_set() or release.is_set():
            return
        dialog._show_done_label()
        assert "Purge Complete" not in dialog.sub_caption.text()
        dialog.reject()
        dialog.close()
        assert dialog.isVisible()
        responsive.append(True)
        release.set()

    timer = QTimer()
    timer.timeout.connect(heartbeat)
    timer.start(20)
    try:
        result = dialog.exec()
        assert responsive and not dialog._worker.isRunning()
        assert result == (
            QDialog.DialogCode.Rejected
            if failure
            else QDialog.DialogCode.Accepted
        )
        assert bool(dialog.error) is failure
    finally:
        release.set()
        timer.stop()
        dialog.deleteLater()


def test_new_capture_and_pin_keep_pinned_items_first(history):
    pinned = storage.add_item("text", "pinned")
    storage.toggle_pin(pinned)
    history.reload()
    fresh = storage.add_item("text", "fresh")
    history.on_text_captured(fresh, "fresh")
    assert [c.item_id for c in history._visible_cards()] == [pinned, fresh]
    history.on_pin(pinned)
    assert [c.item_id for c in history._visible_cards()] == [
        pinned,
        fresh,
    ]  # most recently changed


def test_live_capture_and_delete_preserve_the_focused_item(history):
    _ = [storage.add_item("text", f"clip {i}") for i in range(3)]
    history.reload()
    focused = history._visible_cards()[1].item_id
    history.set_card_focus(history._visible_cards(), 1)
    fresh = storage.add_item("text", "fresh")
    history.on_text_captured(fresh, "fresh")
    assert history._visible_cards()[history._focused_idx].item_id == focused
    history.on_delete(fresh)
    assert history._visible_cards()[history._focused_idx].item_id == focused


def test_incoming_sync_respects_filters(mock_dashboard):
    coll = storage.create_collection("Selected collection")
    mock_dashboard.history_controller.filter_by_collection(coll)
    item = storage.add_item("text", "outside collection")
    mock_dashboard._on_sync_item_received(item, "outside collection")
    assert not mock_dashboard.history_controller.cards


def test_saved_network_settings_reach_the_sync_controller(
    mock_dashboard, monkeypatch
):
    settings = dict(
        mock_dashboard._settings,
        api_enabled=True,
        api_port=12345,
        api_token="updated-token",
    )
    dialog = MagicMock()
    dialog.exec.return_value = True
    monkeypatch.setattr("ui.dashboard.SettingsDialog", lambda parent: dialog)
    monkeypatch.setattr(
        "ui.dashboard.prepare_dialog_for_current_workspace",
        lambda dialog: None,
    )
    monkeypatch.setattr("ui.dashboard.load_settings", lambda: settings)
    mock_dashboard._open_settings()
    assert mock_dashboard.sync_controller._settings is settings


def test_child_interactions_reset_dashboard_auto_lock(
    mock_dashboard, monkeypatch
):
    activity = MagicMock()
    monkeypatch.setattr(mock_dashboard, "_reset_auto_lock", activity)
    child = QPushButton("Child action", mock_dashboard)
    QTest.mouseClick(child, Qt.MouseButton.LeftButton)
    assert activity.called


def test_sidebar_collection_counts_follow_history_changes(mock_dashboard):
    coll = storage.create_collection("Work")
    item = storage.add_item("text", "collected clip")
    storage.move_to_collection(item, coll)
    mock_dashboard.history_controller.reload()
    labels = [
        mock_dashboard.collections_list.item(i).text()
        for i in range(mock_dashboard.collections_list.count())
    ]
    assert "📁 Work (1)" in labels
    mock_dashboard.history_controller.on_delete(item)
    labels = [
        mock_dashboard.collections_list.item(i).text()
        for i in range(mock_dashboard.collections_list.count())
    ]
    assert "📁 Work (0)" in labels


@pytest.mark.parametrize("query", ["%", "_", "\\"])
def test_search_metacharacters_are_literal(history, query):
    expected = storage.add_item("text", f"literal {query} clip")
    storage.add_item("text", "another clip")
    history.on_search_text_changed(query)
    assert set(history.cards) == {expected}


def test_recaptured_clip_returns_to_top_after_manual_reorder(history):
    ids = [storage.add_item("text", f"clip {i}") for i in range(4)]
    for index, item in enumerate(ids):
        storage.update_sort_order(item, index)
    history.reload()
    recaptured = ids[-1]
    storage.add_item("text", "clip 3")
    history.on_text_captured(recaptured, "clip 3")
    assert history._visible_cards()[0].item_id == recaptured
    history.reload()
    assert history._visible_cards()[0].item_id == recaptured


def test_rename_collection_collision_preserves_both_collections(
    mock_dashboard, monkeypatch
):
    from PyQt6.QtWidgets import QInputDialog

    first = storage.create_collection("First")
    second = storage.create_collection("Second")
    monkeypatch.setattr(
        QInputDialog, "getText", lambda *a, **kw: ("Second", True)
    )
    messages = []
    mock_dashboard.collection_controller.status_message.connect(
        messages.append
    )
    mock_dashboard.collection_controller.prompt_rename_collection(first)
    assert storage.get_collection_by_id(first)["name"] == "First"
    assert storage.get_collection_by_id(second)["name"] == "Second"
    assert any("Could not rename" in message for message in messages)


def test_reordering_the_first_page_preserves_unloaded_items(history):
    for i in range(65):
        storage.add_item("text", f"clip {i}")
    history.reload()
    view = history._cards_layout.parentWidget().cards_view
    before = [card.item_id for card in history._visible_cards()]
    unseen = [item["id"] for item in storage.get_all_items(limit=-1)][
        len(before):
    ]
    history.on_card_reordered(before[-1], before[0], view)
    expected = [before[-1], *before[:-1], *unseen]
    history.reload()
    while not history._exhausted:
        history.load_more()
    assert [card.item_id for card in history._visible_cards()] == expected


def test_inline_tag_only_search_includes_media(history):
    text = storage.add_item("text", "tagged text")
    image = storage.add_item("image", "/missing/image.png")
    storage.add_item("text", "untagged text")
    for item in (text, image):
        storage.add_tag(item, "work")
    history.on_search_text_changed("#WORK")
    assert set(history.cards) == {text, image}
    history.on_search_text_changed("")
    assert len(history.cards) == 3


def test_inline_text_and_tag_search_and_live_updates(history):
    expected = storage.add_item("text", "python project")
    other = storage.add_item("text", "other language")
    for item in (expected, other):
        storage.add_tag(item, "code")
    history.on_search_text_changed("python #code")
    assert set(history.cards) == {expected}
    fresh = storage.add_item("text", "python tutorial")
    history.on_text_captured(fresh, "python tutorial")
    assert fresh not in history.cards
    storage.add_tag(fresh, "code")
    history.on_text_captured(fresh, "python tutorial")
    assert set(history.cards) == {expected, fresh}


def test_find_shortcut_selects_the_existing_query(mock_dashboard):
    mock_dashboard.search_box.setText("existing query")
    mock_dashboard.find_shortcut.activated.emit()
    assert mock_dashboard.search_box.selectedText() == "existing query"
