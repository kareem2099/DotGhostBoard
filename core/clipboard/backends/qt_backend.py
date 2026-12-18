"""
Qt clipboard events with polling fallback and debounced PRIMARY selection.
"""

import hashlib
import logging
import os
import time
from dataclasses import replace
from typing import Callable, Any
from PyQt6.QtCore import QObject, QTimer, QUrl
from PyQt6.QtWidgets import QApplication
from PyQt6.QtGui import QImage, QClipboard

from ..events import ClipboardEvent, CaptureResult

logger = logging.getLogger(__name__)


_IMAGE_POLL_FALLBACK_S = 5.0


class QtClipboardBackend(QObject):
    def __init__(self, parent=None, poll_interval_ms: int = 500):
        super().__init__(parent)
        self._clipboard = QApplication.clipboard()
        self._last_content = None
        self._last_image_cache_key: int | None = None
        self._last_image_poll_at: float = 0.0
        self._native_data_changed_seen: bool = False
        self._last_file_source = None
        self._last_media_at = 0.0
        self._checking = False
        self._check_pending = False
        self._last_primary_content = None
        self._monitor_primary = False
        self._sync_primary_to_clipboard = True
        self._is_self_paste = False
        self._stopped = False
        self._on_event: (
            Callable[[ClipboardEvent], CaptureResult | None] | None
        ) = None
        self._timer = QTimer(self)
        self._timer.setInterval(poll_interval_ms)
        self._timer.timeout.connect(self._check_clipboard)
        self._primary_debounce_timer = QTimer(self)
        self._primary_debounce_timer.setSingleShot(True)
        self._primary_debounce_timer.setInterval(450)
        self._primary_debounce_timer.timeout.connect(
            self._on_primary_debounce_timeout
        )
        self._self_paste_timer = QTimer(self)
        self._self_paste_timer.setSingleShot(True)
        self._self_paste_timer.timeout.connect(self._clear_self_paste)
        self._clipboard.selectionChanged.connect(self._on_selection_changed)
        self._clipboard.dataChanged.connect(self._on_data_changed)

    def set_on_event(self, callback):
        self._on_event = callback

    def set_monitor_primary(self, enabled):
        self._monitor_primary = enabled
        if not enabled:
            self._primary_debounce_timer.stop()

    def set_sync_primary_to_clipboard(self, enabled):
        self._sync_primary_to_clipboard = enabled

    def start(self):
        self._stopped = False
        self._timer.start()

    def stop(self):
        self._stopped = True
        self._timer.stop()
        self._primary_debounce_timer.stop()
        self._self_paste_timer.stop()
        self._clear_self_paste()

    def mark_self_paste(self):
        self._is_self_paste = True
        # Writes occur synchronously; an unused marker expires this event-loop
        # turn.
        self._self_paste_timer.start(0)

    def _clear_self_paste(self):
        self._is_self_paste = False

    def _on_data_changed(self):
        self._native_data_changed_seen = True
        if self._timer.isActive():
            self._check_clipboard(force=True, self_change=self._is_self_paste)
            self._clear_self_paste()

    def _on_selection_changed(self):
        if self._timer.isActive() and self._monitor_primary and self._on_event:
            self._primary_debounce_timer.start()

    @staticmethod
    def _is_secret(mime):
        return (
            mime.hasFormat("x-kde-passwordManagerHint")
            and bytes(mime.data("x-kde-passwordManagerHint")).strip().lower()
            == b"secret"
        )

    @staticmethod
    def _text_digest(text: str) -> tuple[int, bytes]:
        encoded = text.encode("utf-8", "surrogatepass")
        return len(text), hashlib.sha256(encoded).digest()

    @staticmethod
    def _image_signature(image):
        rgba = QImage.Format.Format_RGBA8888
        digest = hashlib.sha256()
        if image.format() == rgba:
            digest.update(image.constBits().asarray(image.sizeInBytes()))
        else:
            # Hash canonical pixels in strips, including large screenshots.
            rows = max(1, 1024**2 // max(1, 4 * image.width()))
            for y in range(0, image.height(), rows):
                strip = image.copy(0, y, image.width(),
                                   min(rows, image.height() - y))
                pixels = strip.convertToFormat(rgba)
                digest.update(pixels.constBits().asarray(pixels.sizeInBytes()))
        return "image", image.width(), image.height(), digest.digest()

    @staticmethod
    def _file_event(path):
        if not path or not os.path.isfile(path):
            return None
        extension = os.path.splitext(path)[1].lower()
        if extension in (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp",
                         ".tif", ".tiff", ".heic", ".heif", ".avif"):
            return ClipboardEvent("image", path, preview=path)
        if extension in (
            ".mp4",
            ".mov",
            ".avi",
            ".mkv",
            ".webm",
            ".flv",
            ".wmv",
        ):
            return ClipboardEvent("video", path)
        return None

    def _snapshot(self, mime, raw_text: str | None = None):
        if mime.hasImage():
            image = self._clipboard.image()
            if not image.isNull():
                cache_key = image.cacheKey()
                if (
                    self._last_content is not None
                    and self._last_content[0] == "image"
                    and cache_key == self._last_image_cache_key
                ):
                    signature = self._last_content
                else:
                    signature = self._image_signature(image)
                return (
                    ClipboardEvent(
                        "image",
                        image,
                        source_text=raw_text,
                    ),
                    signature,
                    cache_key,
                )
        if mime.hasUrls():
            for url in mime.urls():
                event = self._file_event(url.toLocalFile())
                if event:
                    return (
                        replace(event, source_text=raw_text),
                        (event.content_type, event.content),
                        None,
                    )
        if raw_text is not None:
            event, signature = self._text_snapshot(raw_text)
            return event, signature, None
        return None, None, None

    @classmethod
    def _text_snapshot(cls, text):
        if not text.strip():
            return None, None
        url = QUrl(text.strip())
        path = url.toLocalFile() if url.isLocalFile() else text.strip()
        event = cls._file_event(path)
        if event:
            return replace(event, source_text=text), (
                event.content_type,
                event.content,
            )
        length, digest = cls._text_digest(text)
        return ClipboardEvent("text", text), ("text", length, digest)

    def _check_clipboard(self, *, force=False, self_change=False):
        if self._stopped or self._on_event is None:
            return
        # Requesting MIME data from another X11 owner may re-enter Qt.
        if self._checking:
            self._check_pending = True
            return
        self._checking = True
        try:
            mime = self._clipboard.mimeData()
            if mime is None:
                self._last_file_source = None
                self._last_content = None
                self._last_image_cache_key = None
                return
            now = time.monotonic()
            # When native dataChanged is active, avoid re-fetching full image
            # bytes over IPC every 500 ms while the same image sits untouched.
            if (
                not force
                and not self_change
                and self._native_data_changed_seen
                and self._last_content is not None
                and self._last_content[0] == "image"
                and mime.hasImage()
                and (now - self._last_image_poll_at) < _IMAGE_POLL_FALLBACK_S
            ):
                return
            raw_text = mime.text() if mime.hasText() else None
            event, signature, image_cache_key = self._snapshot(mime, raw_text)
            if image_cache_key is not None:
                self._last_image_poll_at = now
            events = [event] if event else []
            if (event and mime.hasUrls() and not mime.hasImage()
                    and event.content_type in ("image", "video")):
                events = [
                    replace(item, source_text=event.source_text)
                    for url in mime.urls()
                    if (item := self._file_event(url.toLocalFile()))
                ]
                if len(events) > 1:
                    signature = ("files", tuple(e.content for e in events))
            is_media = bool(event and event.content_type in ("image", "video"))
            source = None
            if raw_text and (is_media or self._last_file_source is not None):
                source = hashlib.sha256(
                    raw_text.encode("utf-8", "surrogatepass")
                ).digest()
            if (source and source == self._last_file_source and not is_media):
                # A copied file may disappear while its path is still on the
                # clipboard. Never reclassify that same payload as plain text.
                return
            if self._is_secret(mime) or self_change:
                self._last_content = signature
                self._last_image_cache_key = image_cache_key
                return
            if event is None:
                self._last_content = None
                self._last_image_cache_key = None
                return
            if not is_media:
                self._last_file_source = None
            elapsed = now - self._last_media_at
            recent_media = is_media and elapsed < 1
            if signature == self._last_content and (not force or recent_media):
                if image_cache_key is not None:
                    self._last_image_cache_key = image_cache_key
                return
            results = [self._on_event(item) for item in events]
            if CaptureResult.RETRY not in results:
                self._last_content = signature
                self._last_image_cache_key = image_cache_key
                if is_media:
                    self._last_file_source = source
                    self._last_media_at = time.monotonic()
        except Exception as exc:
            logger.warning("Clipboard capture failed (%s)", type(exc).__name__)
        finally:
            self._checking = False
            if self._check_pending:
                self._check_pending = False
                QTimer.singleShot(0, self._check_clipboard)

    def _on_primary_debounce_timeout(self):
        if (
            not self._timer.isActive()
            or not self._monitor_primary
            or self._on_event is None
        ):
            return
        try:
            if not self._clipboard.supportsSelection():
                return
            mime = self._clipboard.mimeData(QClipboard.Mode.Selection)
            if mime is None or self._is_secret(mime):
                return
            text = self._clipboard.text(QClipboard.Mode.Selection)
            _, signature = self._text_snapshot(text)
            primary_digest = self._text_digest(text)
            if (
                len(text.strip()) < 2
                or primary_digest == self._last_primary_content
                or signature == self._last_content
            ):
                return
            result = self._on_event(
                ClipboardEvent("text", text, source_app="primary_selection")
            )
            if result == CaptureResult.RETRY:
                self._primary_debounce_timer.start()
                return
            self._last_primary_content = primary_digest
            if result == CaptureResult.IGNORED or result is False:
                return
            if self._sync_primary_to_clipboard:
                self._last_content = signature
                self._last_image_cache_key = None
                self.mark_self_paste()
                self._clipboard.setText(text, QClipboard.Mode.Clipboard)
                self._clear_self_paste()
        except Exception as exc:
            logger.warning("PRIMARY capture failed (%s)", type(exc).__name__)

    def recheck_clipboard(self):
        self._last_content = None
        self._last_primary_content = None
        self._last_image_cache_key = None
        self._last_image_poll_at = 0.0
        if self._monitor_primary:
            self._on_selection_changed()

    def paste_to_primary(self, text: str) -> None:
        """Write text to PRIMARY selection without triggering recapture."""
        if not text or not self._clipboard.supportsSelection():
            return
        self._last_primary_content = self._text_digest(text)
        self._clipboard.setText(text, QClipboard.Mode.Selection)

    def paste_item(self, item: dict[str, Any]):
        content, kind = item.get("content", ""), item.get("type")
        if kind not in ("text", "image", "video"):
            return
        self.mark_self_paste()
        try:
            if kind == "image":
                image = QImage(content)
                if not image.isNull():
                    self._last_content = self._image_signature(image)
                    self._last_image_cache_key = image.cacheKey()
                    self._last_image_poll_at = time.monotonic()
                    self._clipboard.setImage(image)
                    return
            _, self._last_content = self._text_snapshot(content)
            self._last_image_cache_key = None
            self._last_primary_content = self._text_digest(content)
            self._clipboard.setText(content)
            if kind == "text" and self._clipboard.supportsSelection():
                self._clipboard.setText(content, QClipboard.Mode.Selection)
        finally:
            self._clear_self_paste()
