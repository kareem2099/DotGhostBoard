"""
tests/test_lifecycle_performance.py
───────────────────────────────────
Regression tests covering the 10 clipboard-to-dashboard lifecycle fixes:
1. Polling avoids re-hashing unchanged images and stores text digests only.
2. Uninitialized Media Vault never triggers a 500 ms retry storm.
3. Vault recognition cache avoids per-copy SQLite scans yet sees DB writes.
4. Bounded auto-tagger, large-payload SecretDetector, and slim ItemCard RAM.
5. ghost.db WAL mode, performance indexes, and stat-cached settings I/O.
6. Incremental card layout sorting (no full widget teardown).
7. AppFilter fast-path without subprocess spam when unavailable.
8. Self-paste guards for PRIMARY middle-click and smart actions.
9. Duplicate QImage capture skips disk write-then-delete.
10. Unified max_history default across constants and settings.
"""

import json
import sqlite3
from unittest.mock import MagicMock

from PyQt6.QtCore import QMimeData
from PyQt6.QtGui import QColor, QImage
from PyQt6.QtWidgets import QVBoxLayout, QWidget

from core import media, storage
from core.clipboard import CaptureResult, ClipboardEvent, QtClipboardBackend
from core.constants import HISTORY_MAX_ITEMS
from core.security.auto_tagger import detect_tags
from core.security.detector import SecretDetector
from core.security.vault.repository import VaultRepository
from core.security.vault.service import VaultService
from core.services.history_service import HistoryService
from core.watcher import ClipboardWatcher
from ui.controllers.history_controller import HistoryController
from ui.settings import _io as settings_io
from ui.widgets.item_card import ItemCard


def test_polling_reuses_image_cache_key_and_hashes_text(
    qapp, tmp_path, monkeypatch
):
    monkeypatch.setattr(storage, "DB_PATH", str(tmp_path / "h.db"))
    monkeypatch.setattr(media, "CAPTURES_DIR", str(tmp_path))
    storage.init_db()

    clipboard = MagicMock()
    mime = QMimeData()
    clipboard.mimeData.return_value = mime
    image = QImage(16, 16, QImage.Format.Format_ARGB32)
    image.fill(QColor("teal"))
    mime.setImageData(image)
    clipboard.image.return_value = image

    backend = QtClipboardBackend()
    backend._clipboard = clipboard
    events = []
    backend.set_on_event(
        lambda ev: events.append(ev) or CaptureResult.ACCEPTED
    )

    sig_calls = 0
    orig_sig = QtClipboardBackend._image_signature

    def counting_sig(img):
        nonlocal sig_calls
        sig_calls += 1
        return orig_sig(img)

    monkeypatch.setattr(backend, "_image_signature", counting_sig)

    backend._check_clipboard()
    backend._check_clipboard()
    assert len(events) == 1
    assert sig_calls == 1

    # Once native dataChanged is observed, polling skips IPC image fetch.
    backend._native_data_changed_seen = True
    clipboard.image.reset_mock()
    backend._check_clipboard(force=False)
    clipboard.image.assert_not_called()

    # Text signature must store compact hash, never the raw payload string.
    huge_text = "x" * 100_000
    mime.clear()
    mime.setText(huge_text)
    backend._check_clipboard(force=True)
    assert huge_text not in str(backend._last_content)
    backend.stop()


def test_uninitialized_media_vault_does_not_retry_loop(
    mock_dashboard, monkeypatch
):
    dash = mock_dashboard
    monkeypatch.setattr(
        dash.security_service, "has_master_password", lambda: True
    )
    # Force Media Vault store missing and inbox unavailable.
    assert not dash.media_capture.store.path.exists()
    monkeypatch.setattr(
        type(dash.security_service.capture_inbox),
        "available",
        property(lambda self: False),
    )

    watcher = ClipboardWatcher(backend=MagicMock())
    dash.watcher = watcher
    dash.capture_controller.attach(watcher)
    image = QImage(8, 8, QImage.Format.Format_ARGB32)
    image.fill(QColor("navy"))

    result = watcher._on_clipboard_event(ClipboardEvent("image", image))
    assert result == CaptureResult.IGNORED
    assert watcher._vault_check_pending is True


def test_vault_recognition_caches_and_detects_external_db_writes(
    tmp_path, monkeypatch
):
    vault_path = str(tmp_path / "vault.db")
    repo = VaultRepository(db_path=vault_path)
    service = VaultService(repository=repo)
    service.unlock_with_key(b"K" * 32)
    service.add_secret("API", "my-super-secret-value")
    assert service.match_clipboard_secret("my-super-secret-value") is True

    calls = 0
    orig_page = repo.recognition_page

    def counting_page(*args, **kwargs):
        nonlocal calls
        calls += 1
        return orig_page(*args, **kwargs)

    monkeypatch.setattr(repo, "recognition_page", counting_page)

    # Cached hits should require zero SQLite queries.
    assert service.match_clipboard_secret("ordinary text") is False
    assert service.match_clipboard_secret("my-super-secret-value") is True
    assert calls == 0

    # External SQLite write must invalidate the cache automatically.
    with sqlite3.connect(vault_path) as conn:
        conn.execute("DELETE FROM vault_items")
    assert service.match_clipboard_secret("my-super-secret-value") is False
    assert calls > 0


def test_auto_tagger_and_secret_detector_handle_large_payloads():
    huge_json = '{"items": [' + ",".join(['"a"'] * 40_000) + "]}"
    assert len(huge_json) > 100_000
    assert "#json" not in detect_tags(huge_json)

    large_env = "DB_PASSWORD=UltraSecret99!\n" + ("PADDING=value\n" * 10_000)
    assert len(large_env) > 100_000
    assert SecretDetector().is_secret(large_env) is True


def test_item_card_reuses_tags_and_avoids_retaining_full_text(
    qapp, tmp_path, monkeypatch
):
    monkeypatch.setattr(storage, "DB_PATH", str(tmp_path / "cards.db"))
    storage.init_db()
    get_tags_mock = MagicMock(return_value=[])
    monkeypatch.setattr(storage, "get_tags", get_tags_mock)

    huge = "hello " * 20_000
    item = {
        "id": 7,
        "type": "text",
        "content": huge,
        "tags": "#work",
        "is_pinned": 0,
        "is_secret": 0,
        "copy_count": 1,
        "created_at": "2026-12-10T10:00:00",
        "updated_at": "2026-12-10T10:00:00",
    }
    card = ItemCard(item)
    get_tags_mock.assert_not_called()
    assert card._file_path == ""

    parent = QWidget()
    layout = QVBoxLayout(parent)
    ctrl = HistoryController(HistoryService(), layout)
    ctrl.add_card(item, at_top=True)
    assert "content" not in ctrl.cards[7]._history_item
    card.deleteLater()
    parent.deleteLater()


def test_ghost_db_wal_indexes_and_cached_settings(tmp_path, monkeypatch):
    db_file = str(tmp_path / "perf.db")
    monkeypatch.setattr(storage, "DB_PATH", db_file)
    storage.init_db()

    with sqlite3.connect(db_file) as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0].lower()
        indexes = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
    assert mode == "wal"
    assert {
        "idx_clips_content",
        "idx_clips_order",
        "idx_clips_type_updated",
        "idx_clips_purge",
        "idx_clips_created",
        "idx_clips_collection",
    }.issubset(indexes)

    cfg_path = str(tmp_path / "settings.json")
    monkeypatch.setattr(settings_io, "SETTINGS_PATH", cfg_path)
    settings_io.save_settings({"max_history": 150})
    first = settings_io.load_settings()
    assert first["max_history"] == 150

    orig_load = json.load
    loads = 0

    def counting_load(*args, **kwargs):
        nonlocal loads
        loads += 1
        return orig_load(*args, **kwargs)

    monkeypatch.setattr(json, "load", counting_load)
    second = settings_io.load_settings()
    assert second["max_history"] == 150
    assert loads == 0


def test_sort_cards_skips_redundant_layout_moves(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", str(tmp_path / "sort.db"))
    storage.init_db()
    parent = QWidget()
    layout = QVBoxLayout(parent)
    ctrl = HistoryController(HistoryService(), layout)

    for i in range(5):
        iid = storage.add_item("text", f"clip {i}")
        ctrl.add_card(storage.get_item_by_id(iid), at_top=True)

    remove_spy = MagicMock(wraps=layout.removeWidget)
    monkeypatch.setattr(layout, "removeWidget", remove_spy)
    newest = storage.add_item("text", "clip newest")
    ctrl.add_card(storage.get_item_by_id(newest), at_top=True)
    # Already inserted at index 0 with no pinned cards -> 0 moves!
    remove_spy.assert_not_called()
    parent.deleteLater()


def test_app_filter_short_circuits_without_display(monkeypatch):
    from core import app_filter as af

    af._active_app_cache = (0.0, set())
    monkeypatch.delenv("DISPLAY", raising=False)
    run_spy = MagicMock()
    monkeypatch.setattr(af.subprocess, "check_output", run_spy)
    assert af.get_active_app_identifiers() == set()
    run_spy.assert_not_called()


def test_primary_self_paste_prevents_recapture(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", str(tmp_path / "primary.db"))
    storage.init_db()

    clipboard = MagicMock()
    clipboard.supportsSelection.return_value = True
    mime = QMimeData()
    clipboard.mimeData.return_value = mime
    clipboard.text.side_effect = lambda *a: mime.text()
    clipboard.setText.side_effect = lambda text, *a: mime.setText(text)

    backend = QtClipboardBackend()
    backend._clipboard = clipboard
    watcher = ClipboardWatcher(backend=backend)
    watcher.start()
    watcher.set_monitor_primary(True)

    watcher.paste_to_primary("already saved text")
    backend._on_primary_debounce_timeout()
    assert storage.get_all_items() == []
    watcher.stop()


def test_duplicate_qimage_skips_second_disk_write(
    qapp, tmp_path, monkeypatch
):
    monkeypatch.setattr(storage, "DB_PATH", str(tmp_path / "img.db"))
    monkeypatch.setattr(media, "CAPTURES_DIR", str(tmp_path))
    monkeypatch.setattr(storage, "CAPTURES_DIR", str(tmp_path))
    storage.init_db()

    watcher = ClipboardWatcher(backend=MagicMock())
    img = QImage(12, 12, QImage.Format.Format_ARGB32)
    img.fill(QColor("crimson"))

    watcher._on_clipboard_event(ClipboardEvent("image", img))
    assert len(list(tmp_path.glob("capture_*.png"))) == 1

    write_spy = MagicMock(wraps=media.save_png_bytes)
    monkeypatch.setattr(media, "save_png_bytes", write_spy)

    # Identical pixels in another QImage -> bumped without writing a PNG file.
    img2 = QImage(12, 12, QImage.Format.Format_ARGB32)
    img2.fill(QColor("crimson"))
    watcher._on_clipboard_event(ClipboardEvent("image", img2))
    write_spy.assert_not_called()
    items = storage.get_all_items()
    assert len(items) == 1 and items[0]["copy_count"] == 2


def test_unified_max_history_default():
    assert HISTORY_MAX_ITEMS == 200
    assert settings_io._DEFAULTS["max_history"] == HISTORY_MAX_ITEMS
