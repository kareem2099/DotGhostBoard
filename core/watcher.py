"""
core/watcher.py
───────────────
Orchestrates clipboard monitoring by coordinating a ClipboardBackend,
a ClipboardPipeline (policy engine), and persistence/thumbnailing.
Emits Qt signals to the dashboard on new text, image, or video captures.
"""

import hashlib
import time
import logging
import os
from dataclasses import replace
from PyQt6.QtCore import QObject, pyqtSignal, pyqtSlot, QThread
from PyQt6.QtGui import QImage
from core.clipboard.events import CaptureResult
from core import storage, media
from core.clipboard import (
    ClipboardPipeline,
    ClipboardEvent,
    Action,
    ClipboardBackend,
    QtClipboardBackend,
)
from core.security.auto_tagger import apply_auto_tags

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────
# S002: Background thread for video thumbnail extraction
# ──────────────────────────────────────────────────────────
class _ThumbWorker(QThread):
    """Runs ffmpeg in a background thread — never blocks the UI."""

    done = pyqtSignal(int, str)  # (item_id, thumb_path)

    def __init__(self, video_path: str, item_id: int, parent=None):
        super().__init__(parent)
        self._video_path = video_path
        self._item_id = item_id

    def run(self):
        try:
            from core.thumbnailer import extract_video_thumb

            thumb = extract_video_thumb(self._video_path, self._item_id)
            if thumb:
                self.done.emit(self._item_id, thumb)
        except Exception as exc:
            logger.warning(
                "Thumbnail extraction failed (%s)", type(exc).__name__
            )


# ──────────────────────────────────────────────────────────
class ClipboardWatcher(QObject):
    """
    Orchestrator for clipboard events:
    Receives events from ClipboardBackend, validates through ClipboardPipeline,
    persists accepted clips, and signals the UI.
    """

    new_text_captured = pyqtSignal(int, str)  # (id, text)
    new_image_captured = pyqtSignal(int, str)  # (id, file_path)
    new_video_captured = pyqtSignal(int, str)  # (id, video_path)
    thumb_ready = pyqtSignal(int, str)  # (id, thumb_path)
    secret_candidate_detected = pyqtSignal(object)  # ClipboardEvent candidate
    known_secret_detected = pyqtSignal(object)
    vault_check_required = pyqtSignal(object)
    primary_fragment_replaced = pyqtSignal(int)  # (old_item_id)
    capture_failed = pyqtSignal(str)
    history_items_removed = pyqtSignal(list)

    def __init__(
        self,
        parent=None,
        pipeline: ClipboardPipeline | None = None,
        backend: ClipboardBackend | None = None,
    ):
        super().__init__(parent)
        self._pipeline = pipeline or ClipboardPipeline()
        self._backend = backend or QtClipboardBackend(self)
        self._backend.set_on_event(self._on_clipboard_event)
        # keep refs so GC doesn't kill threads
        self._thumb_workers: list = []
        self._running: bool = False
        self._vault_check_pending: bool = False
        self.media_capture = None
        self._deferred_capture = None
        self._capture_sound_enabled: bool = False
        self._last_primary_id: int | None = None
        self._last_primary_text: str | None = None
        self._last_primary_time: float = 0.0

    @property
    def pipeline(self) -> ClipboardPipeline:
        return self._pipeline

    def set_pipeline(self, pipeline: ClipboardPipeline) -> None:
        self._pipeline = pipeline

    def set_deferred_capture(self, callback):
        self._deferred_capture = callback

    def replay_event(self, event):
        return self._on_clipboard_event(event, replay=True)

    @property
    def backend(self) -> ClipboardBackend:
        return self._backend

    def set_backend(self, backend: ClipboardBackend) -> None:
        was_running = self._running
        if was_running:
            self._backend.stop()
        self._backend.set_on_event(None)

        self._backend = backend
        self._backend.set_on_event(self._on_clipboard_event)

        if was_running:
            self._backend.start()

    @property
    def _is_self_paste(self) -> bool:
        """Backward-compatible access for tests inspecting self paste flag."""
        return getattr(self._backend, "_is_self_paste", False)

    @_is_self_paste.setter
    def _is_self_paste(self, value: bool) -> None:
        if hasattr(self._backend, "_is_self_paste"):
            self._backend._is_self_paste = value

    # ─────────────────────────────────────────
    def start(self):
        if self._running:
            return
        storage.init_db()
        self._backend.start()
        self._running = True

    def stop(self):
        if not self._running:
            return
        self._backend.stop()
        self._running = False
        self._last_primary_id = None
        self._last_primary_text = None
        self._last_primary_time = 0.0

    def mark_self_paste(self):
        """Notify backend to avoid capturing the app's own paste action."""
        self._backend.mark_self_paste()

    def shutdown(self):
        """Stop capture and let bounded thumbnail jobs finish before Qt
        destruction."""
        self.stop()
        for worker in tuple(self._thumb_workers):
            worker.wait()

    def recheck_clipboard(self):
        if not self._vault_check_pending:
            return
        recheck = getattr(self._backend, "recheck_clipboard", None)
        if recheck:
            self._vault_check_pending = False
            recheck()

    def paste_item_to_clipboard(self, item: dict):
        """Restore item back to system clipboard via backend."""
        self._backend.paste_item(item)

    def paste_to_primary(self, text: str) -> None:
        """Restore text to PRIMARY selection without triggering recapture."""
        paste_primary = getattr(self._backend, "paste_to_primary", None)
        if paste_primary:
            paste_primary(text)

    def set_monitor_primary(self, enabled: bool) -> None:
        """Enable or disable primary selection monitoring on the backend."""
        if not enabled:
            self._last_primary_id = None
        if hasattr(self._backend, "set_monitor_primary"):
            self._backend.set_monitor_primary(enabled)

    def set_sync_primary_to_clipboard(self, enabled: bool) -> None:
        """Configure whether primary mouse selection is synced to system
        CLIPBOARD (Ctrl+V)."""
        if hasattr(self._backend, "set_sync_primary_to_clipboard"):
            self._backend.set_sync_primary_to_clipboard(enabled)

    def set_capture_sound_enabled(self, enabled: bool) -> None:
        """Enable or disable subtle audio feedback on capture."""
        self._capture_sound_enabled = enabled

    # ─────────────────────────────────────────
    def _on_clipboard_event(
        self, event: ClipboardEvent, *, replay=False
    ) -> CaptureResult:
        try:
            return self._process_clipboard_event(event, replay=replay)
        except Exception as exc:
            logger.warning(
                "Clipboard processing failed (%s)", type(exc).__name__
            )
            self.capture_failed.emit(
                "Could not save clipboard data. Check storage and retry."
            )
            return CaptureResult.RETRY

    def _process_clipboard_event(
        self, event: ClipboardEvent, *, replay=False
    ) -> CaptureResult:
        """Single processing funnel for all clipboard events."""
        decision = (
            self._pipeline.process(event, apply_capture_policy=False)
            if replay
            else self._pipeline.process(event)
        )

        if decision.action == Action.IGNORE:
            self._last_primary_id = None
            return CaptureResult.IGNORED

        if (self.media_capture and decision.action in (
                Action.SAVE_NORMAL, Action.VAULT_CHECK_REQUIRED)
                and self.media_capture(event, decision.action)):
            return CaptureResult.IGNORED
        if (
            not replay
            and decision.action != Action.KNOWN_SECRET
            and self._deferred_capture
            and self._deferred_capture(event, decision.action)
        ):
            self._last_primary_id = None
            return CaptureResult.IGNORED
        if replay and decision.action == Action.VAULT_CHECK_REQUIRED:
            return CaptureResult.RETRY
        if decision.action == Action.VAULT_CHECK_REQUIRED:
            self._vault_check_pending = True

        if decision.action == Action.SECRET_CANDIDATE:
            self.secret_candidate_detected.emit(decision.payload)
            self._last_primary_id = None
            return CaptureResult.IGNORED
        if decision.action == Action.KNOWN_SECRET:
            self.known_secret_detected.emit(decision.payload)
            self._last_primary_id = None
            return CaptureResult.IGNORED
        if decision.action == Action.VAULT_CHECK_REQUIRED:
            self.vault_check_required.emit(decision.payload)
            self._last_primary_id = None
            return CaptureResult.IGNORED

        generated_image = None
        deduped_item_id: int | None = None
        if event.content_type == "image" and isinstance(event.content, QImage):
            png_bytes = media.encode_qimage_png(event.content)
            if png_bytes is None:
                raise OSError("Could not encode the clipboard image.")
            png_hash = hashlib.sha256(png_bytes).hexdigest()
            dup = storage.bump_duplicate_image_by_hash(
                png_hash, len(png_bytes)
            )
            if dup is not None:
                deduped_item_id, existing_path = dup
                event = replace(
                    event, content=existing_path, preview=existing_path
                )
            else:
                generated_image = media.save_png_bytes(png_bytes)
                if generated_image is None:
                    raise OSError("Could not save the clipboard image.")
                event = replace(
                    event, content=generated_image, preview=generated_image
                )

        # Smart primary selection consolidation:
        # If user extended or refined an existing mouse selection within 3.0s,
        # replace intermediate fragment.
        now = time.monotonic()
        is_primary = getattr(event, "source_app", "") == "primary_selection"

        # Only freshly inserted PRIMARY fragments belong to this drag. A
        # content match can return an older saved clip that must never be
        # consolidated.
        existing = (
            storage.get_item_by_content(event.content) if is_primary else None
        )
        if deduped_item_id is not None:
            item_id = deduped_item_id
        else:
            try:
                item_id = storage.add_item(
                    event.content_type, event.content, preview=event.preview
                )
            except Exception:
                if generated_image:
                    try:
                        os.unlink(generated_image)
                    except OSError:
                        pass
                raise

        if (
            is_primary
            and self._last_primary_id is not None
            and self._last_primary_id != item_id
        ):
            if (
                (now - self._last_primary_time) < 3.0
                and self._last_primary_text
                and (
                    event.content.startswith(self._last_primary_text)
                    or event.content.endswith(self._last_primary_text)
                    or self._last_primary_text.startswith(event.content)
                )
            ):
                try:
                    previous = storage.get_item_by_id(self._last_primary_id)
                    if (
                        previous
                        and not previous.get("is_secret")
                        and previous.get("copy_count", 1) == 1
                        and previous.get("content") == self._last_primary_text
                        and storage.delete_item(self._last_primary_id)
                    ):
                        self.primary_fragment_replaced.emit(
                            self._last_primary_id
                        )
                except Exception:
                    pass

        if is_primary:
            self._last_primary_id = item_id if existing is None else None
            self._last_primary_text = event.content
            self._last_primary_time = now
            try:
                storage.add_tag(item_id, "mouse")
            except Exception:
                pass
        else:
            self._last_primary_id = None
            self._last_primary_text = None
            self._last_primary_time = 0.0

        if self._capture_sound_enabled:
            try:
                from core.audio import play_capture_sound

                play_capture_sound()
            except Exception:
                pass

        try:
            from ui.settings._io import load_settings
            from core.constants import HISTORY_MAX_ITEMS, HISTORY_PURGE_CHUNK

            removed = []
            storage.auto_purge_history(
                max_items=load_settings().get(
                    "max_history", HISTORY_MAX_ITEMS
                ),
                chunk=HISTORY_PURGE_CHUNK,
                removed_ids=removed,
            )
            if removed:
                self.history_items_removed.emit(removed)
        except Exception as exc:
            logger.warning(
                "Clipboard history cleanup failed (%s)", type(exc).__name__
            )

        if event.content_type == "text":
            # Auto-tag new text items (non-blocking: runs in same thread,
            # sub-ms)
            apply_auto_tags(item_id, event.content)
            self.new_text_captured.emit(item_id, event.content)
        elif event.content_type == "image":
            self.new_image_captured.emit(item_id, event.content)
        elif event.content_type == "video":
            self.new_video_captured.emit(item_id, event.content)
            media.log_video_path(event.content)
            self._start_thumb_worker(event.content, item_id)
        return CaptureResult.ACCEPTED

    # ─────────────────────────────────────────
    # S002: Video thumbnail
    # ─────────────────────────────────────────
    def _start_thumb_worker(self, video_path: str, item_id: int):
        if any(
            worker._item_id == item_id and worker.isRunning()
            for worker in self._thumb_workers
        ):
            return
        worker = _ThumbWorker(video_path, item_id, self)
        worker.done.connect(self._on_thumb_done)
        worker.finished.connect(self._on_worker_finished)
        self._thumb_workers.append(worker)
        worker.start()

    @pyqtSlot()
    def _on_worker_finished(self):
        worker = self.sender()
        if worker in self._thumb_workers:
            self._thumb_workers.remove(worker)
        worker.deleteLater()

    @pyqtSlot(int, str)
    def _on_thumb_done(self, item_id: int, thumb_path: str):
        try:
            if storage.get_item_by_id(item_id) is None:
                from core.thumbnailer import delete_thumb

                delete_thumb(item_id)
                return
            storage.update_preview(item_id, thumb_path)
        except Exception as exc:
            logger.warning(
                "Thumbnail persistence failed (%s)", type(exc).__name__
            )
            self.capture_failed.emit(
                "Could not save a video thumbnail. Check storage and retry."
            )
            return
        self.thumb_ready.emit(item_id, thumb_path)
