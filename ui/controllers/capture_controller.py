"""
Keep authenticated background capture separate from access to the Dashboard.
"""

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from core import crypto, storage
from core.clipboard.events import Action, CaptureResult


class CaptureController(QObject):
    media_replay_finished = pyqtSignal()

    def __init__(self, dashboard):
        super().__init__(dashboard)
        self._dashboard = dashboard
        # No decryption key is needed to seal events before authentication.
        self.authorized = not dashboard._is_locked()
        self._history_dirty = False
        self._replaying = False
        self._media_replay = None
        self.media_replay_finished.connect(
            self.replay_pending, Qt.ConnectionType.QueuedConnection)

    def attach(self, watcher):
        watcher.pipeline.set_app_filter_checker(
            lambda _source: self._dashboard._app_filter.should_capture()
        )
        media = getattr(self._dashboard, "media_capture", None)
        if media:
            watcher.media_capture = media.capture
        watcher.set_deferred_capture(self._defer_capture)
        watcher.capture_failed.connect(self._dashboard.statusBar().showMessage)
        watcher.history_items_removed.connect(
            lambda ids: [
                self._present("remove_card", item_id) for item_id in ids
            ]
        )
        watcher.new_text_captured.connect(self._text_captured)
        watcher.new_image_captured.connect(
            lambda *args: self._present("on_image_captured", *args)
        )
        watcher.new_video_captured.connect(
            lambda *args: self._present("on_video_captured", *args)
        )
        watcher.thumb_ready.connect(
            lambda *args: self._present("on_thumb_ready", *args)
        )
        watcher.primary_fragment_replaced.connect(
            lambda *args: self._present("remove_card", *args)
        )

    def _present(self, method, *args):
        if self._dashboard._is_locked():
            self._history_dirty = True
            return
        getattr(self._dashboard.history_controller, method)(*args)

    def _text_captured(self, item_id, text):
        self._present("on_text_captured", item_id, text)
        # Session locking still stops all network access and outbound sync.
        if not self._dashboard._is_locked() and not self._replaying:
            self._dashboard.sync_controller.broadcast_text(text)

    def _media_store_ready(self):
        media = getattr(self._dashboard, "media_capture", None)
        if media is None:
            return True
        return not media.setup_failed and media.store.path.exists()

    def _defer_capture(self, event, action):
        service = self._dashboard.security_service
        if not service.has_master_password():
            return False
        media_unready = (
            event.content_type in ("image", "video")
            and not self._media_store_ready()
        )
        if (
            not self.authorized
            or not service.vault.recognition_ready
            or action == Action.VAULT_CHECK_REQUIRED
            or media_unready
            or (
                self._dashboard._is_locked()
                and action == Action.SECRET_CANDIDATE
            )
        ):
            from core.security.capture_inbox import CaptureInboxError

            try:
                service.capture_inbox.append(event)
            except CaptureInboxError as exc:
                # Dropped, never saved in plaintext instead.
                self._dashboard.statusBar().showMessage(str(exc))
                return True
            self._dashboard.statusBar().showMessage(
                "Clipboard saved encrypted. Unlock to review."
            )
            return True
        return False

    def replay_pending(self):
        dashboard = self._dashboard
        service = dashboard.security_service
        watcher = getattr(dashboard, "watcher", None)
        if (
            self._replaying
            or not watcher
            or dashboard._is_locked()
            or not service.active_key
            or not service.vault.recognition_ready
        ):
            return

        def consume(event):
            decision = watcher.pipeline.process(
                event, apply_capture_policy=False
            )
            media = getattr(dashboard, "media_capture", None)
            if (media and event.content_type in ("image", "video")
                    and decision.action == Action.SAVE_NORMAL):
                if not self._media_store_ready():
                    return False
                # Acknowledge old inbox rows only after the media transaction
                # commits. Leave the row intact on failure or shutdown.
                token = event.content_type, event.timestamp
                if not self._media_replay or self._media_replay[0] != token:
                    future = media.enqueue(event.content, event.content_type)
                    self._media_replay = token, future
                    future.add_done_callback(
                        lambda _: self.media_replay_finished.emit())
                    return False
                _, future = self._media_replay
                if not future.done():
                    return False
                self._media_replay = None
                return future.exception() is None
            if decision.action == Action.SECRET_CANDIDATE:
                # Persist before acknowledging: a toast alone cannot survive
                # exit.
                storage.add_encrypted_item(
                    crypto.encrypt(event.content, service.active_key)
                )
                self._history_dirty = True
                return True
            return watcher.replay_event(event) != CaptureResult.RETRY

        self._replaying = True
        try:
            service.capture_inbox.replay(service.active_key, consume)
            if service.capture_inbox.error:
                dashboard.statusBar().showMessage(service.capture_inbox.error)
            if self._history_dirty:
                dashboard.history_controller.reload()
                self._history_dirty = False
        except Exception:
            dashboard.statusBar().showMessage(
                "Pending encrypted captures were preserved. Unlock to retry."
            )
        finally:
            self._replaying = False

    def session_changed(self, locked):
        if not locked:
            self.authorized = True
            self.replay_pending()
            if self._history_dirty:
                self._dashboard.history_controller.reload()
                self._history_dirty = False
        self.refresh()

    @property
    def ready(self):
        service = self._dashboard.security_service
        return (
            not service.has_master_password()
            or (self.authorized and service.vault.recognition_ready)
            or service.capture_inbox.available
        )

    def refresh(self):
        watcher = getattr(self._dashboard, "watcher", None)
        if watcher:
            if self.ready and not self._dashboard._is_monitoring_paused:
                watcher.start()
            else:
                watcher.stop()
