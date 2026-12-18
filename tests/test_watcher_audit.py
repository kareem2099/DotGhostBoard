"""Clipboard watcher regressions with isolated storage and controlled clipboard
data."""

from unittest.mock import MagicMock
import os
import subprocess
import sys

import pytest
from PyQt6.QtCore import QMimeData, QUrl
from PyQt6.QtGui import QClipboard, QImage, QColor
from PyQt6.QtWidgets import QApplication

from core import storage
from core.clipboard import ClipboardEvent, QtClipboardBackend
from core.watcher import ClipboardWatcher


@pytest.fixture
def environment(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", str(tmp_path / "history.db"))
    monkeypatch.setattr("core.media.CAPTURES_DIR", str(tmp_path))
    monkeypatch.setattr(
        "ui.settings._io.SETTINGS_PATH", str(tmp_path / "settings.json")
    )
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
    yield watcher, backend, clipboard, mime, tmp_path
    watcher.stop()
    backend.stop()


def test_text_whitespace_survives_capture(environment):
    watcher, backend, _, mime, _ = environment
    text = "  indented text\n\n"
    mime.setText(text)
    backend._check_clipboard()
    assert storage.get_item_by_content(text) is not None


def test_same_sized_images_with_different_pixels_are_both_captured(
    environment,
):
    _, backend, clipboard, mime, _ = environment
    for color in ("red", "blue"):
        image = QImage(8, 8, QImage.Format.Format_ARGB32)
        image.fill(QColor(color))
        mime.setImageData(image)
        clipboard.image.return_value = image
        backend._check_clipboard()
    assert len(storage.get_all_items()) == 2


def test_blocked_images_never_reach_the_filesystem(environment, monkeypatch):
    watcher, backend, clipboard, mime, _ = environment
    watcher.pipeline.set_paranoia_checker(lambda: True)
    image = QImage(8, 8, QImage.Format.Format_ARGB32)
    image.fill(QColor("red"))
    mime.setImageData(image)
    clipboard.image.return_value = image
    save = MagicMock(return_value="/unexpected/capture.png")
    monkeypatch.setattr("core.media.save_image_from_qimage", save)
    backend._check_clipboard()
    save.assert_not_called()
    assert not storage.get_all_items()


def test_app_paste_does_not_swallow_the_next_external_copy(environment):
    _, backend, _, mime, _ = environment
    backend.paste_item({"type": "text", "content": "app copy"})
    mime.setText("next external copy")  # changes before the next polling tick
    backend._check_clipboard()
    assert storage.get_item_by_content("next external copy") is not None
    assert storage.get_item_by_content("app copy") is None


def test_app_paste_to_primary_is_not_recaptured(environment):
    watcher, backend, _, _, _ = environment
    backend.start()
    backend.set_monitor_primary(True)
    backend.paste_item({"type": "text", "content": "app copy"})
    backend._on_primary_debounce_timeout()
    assert storage.get_all_items() == []


def test_failed_database_write_can_retry_the_same_clipboard(
    environment, monkeypatch
):
    _, backend, _, mime, _ = environment
    mime.setText("retry this copy")
    original = storage.add_item
    monkeypatch.setattr(
        storage, "add_item", MagicMock(side_effect=OSError("disk full"))
    )
    backend._check_clipboard()
    monkeypatch.setattr(storage, "add_item", original)
    backend._check_clipboard()
    assert storage.get_item_by_content("retry this copy") is not None


def test_blocked_primary_is_not_mirrored_to_clipboard(environment):
    watcher, backend, clipboard, mime, _ = environment
    watcher.pipeline.set_known_secret_checker(lambda text: True)
    backend.start()
    backend.set_monitor_primary(True)
    mime.setText("stored-secret")
    backend._on_primary_debounce_timeout()
    clipboard.setText.assert_not_called()
    assert storage.get_all_items() == []


def test_standard_clipboard_changes_do_not_discard_a_pending_primary_recheck(
    environment,
):
    watcher, backend, _, _, _ = environment
    watcher.pipeline.set_known_secret_checker(lambda text: None)
    watcher._on_clipboard_event(
        ClipboardEvent(
            "text", "unverified selection", source_app="primary_selection"
        )
    )
    watcher._on_clipboard_event(ClipboardEvent("image", "/example/image.png"))
    backend.recheck_clipboard = MagicMock()
    watcher.recheck_clipboard()
    backend.recheck_clipboard.assert_called_once()


def test_replaced_backend_can_no_longer_inject_events(environment):
    watcher, backend, _, mime, _ = environment
    replacement = MagicMock()
    watcher.set_backend(replacement)
    mime.setText("stale backend event")
    backend._check_clipboard()
    assert storage.get_all_items() == []


def test_dashboard_app_filter_is_applied_before_capture(
    mock_dashboard, monkeypatch
):
    watcher = ClipboardWatcher(backend=MagicMock())
    mock_dashboard.watcher = watcher
    monkeypatch.setattr(
        mock_dashboard._app_filter, "should_capture", lambda: False
    )
    mock_dashboard.capture_controller.attach(watcher)
    watcher._on_clipboard_event(
        ClipboardEvent("text", "blocked application copy")
    )
    assert storage.get_item_by_content("blocked application copy") is None


def test_native_changes_capture_fast_copies_and_skip_the_apps_own_write(qapp):
    backend = QtClipboardBackend()
    events = []
    backend.set_on_event(events.append)
    backend.start()
    clipboard = QApplication.clipboard()
    try:
        clipboard.setText("rapid first copy")
        clipboard.setText("rapid second copy")
        backend.paste_item({"type": "text", "content": "app copy"})
        clipboard.setText("rapid external copy after app")
        assert [event.content for event in events] == [
            "rapid first copy",
            "rapid second copy",
            "rapid external copy after app",
        ]
    finally:
        backend.stop()
        clipboard.clear()


def test_empty_clipboard_resets_deduplication(environment):
    _, backend, _, mime, _ = environment
    mime.setText("same text")
    backend._check_clipboard()
    mime.clear()
    backend._check_clipboard()
    mime.setText("same text")
    backend._check_clipboard()
    assert storage.get_item_by_content("same text")["copy_count"] == 2


def test_identical_images_are_deduplicated(environment):
    _, backend, clipboard, mime, _ = environment
    for format in (QImage.Format.Format_ARGB32, QImage.Format.Format_RGBA8888):
        image = QImage(8, 8, format)
        image.fill(QColor("red"))
        mime.setImageData(image)
        clipboard.image.return_value = image
        backend._check_clipboard()
    assert len(storage.get_all_items()) == 1


def test_image_database_failure_removes_only_generated_files_and_retries(
    environment, monkeypatch
):
    _, backend, clipboard, mime, folder = environment
    image = QImage(8, 8, QImage.Format.Format_ARGB32)
    image.fill(QColor("red"))
    mime.setImageData(image)
    clipboard.image.return_value = image
    original = storage.add_item
    monkeypatch.setattr(
        storage, "add_item", MagicMock(side_effect=OSError("disk full"))
    )
    backend._check_clipboard()
    assert list(folder.glob("capture_*.png")) == []
    monkeypatch.setattr(storage, "add_item", original)
    backend._check_clipboard()
    assert len(storage.get_all_items()) == 1
    assert len(list(folder.glob("capture_*.png"))) == 1


def test_encoded_file_urls_and_wmv_are_recognized(environment):
    _, backend, _, mime, folder = environment
    path = folder / "video with spaces.wmv"
    path.write_bytes(b"fixture")
    mime.setText(QUrl.fromLocalFile(str(path)).toString())
    events = []
    backend.set_on_event(events.append)
    backend._check_clipboard()
    assert events[0].content_type == "video"
    assert events[0].content == str(path)


def test_primary_preserves_whitespace(environment):
    _, backend, clipboard, mime, _ = environment
    backend.start()
    backend.set_monitor_primary(True)
    mime.setText("  selected text\n")
    backend._on_primary_debounce_timeout()
    assert storage.get_item_by_content("  selected text\n") is not None
    clipboard.setText.assert_called_once_with(
        "  selected text\n", QClipboard.Mode.Clipboard
    )


@pytest.mark.parametrize("protect", ["encrypt", "copy"])
def test_primary_consolidation_preserves_intentionally_kept_fragments(
    environment, protect
):
    watcher, _, _, _, _ = environment
    watcher._on_clipboard_event(
        ClipboardEvent(
            "text", "selected fragment", source_app="primary_selection"
        )
    )
    first = storage.get_item_by_content("selected fragment")["id"]
    if protect == "encrypt":
        storage.mark_secret(first, True)
    else:
        storage.increment_copy_count(first)
    watcher._on_clipboard_event(
        ClipboardEvent(
            "text",
            "selected fragment extended",
            source_app="primary_selection",
        )
    )
    assert storage.get_item_by_id(first) is not None


def test_stopped_backend_ignores_queued_polling(environment):
    _, backend, _, mime, _ = environment
    backend.start()
    backend.stop()
    mime.setText("copied while paused")
    backend._check_clipboard()
    assert storage.get_all_items() == []
    backend.start()
    backend._check_clipboard()
    assert storage.get_item_by_content("copied while paused") is not None


@pytest.mark.parametrize("invalid", ["unexpected", 1, [], {}])
def test_invalid_vault_checker_results_cannot_authorize_capture(
    environment, invalid
):
    from core.clipboard import Action

    watcher, _, _, _, _ = environment
    watcher.pipeline.set_known_secret_checker(lambda _: invalid)
    assert (
        watcher.pipeline.process(
            ClipboardEvent("text", "possibly protected")
        ).action
        == Action.VAULT_CHECK_REQUIRED
    )


def test_auto_purge_removals_reach_the_dashboard(
    mock_dashboard, tmp_path, monkeypatch
):
    from ui.settings._io import save_settings

    monkeypatch.setattr(
        "ui.settings._io.SETTINGS_PATH", str(tmp_path / "settings.json")
    )
    save_settings({"max_history": 2})
    watcher = ClipboardWatcher(backend=MagicMock())
    mock_dashboard.capture_controller.attach(watcher)
    for text in ("first clip", "second clip", "third clip"):
        watcher._on_clipboard_event(ClipboardEvent("text", text))
    assert len(storage.get_all_items()) == 2
    assert set(mock_dashboard.history_controller.cards) == {
        item["id"] for item in storage.get_all_items()
    }


def test_auto_purge_also_limits_media(environment):
    from ui.settings._io import save_settings

    watcher, _, _, _, _ = environment
    save_settings({"max_history": 2})
    for index in range(3):
        watcher._on_clipboard_event(
            ClipboardEvent("image", f"/nonexistent/image-{index}.png")
        )
    assert len(storage.get_all_items()) == 2


def test_deleted_video_does_not_leave_a_late_thumbnail(
    environment, monkeypatch
):
    watcher, _, _, _, folder = environment
    monkeypatch.setattr("core.thumbnailer.THUMB_DIR", str(folder))
    thumbnail = folder / "123.png"
    thumbnail.write_bytes(b"thumbnail")
    ready = []
    watcher.thumb_ready.connect(lambda *args: ready.append(args))
    watcher._on_thumb_done(123, str(thumbnail))
    assert not thumbnail.exists() and ready == []


def test_existing_video_worker_is_not_duplicated(environment, monkeypatch):
    watcher, _, _, _, _ = environment
    worker = MagicMock()
    worker._item_id = 123
    worker.isRunning.return_value = True
    watcher._thumb_workers.append(worker)
    factory = MagicMock()
    monkeypatch.setattr("core.watcher._ThumbWorker", factory)
    watcher._start_thumb_worker("/video.mp4", 123)
    factory.assert_not_called()


def test_profile_media_paths_match_the_active_profile(tmp_path):
    script = (
        "from core import media, thumbnailer, storage; "
        "print(media.CAPTURES_DIR); print(thumbnailer.THUMB_DIR); "
        "print(storage.get_captures_dir())"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=dict(os.environ, DOTGHOST_HOME=str(tmp_path)),
        check=True,
    )
    assert result.stdout.splitlines() == [
        str(tmp_path / "captures"),
        str(tmp_path / "thumbnails"),
        str(tmp_path / "captures"),
    ]


def test_capture_failure_logs_do_not_include_clipboard_text(
    environment, monkeypatch, caplog
):
    _, backend, _, mime, _ = environment
    secret = "private-clipboard-value"
    mime.setText(secret)
    monkeypatch.setattr(
        storage,
        "add_item",
        MagicMock(side_effect=OSError("failure: " + secret)),
    )
    backend._check_clipboard()
    assert secret not in caplog.text


def test_thumbnail_write_failure_does_not_escape_the_qt_slot(
    environment, monkeypatch
):
    watcher, _, _, _, _ = environment
    item = storage.add_item("video", "/video.mp4")
    monkeypatch.setattr(
        storage, "update_preview", MagicMock(side_effect=OSError("disk full"))
    )
    failures = []
    watcher.capture_failed.connect(failures.append)
    watcher._on_thumb_done(item, "/thumbnail.png")
    assert failures


def test_shutdown_waits_for_thumbnail_threads(environment, monkeypatch):
    import time

    watcher, _, _, _, _ = environment

    def extract(*args):
        time.sleep(0.03)
        return None

    monkeypatch.setattr("core.thumbnailer.extract_video_thumb", extract)
    watcher._start_thumb_worker("/video.mp4", 123)
    worker = watcher._thumb_workers[0]
    watcher.shutdown()
    assert not worker.isRunning()
    QApplication.processEvents()
    assert watcher._thumb_workers == []


@pytest.mark.parametrize("format", ["path", "url", "mime_url", "image_mime"])
def test_media_classification_cannot_bypass_vault_text_protection(
    environment, format
):
    watcher, backend, clipboard, mime, folder = environment
    path = folder / "private image.png"
    image = QImage(8, 8, QImage.Format.Format_ARGB32)
    image.fill(QColor("red"))
    assert image.save(str(path))
    value = (
        str(path)
        if format == "path"
        else QUrl.fromLocalFile(str(path)).toString()
    )
    mime.setText(value)
    if format == "mime_url":
        mime.setUrls([QUrl.fromLocalFile(str(path))])
    if format == "image_mime":
        mime.setImageData(image)
        clipboard.image.return_value = image
    watcher.pipeline.set_known_secret_checker(lambda text: text == value)
    backend._check_clipboard()
    assert not storage.get_all_items()


@pytest.mark.parametrize(
    "kind,extension",
    [("text", ".png"), ("video", ".mp4"), ("primary", ".png")],
)
def test_app_file_path_paste_is_not_recaptured_when_polling_resumes(
    environment, kind, extension
):
    _, backend, _, mime, folder = environment
    path = folder / ("file" + extension)
    path.write_bytes(b"fixture")
    if kind == "primary":
        backend.start()
        backend.set_monitor_primary(True)
        mime.setText(str(path))
        backend._on_primary_debounce_timeout()
    else:
        backend.paste_item({"type": kind, "content": str(path)})
    backend._check_clipboard()
    if kind == "primary":
        assert storage.get_item_by_content(str(path))["copy_count"] == 1
    else:
        assert storage.get_all_items() == []
