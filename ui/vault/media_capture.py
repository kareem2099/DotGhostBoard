"""Own the source at clipboard notification time and encrypt on one worker."""

import base64
import io
import os
import stat
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Lock

from PIL import Image
from PyQt6.QtCore import QBuffer, QIODevice, QObject, pyqtSignal
from PyQt6.QtGui import QImage

from core.clipboard.backends.qt_backend import QtClipboardBackend
from core.clipboard.events import Action
from core.security.profile_access import capture_lease
from core.security.vault.media_store import BLOCK
from core.security.vault import media_jobs
from .media_photo import DeviceStream, MAX_CONTAINER_BYTES, thumbnail


def preview(stream, kind):
    """Generate an optional in-memory cover."""
    duration = 0
    try:
        if kind == "video":
            fd = stream.fileno()
            path = f"/proc/self/fd/{fd}"
            safe = ["-v", "error", "-protocol_whitelist", "file,pipe",
                    "-format_whitelist", "mov,matroska,webm,avi,flv,asf"]
            probe = subprocess.run(
                ["ffprobe", *safe, "-show_entries", "format=duration",
                 "-of", "csv=p=0", path], pass_fds=(fd,),
                capture_output=True, timeout=5, check=True)
            duration = int(float(probe.stdout))
            cover = subprocess.run(
                ["ffmpeg", "-nostdin", *safe, "-i", path, "-frames:v", "1",
                 "-vf", "scale=240:160:force_original_aspect_ratio=decrease",
                 "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"],
                pass_fds=(fd,), capture_output=True, timeout=8, check=True)
            data = cover.stdout
        else:
            # Some container plugins buffer the entire encoded source on open.
            header = stream.read(12)
            stream.seek(0)
            if header[4:8] == b"ftyp":
                if stream.seek(0, os.SEEK_END) > MAX_CONTAINER_BYTES:
                    return "", duration
                stream.seek(0)
            with Image.open(stream) as img:
                cover = thumbnail(img, (240, 160)).convert("RGB")
                buffer = io.BytesIO()
                cover.save(buffer, "JPEG", quality=80)
                data = buffer.getvalue()
        return base64.b64encode(data).decode(), duration
    except (OSError, ValueError, subprocess.SubprocessError,
            Image.DecompressionBombError, OverflowError, SyntaxError):
        return "", duration
    finally:
        stream.seek(0)


class MediaCapture(QObject):
    changed = pyqtSignal()
    status = pyqtSignal(str)
    failed = pyqtSignal(str)
    migrated = pyqtSignal(int)

    def __init__(self, dashboard, controller):
        super().__init__(dashboard)
        self.dashboard = dashboard
        self.service = controller.service
        self.store = self.service.media
        self.executor = ThreadPoolExecutor(1, thread_name_prefix="media-vault")
        self.status.connect(dashboard.statusBar().showMessage)
        self.failed.connect(self.report)
        self.migrated.connect(
            lambda uid: dashboard.history_controller.remove_card(uid))
        self.setup_failed = False
        self.closed = False
        self.active = set()
        self.job_lock = Lock()
        controller.vault_unlocked.connect(self.prepare)
        self.prepare()

    def report(self, message):
        self.status.emit(message)
        tray = getattr(self.dashboard, "tray_manager", None)
        if tray:
            tray.show_message(
                "Media Vault", message, category="security",
                dedupe_key="media-import-error", cooldown=15)

    def prepare(self):
        if self.service.is_unlocked:
            try:
                self.store.prepare(self.service._require_unlocked())
                self.setup_failed = False
                self.retry()
            except Exception:
                self.setup_failed = True
                self.failed.emit("Media Vault setup failed. Check storage.")

    def retry(self):
        if not self.service.is_unlocked:
            return
        private = self.service.media_private()
        for path in media_jobs.folder(self.store).glob("*"):
            if len(path.name) != 32:
                continue
            with self.job_lock:
                if path in self.active:
                    continue
            try:
                job = media_jobs.read(path, private)
                source = open(job["path"], "rb")
                try:
                    if media_jobs.identity(source) != job["identity"]:
                        raise ValueError("Original file changed.")
                    self.queue_file(source, job["kind"], job["pending"],
                                    job["history_id"], path)
                except Exception:
                    source.close()
                    raise
            except Exception:
                self.failed.emit("An interrupted import needs its original "
                                 "file. Restore it and use Retry imports.")

    def cancel_pending(self):
        if not self.service.is_unlocked:
            return
        with self.job_lock:
            for path in media_jobs.folder(self.store).glob("?" * 32):
                if path not in self.active:
                    path.unlink(missing_ok=True)

    def submit(self, task, *args):
        if self.closed:
            raise RuntimeError("Media Vault is closing.")
        future = self.executor.submit(task, *args)

        def done(result):
            try:
                result.result()
            except Exception as exc:
                message = (str(exc) if isinstance(exc, ValueError)
                           else "Check permissions and free disk space.")
                self.failed.emit("Media operation failed. " + message)
            else:
                self.changed.emit()
        future.add_done_callback(done)
        return future

    def capture(self, event, action):
        if (event.content_type not in ("image", "video") or
                not self.dashboard.security_service.has_master_password()):
            return False
        if self.setup_failed or not self.store.path.exists():
            inbox = self.dashboard.security_service.capture_inbox
            if not self.setup_failed and inbox.available:
                return False
            message = "Unlock the Vault once to enable media capture."
            self.failed.emit(message)
            watcher = getattr(self.dashboard, "watcher", None)
            if watcher is not None:
                watcher._vault_check_pending = True
            return True
        pending = []
        if action == Action.VAULT_CHECK_REQUIRED:
            pending = [v for v in (event.source_text, event.content)
                       if isinstance(v, str)]
        self.enqueue(event.content, event.content_type, pending=pending)
        return True

    def import_path(self, path, history_id=None):
        event = QtClipboardBackend._file_event(str(path))
        if not event:
            raise ValueError("Choose a supported local image or video.")
        self.enqueue(str(path), event.content_type, history_id=history_id)

    def enqueue(self, source, kind, pending=(), history_id=None):
        if isinstance(source, QImage):
            source = QImage(source)
            name = time.strftime("Clipboard %Y-%m-%d %H-%M-%S.png")
        else:
            name = Path(source).name
            source = open(source, "rb")
            try:
                job = media_jobs.remember(self.store, source, kind, pending,
                                          history_id)
                return self.queue_file(source, kind, pending, history_id, job)
            except Exception:
                source.close()
                raise
        lease = capture_lease()
        try:
            future = self.submit(self._write, source, name, kind, pending,
                                 history_id)
        except BaseException:
            lease.close()
            raise
        future.add_done_callback(lambda _: lease.close())
        return future

    def queue_file(self, source, kind, pending, history_id, path):
        with self.job_lock:
            self.active.add(path)

        def write():
            try:
                self._write(source, Path(source.name).name, kind, pending,
                            history_id)
                path.unlink(missing_ok=True)
            finally:
                with self.job_lock:
                    self.active.discard(path)
        return self.submit(write)

    def _write(self, source, name, kind, pending, history_id):
        if isinstance(source, QImage):
            buf = QBuffer()
            buf.open(QIODevice.OpenModeFlag.ReadWrite)
            if not source.save(buf, "PNG"):
                raise ValueError("Could not encode the clipboard image.")
            source = DeviceStream(buf)
        with source:
            memory = isinstance(source, DeviceStream)
            if memory:
                size = source.device.size()
            else:
                original = os.fstat(source.fileno())
                if not stat.S_ISREG(original.st_mode):
                    raise ValueError("Choose a regular local media file.")
                size = original.st_size

            def unchanged():
                if not memory:
                    current = os.fstat(source.fileno())
                    if current.st_mtime_ns != original.st_mtime_ns:
                        raise ValueError("File changed during import. Retry.")

            cover, duration = preview(source, kind)
            info = dict(name=name, kind=kind, cover=cover, duration=duration,
                        favorite=False, folder="", tags="", pending=pending)
            private = (self.service.media_private()
                       if self.service.is_unlocked and not pending else None)

            def progress(n):
                if n == size or n % (16 * BLOCK) == 0:
                    self.status.emit(f"Encrypting media · {100*n//size}%")

            uid = self.store.add(source, size, info, progress, private,
                                 unchanged)
            if history_id is not None:

                # Verify the committed copy and the original identity before
                # removing the old history entry. Never unlink a source file.
                private = self.service.media_private()
                entry = next(e for e in self.store.entries(private)
                             if e[0] == uid)
                self.store.verify(*entry)
                unchanged()
                from core.storage.database import _db, get_thumb_dir
                with _db() as db:
                    removed = db.execute(
                        "DELETE FROM clipboard_items WHERE id=? AND type=? "
                        "AND content=?", (history_id, kind, source.name)
                    ).rowcount
                if removed:
                    from core import media
                    owned = {Path(media.CAPTURES_DIR).resolve(),
                             Path(media.PINS_DIR).resolve()}
                    src = Path(source.name)
                    with _db() as db:
                        shared = db.execute(
                            "SELECT 1 FROM clipboard_items WHERE content=? "
                            "OR preview=? LIMIT 1", (str(src), str(src))
                        ).fetchone()
                    if (not shared and not src.is_symlink()
                            and src.parent.resolve() in owned
                            and src.exists() and os.path.samestat(
                                src.stat(), os.fstat(source.fileno()))):
                        src.unlink()
                    Path(get_thumb_dir(), f"{history_id}.png").unlink(
                        missing_ok=True)
                    self.migrated.emit(history_id)
            self.status.emit("Saved to Media Vault (Ctrl+Shift+M to view).")

    def shutdown(self):
        self.closed = True
        self.executor.shutdown(wait=True)
