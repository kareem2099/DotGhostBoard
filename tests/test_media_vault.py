import io
import os

import pytest
from cryptography.exceptions import InvalidTag
from PyQt6.QtGui import QColor, QImage

from core.clipboard.events import Action, ClipboardEvent
from core.security.vault.media_backup import export_media, restore_media
from core.security.vault.media_store import BLOCK, MediaStore, media_private


def new_store(path):
    dek = os.urandom(32)
    store = MediaStore(path)
    store.prepare(dek)
    return store, media_private(dek)


def metadata():
    return dict(name="private-photo.jpg", kind="image", cover="",
                duration=0, favorite=False, tags="", folder="", pending=[])


def test_sealed_chunks_cold_capture_tamper_and_atomic_retry(tmp_path):
    store, private = new_store(tmp_path / "vault.db")
    data = os.urandom(BLOCK + 101)
    uid = store.add(io.BytesIO(data), len(data), metadata())
    with pytest.raises(ValueError):
        store.add(io.BytesIO(data[:-1]), len(data), metadata())
    with pytest.raises(InvalidTag):
        store.entries(media_private(os.urandom(32)))
    assert store.count() == 1
    entry, = store.entries(private)
    store.verify(*entry)
    assert b"private-photo" not in store.path.read_bytes()
    assert data[:200] not in store.path.read_bytes()
    with store.db() as db:
        db.execute("UPDATE chunks SET packet=zeroblob(length(packet)) "
                   "WHERE uid=? AND seq=1", (uid,))
    with pytest.raises(InvalidTag):
        store.verify(*entry)


def test_restore_another_profile_and_deduplicate(tmp_path):
    store, private = new_store(tmp_path / "source.db")
    target, other = new_store(tmp_path / "target.db")
    data = os.urandom(BLOCK + 210)
    store.add(io.BytesIO(data), len(data), metadata())
    path = tmp_path / "backup.dgm"
    password = "a long media passphrase"
    export_media(store, private, path, password, lambda: None)
    with pytest.raises(ValueError, match="passphrase"):
        restore_media(target, other, path, password + "!", lambda: None)
    assert target.count() == 0
    for _ in range(2):
        restore_media(target, other, path, password, lambda: None)
    entry, = target.entries(other)
    target.verify(*entry)
    assert entry[2]["name"] == "private-photo.jpg"
    output = tmp_path / "exported.jpg"
    target.save_copy(entry, output, lambda: None)
    assert output.read_bytes() == data
    assert b"private-photo.jpg" not in path.read_bytes()


def test_capture_survives_unlink_and_lock(
        mock_dashboard, tmp_path, monkeypatch):
    from core import storage
    from ui.vault.media_viewer import MediaDevice
    from PyQt6.QtGui import QImageReader

    dash = mock_dashboard
    monkeypatch.setattr(dash.security_service, "has_master_password",
                        lambda: True)
    dash.security_service.set_session_key(b"1" * 32)
    dash.vault_controller.on_session_unlocked()
    capture = dash.media_capture
    path = tmp_path / "private.png"
    photo = QImage(37, 25, QImage.Format.Format_RGB32)
    photo.fill(QColor("purple"))
    assert photo.save(str(path))
    private = dash.vault_controller.service.media_private()
    dash.vault_controller.lock()
    assert capture.capture(ClipboardEvent("image", str(path)),
                           Action.SAVE_NORMAL)
    path.unlink()
    capture.executor.submit(lambda: None).result(timeout=10)
    entry, = capture.store.entries(private)
    assert entry[2]["cover"]
    assert not storage.get_item_by_content(str(path))
    device = MediaDevice(capture.store, entry, dash)
    assert QImageReader(device).read().pixelColor(0, 0) == QColor("purple")
    device.scrub()


def test_review_pending_media_and_quota(tmp_path):
    store, private = new_store(tmp_path / "v.db")
    meta = metadata()
    meta["pending"] = ["protected-path"]
    store.add(io.BytesIO(b"test"), 4, meta)
    with pytest.raises(ValueError):
        store.reset_empty()
    assert not store.review(private, lambda _: None, lambda: None)
    assert store.count() == 1
    assert not store.review(private, lambda _: True, lambda: None)
    assert store.count() == 0
    with store.db() as db:
        db.execute("UPDATE settings SET quota=2")
    with pytest.raises(ValueError, match="full"):
        store.add(io.BytesIO(b"test"), 4, meta)
    assert store.count() == 0


def test_gallery_batch_copy_and_lock(
        mock_dashboard, monkeypatch, tmp_path, qapp):
    from PyQt6.QtCore import QMimeData, QUrl
    from PyQt6.QtWidgets import QApplication
    from core import storage
    from core.watcher import ClipboardWatcher

    dash = mock_dashboard
    monkeypatch.setattr(dash.security_service, "has_master_password",
                        lambda: True)
    dash.security_service.set_session_key(b"1" * 32)
    dash.vault_controller.on_session_unlocked()
    capture = dash.media_capture
    watcher = ClipboardWatcher()
    dash.capture_controller.attach(watcher)
    watcher.pipeline.set_app_filter_checker(lambda _: True)
    try:
        paths = []
        for i, color in enumerate(("red", "green")):
            image = QImage(32, 32, QImage.Format.Format_RGB32)
            image.fill(QColor(color))
            path = tmp_path / f"Photo {i}.png"
            image.save(str(path))
            paths.append(path)
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
        QApplication.clipboard().setMimeData(mime)
        watcher.backend._check_clipboard(force=True)
        capture.executor.submit(lambda: None).result(timeout=10)
        qapp.processEvents()
        assert capture.store.count() == 2
        for path in paths:
            assert not storage.get_item_by_content(str(path))
        dash.media_gallery.show()
        dash.media_gallery.refresh()
        capture.executor.submit(lambda: None).result(timeout=10)
        qapp.processEvents()
        gallery = dash.media_gallery
        assert gallery.model.rowCount() == 2
        gallery.grid.setCurrentIndex(gallery.model.index(0))
        gallery.copy_image()
        assert QApplication.clipboard().mimeData().hasFormat(
            "x-kde-passwordManagerHint")
        watcher.backend._check_clipboard(force=True)
        assert capture.store.count() == 2
        gallery.favorite()
        capture.executor.submit(lambda: None).result(timeout=10)
        qapp.processEvents()
        capture.executor.submit(lambda: None).result(timeout=10)
        qapp.processEvents()
        gallery.tabs.setCurrentIndex(2)
        assert gallery.model.rowCount() == 1
        dash.vault_controller.lock()
        assert not gallery.isVisible() and gallery.model.rowCount() == 0
        assert gallery.entries == []
        mime = QApplication.clipboard().mimeData()
        assert not mime or not mime.hasImage()
    finally:
        watcher.shutdown()


def test_retry_sealed_intent_after_restart(mock_dashboard, tmp_path):
    from core.security.vault import media_jobs

    capture = mock_dashboard.media_capture
    capture.service.unlock_with_key(b"x" * 32)
    capture.prepare()
    path = tmp_path / "a-sensitive-filename.png"
    image = QImage(10, 10, QImage.Format.Format_RGB32)
    image.fill(QColor("red"))
    image.save(str(path))
    with path.open("rb") as source:
        job = media_jobs.remember(capture.store, source, "image", [], None)
    assert path.name.encode() not in job.read_bytes()
    capture.retry()
    capture.executor.submit(lambda: None).result(timeout=10)
    assert capture.store.count() == 1
    assert not job.exists()


def test_file_copy_notifications_and_unlink_do_not_recapture(qapp, tmp_path):
    from PyQt6.QtWidgets import QApplication
    from core.clipboard.backends.qt_backend import QtClipboardBackend

    backend = QtClipboardBackend()
    received = []
    backend.set_on_event(lambda event: received.append(event.content_type))
    path = tmp_path / "private-video.mp4"
    path.write_bytes(b"test")
    QApplication.clipboard().setText(str(path))
    backend._check_clipboard(force=True)
    backend._check_clipboard(force=True)
    path.unlink()
    backend._check_clipboard()
    assert received == ["video"]
    QApplication.clipboard().setText("ordinary note")
    backend._check_clipboard()
    assert received == ["video", "text"]
    backend.stop()


def test_restore_rollback_order_and_full_quota_duplicates(tmp_path):
    store, key = new_store(tmp_path / "source.db")
    target, dest_key = new_store(tmp_path / "dest.db")
    for name in ("old", "new"):
        store.add(io.BytesIO(name.encode()), 3, dict(metadata(), name=name))
    path = tmp_path / "photos.dgm"
    password = "a long media passphrase"
    export_media(store, key, path, password, lambda: None)
    with target.db() as db:
        db.execute("UPDATE settings SET quota=5")
    with pytest.raises(ValueError, match="full"):
        restore_media(target, dest_key, path, password, lambda: None)
    assert target.count() == 0
    with target.db() as db:
        assert db.execute("SELECT count(*) FROM chunks").fetchone()[0] == 0
        db.execute("UPDATE settings SET quota=6")
    for _ in range(2):
        restore_media(target, dest_key, path, password, lambda: None)
        names = [e[2]["name"] for e in target.entries(dest_key)]
        assert names == ["new", "old"]
    existing = target.add(io.BytesIO(b"new"), 3, metadata(), private=dest_key)
    assert existing == target.entries(dest_key)[0][0]
    with pytest.raises(ValueError, match="full"):
        target.add(io.BytesIO(b"xyz"), 3, metadata(), private=dest_key)


@pytest.mark.parametrize("ext,fmt", [("jpg", "JPEG"), ("tiff", "TIFF"),
                                     ("heic", "HEIF"), ("avif", "AVIF")])
def test_photo_formats_import_preview_copy_export(
        ext, fmt, mock_dashboard, tmp_path, qapp):
    from PIL import Image
    from ui.vault.media_viewer import MediaViewer

    dash = mock_dashboard
    capture = dash.media_capture
    capture.service.unlock_with_key(b"x" * 32)
    capture.prepare()
    path = tmp_path / ("portrait." + ext)
    exif = Image.Exif()
    if fmt == "JPEG":
        exif[274] = 6
    Image.new("RGB", (80, 40), "green").save(path, format=fmt, exif=exif)
    capture.import_path(path)
    capture.executor.submit(lambda: None).result(timeout=15)
    entry, = capture.store.entries(capture.service.media_private())
    assert entry[2]["cover"]
    gallery = dash.media_gallery
    gallery.entries = [entry]
    gallery.render()
    gallery.grid.setCurrentIndex(gallery.model.index(0))
    viewer = MediaViewer(capture.store, entry, gallery)
    pix = viewer.scene.items()[0].pixmap()
    gallery.copy_image()
    copied = qapp.clipboard().image()
    assert (copied.width(), copied.height()) == (
        (40, 80) if fmt == "JPEG" else (80, 40))
    assert pix.size() == copied.size()
    assert copied.pixelColor(0, 0).green() > 100
    out = tmp_path / ("export." + ext)
    capture.store.save_copy(entry, out, lambda: None)
    assert out.read_bytes() == path.read_bytes()
    viewer.reject()
    gallery.locked()


def test_thumbnail_cache_and_viewer_zoom_are_bounded(
        mock_dashboard, qapp):
    from PIL import Image
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QSlider
    from ui.vault.media_capture import preview
    from ui.vault.media_viewer import MediaViewer

    dash = mock_dashboard
    capture = dash.media_capture
    capture.service.unlock_with_key(b"x" * 32)
    capture.prepare()
    stream = io.BytesIO()
    Image.new("RGB", (4500, 1500), "blue").save(stream, format="JPEG")
    stream.seek(0)
    cover, _ = preview(stream, "image")
    capture.store.add(stream, stream.getbuffer().nbytes,
                      dict(metadata(), cover=cover))
    entry, = capture.store.entries(capture.service.media_private())
    gallery = dash.media_gallery
    gallery.entries = [(i.to_bytes(16, "big"), entry[1], entry[2])
                       for i in range(200)]
    gallery.render()
    for row in range(200):
        gallery.model.index(row).data(Qt.ItemDataRole.DecorationRole)
    assert len(gallery.model.icons) <= 48
    gallery.search.setText("no results")
    assert gallery.model.rowCount() == 0
    viewer = MediaViewer(capture.store, entry, gallery)
    item = viewer.scene.items()[0]
    assert item.pixmap().width() <= 1024
    viewer.findChild(QSlider).setValue(200)
    assert 1024 < item.pixmap().width() <= 4096
    viewer.findChild(QSlider).setValue(10)
    assert item.pixmap().width() <= 1024
    viewer.reject()
    gallery.locked()
    assert not gallery.model.icons and not gallery.model.rows
    assert not viewer.scene.items()


def test_clipboard_raster_import_and_signature(mock_dashboard):
    import hashlib
    from core.clipboard.backends.qt_backend import QtClipboardBackend
    from ui.vault.media_photo import read_photo
    from ui.vault.media_viewer import MediaDevice

    capture = mock_dashboard.media_capture
    capture.service.unlock_with_key(b"x" * 32)
    capture.prepare()
    photo = QImage(1200, 600, QImage.Format.Format_RGB32)
    photo.fill(QColor("orange"))
    rgba = photo.convertToFormat(QImage.Format.Format_RGBA8888)
    expected = hashlib.sha256(
        rgba.constBits().asarray(rgba.sizeInBytes())).digest()
    assert QtClipboardBackend._image_signature(photo)[-1] == expected
    capture.enqueue(photo, "image").result(timeout=10)
    key = capture.service.media_private()
    entry, = capture.store.review(key, lambda _: False, lambda: None,
                                  lazy_covers=True)
    assert entry[2]["has_cover"] and "cover" not in entry[2]
    assert capture.store.cover(entry[0], entry[1])
    device = MediaDevice(capture.store, entry, mock_dashboard)
    try:
        copied, _ = read_photo(device)
        assert copied.size() == photo.size()
        assert copied.pixelColor(0, 0) == QColor("orange")
    finally:
        device.scrub()


def test_interrupted_restore_keeps_previous_photos(tmp_path, monkeypatch):
    source, source_key = new_store(tmp_path / "source.db")
    target, target_key = new_store(tmp_path / "target.db")
    for data in (b"first", b"second"):
        source.add(io.BytesIO(data), len(data), metadata())
    previous = target.add(io.BytesIO(b"original"), 8, metadata())
    path = tmp_path / "backup.dgm"
    password = "another test backup passphrase"
    export_media(source, source_key, path, password, lambda: None)
    locked = False
    add = target.add_to_transaction

    def add_then_lock(*args, **kwargs):
        nonlocal locked
        result = add(*args, **kwargs)
        locked = True
        return result

    def check():
        if locked:
            raise ValueError("Vault locked")

    monkeypatch.setattr(target, "add_to_transaction", add_then_lock)
    with pytest.raises(ValueError, match="locked"):
        restore_media(target, target_key, path, password, check)
    entry, = target.entries(target_key)
    assert entry[0] == previous
    target.verify(*entry)


def test_gallery_delete_all_clears_vault_and_preserves_pc_files(
    mock_dashboard, tmp_path, monkeypatch, qapp
):
    from PyQt6.QtWidgets import QMessageBox

    dash = mock_dashboard
    capture = dash.media_capture
    capture.service.unlock_with_key(b"x" * 32)
    capture.prepare()

    originals = []
    for i, color in enumerate(("red", "blue", "green")):
        img = QImage(24, 24, QImage.Format.Format_RGB32)
        img.fill(QColor(color))
        path = tmp_path / f"pc_photo_{i}.png"
        assert img.save(str(path))
        capture.import_path(path)
        originals.append(path)
    capture.executor.submit(lambda: None).result(timeout=10)
    qapp.processEvents()

    gallery = dash.media_gallery
    gallery.show()
    gallery.refresh()
    capture.executor.submit(lambda: None).result(timeout=10)
    qapp.processEvents()
    assert gallery.model.rowCount() == 3
    assert gallery.buttons["Delete all"].isEnabled()

    # Cancel confirmation must preserve everything.
    monkeypatch.setattr(
        QMessageBox, "question", lambda *a, **kw: QMessageBox.StandardButton.No
    )
    gallery.delete_all()
    capture.executor.submit(lambda: None).result(timeout=10)
    assert capture.store.count() == 3

    # Confirming Delete all enters loading state, clears vault, keeps PC files.
    import threading

    started, release = threading.Event(), threading.Event()
    orig_delete_all = capture.store.delete_all

    def slow_delete_all():
        started.set()
        release.wait(5)
        return orig_delete_all()

    monkeypatch.setattr(capture.store, "delete_all", slow_delete_all)
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *a, **kw: QMessageBox.StandardButton.Yes,
    )
    gallery.delete_all()
    assert started.wait(5)
    assert gallery.progress.isVisible()
    assert gallery.buttons["Delete all"].text() == "Deleting…"
    assert not gallery.buttons["Delete all"].isEnabled()
    assert not gallery.grid.isEnabled()
    assert "Deleting 3 item(s)" in gallery.message.text()

    release.set()
    capture.executor.submit(lambda: None).result(timeout=10)
    qapp.processEvents()
    capture.executor.submit(lambda: None).result(timeout=10)
    qapp.processEvents()

    assert not gallery.progress.isVisible()
    assert gallery.buttons["Delete all"].text() == "Delete all"
    assert gallery.grid.isEnabled()
    assert capture.store.count() == 0
    assert gallery.model.rowCount() == 0
    assert not gallery.buttons["Delete all"].isEnabled()
    for path in originals:
        assert path.exists()
    gallery.locked()
