"""Authenticated photo and video library."""

import base64
import sqlite3
from collections import OrderedDict
from pathlib import Path

from cryptography.exceptions import InvalidTag
from PyQt6.QtCore import (
    QAbstractListModel, QEvent, QMimeData, QModelIndex, QSize, Qt, QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import QIcon, QPixmap
from PyQt6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QListView, QMenu, QMessageBox, QProgressBar,
    QPushButton, QStyle, QTabBar, QToolButton, QVBoxLayout, QWidget,
)

from core.security.vault.media_backup import export_media, restore_media
from .media_viewer import MediaViewer


def pretty_size(n):
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024


class MediaListModel(QAbstractListModel):
    """Filtered metadata with a bounded cache of decoded thumbnails."""

    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []
        self.icons = OrderedDict()
        self.icon_size = QSize(148, 96)
        self.store = parent.store
        self.fallback = parent.style().standardIcon(
            QStyle.StandardPixmap.SP_FileIcon)

    def replace(self, rows):
        self.beginResetModel()
        self.rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role):
        if not index.isValid():
            return None
        uid, key, info = self.rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            detail = pretty_size(info["size"])
            secs = info["duration"]
            if secs:
                detail += f" · {secs // 60}:{secs % 60:02}"
            star = "★ " if info["favorite"] else ""
            return f"{star}{info['name']}\n{detail}"
        if role == Qt.ItemDataRole.ToolTipRole:
            fields = (info["name"], info["folder"], info["tags"])
            return " · ".join(filter(None, fields))
        if role == Qt.ItemDataRole.DecorationRole and (
                info.get("cover") or info.get("has_cover")):
            if uid not in self.icons:
                pix = QPixmap()
                try:
                    cover = info.get("cover") or self.store.cover(uid, key)
                    if pix.loadFromData(base64.b64decode(cover)):
                        pix = pix.scaled(
                            self.icon_size, Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation)
                except (ValueError, InvalidTag, sqlite3.Error):
                    pass
                self.icons[uid] = (QIcon(pix) if not pix.isNull()
                                   else self.fallback)
                if len(self.icons) > 48:
                    self.icons.popitem(last=False)
            self.icons.move_to_end(uid)
            return self.icons[uid]
        if role == Qt.ItemDataRole.DecorationRole:
            return self.fallback
        return None


class MediaGallery(QDialog):
    loaded = pyqtSignal(int, object)
    delete_all_finished = pyqtSignal()

    def __init__(self, capture, controller, parent):
        super().__init__(parent)
        self.capture, self.controller = capture, controller
        self.store = capture.store
        self.generation = 0
        self.entries = []
        self.copy_token = None
        self._busy = False
        self.setObjectName("MediaGallery")
        self.setWindowTitle("Media Vault")
        self.resize(850, 570)
        self.setAcceptDrops(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(12)
        header = QHBoxLayout()
        title = QLabel("Media Vault")
        title.setStyleSheet("font-size:26px;font-weight:600;")
        header.addWidget(title, 1)
        self.import_btn = QPushButton("Import files…")
        self.import_btn.setObjectName("MediaImport")
        self.import_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.import_btn.clicked.connect(self.import_files)
        header.addWidget(self.import_btn)
        self.menu_btn = QToolButton()
        self.menu_btn.setText("Library ▾")
        self.menu_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.menu_btn.setPopupMode(
            QToolButton.ToolButtonPopupMode.InstantPopup
        )
        menu = QMenu(self.menu_btn)
        for label, slot in [
            ("Save selected file as…", self.save_copy),
            ("Move media from history…", self.migrate),
            ("Retry interrupted imports", capture.retry),
            ("Cancel failed imports…", self.cancel_imports),
            ("Storage limit…", self.quota),
            ("Back up media…", lambda: self.backup(False)),
            ("Restore media backup…", lambda: self.backup(True)),
            ("Delete all media…", self.delete_all),
            ("Lock Vault", controller.lock),
        ]:
            menu.addAction(label, slot)
        self.menu_btn.setMenu(menu)
        header.addWidget(self.menu_btn)
        layout.addLayout(header)
        filters = QHBoxLayout()
        self.tabs = QTabBar()
        for name in ("Photos", "Videos", "Favorites"):
            self.tabs.addTab(name)
        self.tabs.currentChanged.connect(self.render)
        filters.addWidget(self.tabs)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search names, folders and tags")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.render)
        filters.addWidget(self.search, 1)
        layout.addLayout(filters)
        self.grid = QListView()
        self.model = MediaListModel(self)
        self.grid.setModel(self.model)
        self.grid.setUniformItemSizes(True)
        self.grid.setObjectName("MediaGrid")
        self.grid.setViewMode(QListView.ViewMode.IconMode)
        self.grid.setMovement(QListView.Movement.Static)
        self.grid.setResizeMode(QListView.ResizeMode.Adjust)
        self.grid.setWordWrap(True)
        self.grid.setIconSize(self.model.icon_size)
        self.grid.setGridSize(QSize(178, 156))
        self.grid.setSpacing(4)
        self.grid.setDragEnabled(False)
        self.grid.setAcceptDrops(False)
        self.grid.doubleClicked.connect(lambda _: self.open_item())
        selection = self.grid.selectionModel()
        selection.currentChanged.connect(self.selection_changed)
        layout.addWidget(self.grid, 1)
        self.empty = QLabel()
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty, 1)
        footer = QHBoxLayout()
        self.summary = QLabel()
        footer.addWidget(self.summary, 1)
        self.buttons = {}
        for label, slot in [
            ("Open", self.open_item), ("Favorite", self.favorite),
            ("Organize", self.organize), ("Copy image", self.copy_image),
            ("Delete", self.delete_item), ("Delete all", self.delete_all),
        ]:
            button = QPushButton(label)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            if label in ("Delete", "Delete all"):
                button.setObjectName("MediaDangerBtn")
            button.clicked.connect(slot)
            footer.addWidget(button)
            self.buttons[label] = button
        layout.addLayout(footer)
        self.progress = QProgressBar()
        self.progress.setObjectName("MediaDeleteProgress")
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.capture.status.connect(self.message.setText)
        self.capture.changed.connect(self.refresh)
        controller.vault_locked.connect(self.locked)
        self.loaded.connect(self.on_loaded)
        self.delete_all_finished.connect(lambda: self._set_busy(False))
        QApplication.instance().installEventFilter(self)

    def eventFilter(self, obj, event):
        if (self.isVisible() and isinstance(obj, QWidget) and event.type() in (
                QEvent.Type.KeyPress, QEvent.Type.MouseButtonPress)
                and (obj is self or self.isAncestorOf(obj))):
            self.controller.touch()
            self.parent()._reset_auto_lock()
        return False

    def locked(self):
        self.generation += 1
        # Nested file and input dialogs can outlive their parent on lock.
        for child in self.findChildren(QDialog):
            child.reject()
        self.reject()
        self.clear_copy()

    def done(self, result):
        self.generation += 1
        self._set_busy(False)
        self.entries = []
        self.model.replace([])
        self.model.icons.clear()
        self.search.clear()
        self.summary.clear()
        self.message.clear()
        super().done(result)

    def _set_busy(self, active: bool, status_text: str = "") -> None:
        self._busy = active
        self.progress.setVisible(active)
        for widget in (
            self.grid,
            self.tabs,
            self.search,
            self.import_btn,
            self.menu_btn,
        ):
            widget.setEnabled(not active)
        self.buttons["Delete all"].setText(
            "Deleting…" if active else "Delete all"
        )
        if active:
            self.setCursor(Qt.CursorShape.WaitCursor)
            if status_text:
                self.message.setText(status_text)
        else:
            self.unsetCursor()
        self.selection_changed()

    def check(self):
        if not self.controller.is_unlocked:
            raise ValueError("Unlock the Vault and retry.")

    def session_check(self):
        session = self.controller.service._vault_dek

        def check():
            if (not self.controller.is_unlocked or session is not
                    self.controller.service._vault_dek):
                raise ValueError("Vault locked. Unlock and retry.")
        return check

    def refresh(self):
        if not self.isVisible() or not self.controller.is_unlocked:
            return
        self.generation += 1
        generation = self.generation
        check = self.session_check()

        def load():
            if generation != self.generation:
                return
            try:
                check()
                service = self.controller.service
                entries = self.store.review(service.media_private(),
                                            service.match_clipboard_secret,
                                            check, lazy_covers=True)
                check()
                self.loaded.emit(generation, entries)
            except Exception:
                self.capture.failed.emit("Could not verify the media library.")
        self.capture.executor.submit(load)

    def on_loaded(self, generation, entries):
        if generation == self.generation and self.controller.is_unlocked:
            self.model.icons.clear()
            self.entries = entries
            self.render()

    def render(self, *_):
        selected = self.selected()
        tab = self.tabs.currentIndex()
        query = self.search.text().casefold()
        rows = []
        selected_row = None
        for entry in self.entries:
            uid, _, info = entry
            if (tab == 2 and not info["favorite"] or
                    tab < 2 and info["kind"] != ("image", "video")[tab]):
                continue
            if query and query not in " ".join((
                    info["name"], info["folder"], info["tags"])).casefold():
                continue
            if selected and selected[0] == uid:
                selected_row = len(rows)
            rows.append(entry)
        self.model.replace(rows)
        if selected_row is not None:
            self.grid.setCurrentIndex(self.model.index(selected_row))
        count = len(rows)
        self.grid.setVisible(bool(count))
        self.empty.setVisible(not count)
        self.empty.setText("No matches" if query else (
            "Your favorites will appear here." if tab == 2 else
            "Copy media, drop files here, or use Import files."))
        used = sum(e[2]["size"] for e in self.entries)
        self.summary.setText(f"{count} shown · {pretty_size(used)} in Vault")
        self.selection_changed()

    def selected(self):
        index = self.grid.currentIndex()
        if index.isValid() and self.controller.is_unlocked:
            return self.model.rows[index.row()]

    def selection_changed(self, *_):
        if self._busy:
            for button in self.buttons.values():
                button.setEnabled(False)
            return
        entry = self.selected()
        for label, button in self.buttons.items():
            if label == "Delete all":
                button.setEnabled(
                    bool(self.entries and self.controller.is_unlocked)
                )
                continue
            button.setEnabled(bool(entry and (label != "Copy image" or
                                              entry[2]["kind"] == "image")))
        starred = entry and entry[2]["favorite"]
        self.buttons["Favorite"].setText("Unfavorite" if starred
                                         else "Favorite")

    def open_item(self):
        entry = self.selected()
        if entry:
            viewer = MediaViewer(self.store, entry, self)
            try:
                viewer.exec()
            finally:
                viewer.deleteLater()

    def paths(self, paths):
        for path in paths:
            try:
                self.check()
                self.capture.import_path(path)
            except (OSError, ValueError) as exc:
                self.capture.failed.emit(str(exc))

    def import_files(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Import photos and videos", "",
            "Media (*.png *.jpg *.jpeg *.gif *.bmp *.webp *.tif *.tiff "
            "*.heic *.heif *.avif *.mp4 *.mkv "
            "*.avi *.mov *.webm *.flv *.wmv);;All files (*)")
        self.paths(paths)

    def dragEnterEvent(self, event):
        if self.controller.is_unlocked and event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.paths([u.toLocalFile() for u in event.mimeData().urls()
                    if u.isLocalFile()])
        event.acceptProposedAction()

    def update_entry(self, entry, updates):
        check = self.session_check()

        def update():
            check()
            self.store.organize(entry[0], entry[1], updates)
        self.capture.submit(update)

    def favorite(self):
        entry = self.selected()
        if entry:
            self.update_entry(entry, {"favorite": not entry[2]["favorite"]})

    def organize(self):
        entry = self.selected()
        if entry:
            folder, ok = QInputDialog.getText(
                self, "Organize media", "Folder", text=entry[2]["folder"])
            if ok and self.selected():
                tags, ok = QInputDialog.getText(
                    self, "Organize media", "Tags", text=entry[2]["tags"])
                if ok and self.selected():
                    self.update_entry(entry, dict(folder=folder, tags=tags))

    def delete_item(self):
        entry = self.selected()
        if entry and QMessageBox.question(
                self, "Delete media",
                "Delete this encrypted copy from Media Vault?\n\n"
                "Original files on your PC will not be affected."
        ) == QMessageBox.StandardButton.Yes and self.selected():
            check = self.session_check()

            def remove():
                check()
                self.store.delete(entry[0])
            self.capture.submit(remove)

    def delete_all(self):
        if self._busy or not self.entries or not self.controller.is_unlocked:
            return
        total = len(self.entries)
        used = pretty_size(sum(e[2]["size"] for e in self.entries))
        reply = QMessageBox.question(
            self,
            "Delete all media",
            f"Delete all {total} encrypted copies ({used}) from "
            "Media Vault?\n\nOriginal files on your PC will not be affected.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes or (
            not self.controller.is_unlocked
        ):
            return
        self.clear_copy()
        self._set_busy(
            True,
            f"Deleting {total} item(s) ({used}) and reclaiming space…",
        )
        check = self.session_check()

        def remove_all():
            try:
                check()
                removed = self.store.delete_all()
                self.capture.status.emit(
                    f"Deleted {removed} item(s) from Media Vault."
                )
            finally:
                self.delete_all_finished.emit()

        try:
            self.capture.submit(remove_all)
        except Exception:
            self._set_busy(False)
            raise

    def save_copy(self):
        entry = self.selected()
        if not entry:
            self.message.setText("Select a photo or video to save.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Save a decrypted copy", Path(entry[2]["name"]).name)
        if path and self.selected():
            profile = self.store.path.parent.resolve()
            if profile in Path(path).resolve().parents:
                self.message.setText("Choose a folder outside the profile.")
                return
            check = self.session_check()

            def save():
                self.store.save_copy(entry, path, check)
                self.capture.status.emit("Decrypted copy saved.")
            self.capture.submit(save)

    def copy_image(self):
        from uuid import uuid4
        from .media_photo import read_photo
        from .media_viewer import MediaDevice

        entry = self.selected()
        if not entry or entry[2]["kind"] != "image":
            return
        device = MediaDevice(self.store, entry, self)
        try:
            image, _ = read_photo(device)
        except (OSError, ValueError, SyntaxError) as exc:
            self.message.setText(str(exc))
            return
        finally:
            device.scrub()
            device.deleteLater()
        if image.isNull():
            self.message.setText("Unable to decode image.")
            return
        mime = QMimeData()
        token = uuid4().bytes
        mime.setImageData(image)
        mime.setData("x-kde-passwordManagerHint", b"secret")
        mime.setData("application/x-dotghost-media", token)
        self.controller.secret_copy_starting.emit()
        QApplication.clipboard().setMimeData(mime)
        self.copy_token = token
        QTimer.singleShot(30000, lambda: self.clear_copy(token))

    def clear_copy(self, expected=None):
        token = self.copy_token
        if token and (expected is None or expected == token):
            mime = QApplication.clipboard().mimeData()
            marker = "application/x-dotghost-media"
            if mime and bytes(mime.data(marker)) == token:
                QApplication.clipboard().clear()
            self.copy_token = None

    def cancel_imports(self):
        if not self.store.has_pending():
            self.message.setText("No pending imports.")
            return
        if QMessageBox.question(
                self, "Cancel failed imports",
                "Stop retrying files that failed to import? "
                "Active imports will finish."
        ) == QMessageBox.StandardButton.Yes:
            self.capture.cancel_pending()

    def quota(self):
        with self.store.db() as db:
            _, limit = self.store.settings(db)
        amount, ok = QInputDialog.getInt(
            self, "Media storage", "Maximum media size (GiB)",
            limit // 1024**3, 1, 65536)
        if ok and self.controller.is_unlocked:
            check = self.session_check()

            def change():
                check()
                with self.store.db() as db:
                    db.execute("UPDATE settings SET quota=? WHERE id=1",
                               (amount * 1024**3,))
            self.capture.submit(change)

    def migrate(self):
        if QMessageBox.question(
                self, "Move media from history",
                "Encrypt accessible photos and videos in clipboard history "
                "and verify each copy before removing its history card. "
                "Original files stay in place."
        ) != QMessageBox.StandardButton.Yes or not self.controller.is_unlocked:
            return
        from core.storage.database import _db
        with _db() as db:
            rows = db.execute(
                "SELECT id,content FROM clipboard_items "
                "WHERE type IN ('image','video')").fetchall()
        for uid, path in rows:
            try:
                self.capture.import_path(path, history_id=uid)
            except (ValueError, OSError):
                self.message.setText("Unavailable files remain in history.")

    def backup(self, restore):
        choose = (QFileDialog.getOpenFileName if restore
                  else QFileDialog.getSaveFileName)
        path, _ = choose(self, "Restore media" if restore else "Back up media",
                         "" if restore else "Media Vault.dgm",
                         "Media Vault backup (*.dgm)")
        if not path or not self.controller.is_unlocked:
            return
        if not restore and not path.lower().endswith(".dgm"):
            self.message.setText("Choose a .dgm backup filename.")
            return
        password, ok = QInputDialog.getText(
            self, "Media backup", "Backup passphrase (12+ characters)",
            QLineEdit.EchoMode.Password)
        if ok and self.controller.is_unlocked:
            check = self.session_check()
            service = self.controller.service

            def run():
                check()
                private = service.media_private()
                if restore:
                    total = restore_media(
                        self.store, private, path, password, check)
                    message = f"Backup restored · {total} items verified."
                else:
                    self.store.review(private, service.match_clipboard_secret,
                                      check, lazy_covers=True)
                    export_media(self.store, private, path, password, check)
                    message = "Encrypted media backup saved."
                self.capture.status.emit(message)
            self.capture.submit(run)
