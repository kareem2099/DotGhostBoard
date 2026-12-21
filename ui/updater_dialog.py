import threading

from PyQt6.QtCore import Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
)

from core.config import APP_VERSION, GITHUB_REPO
from core.updater import (
    UpdateError,
    clean_updates_dir,
    download_update,
    fetch_verified_checksum,
    plan_update,
    update_file_path,
)

# Short titles for each failure kind; the worker supplies the details.
_ERROR_TITLES = {
    "network": "The download was interrupted.",
    "disk": "The update couldn't be saved.",
    "integrity": "The update failed its integrity check.",
    "signature": "The update couldn't be verified.",
    "error": "The update failed.",
}
# Failures a retry can fix; the others need a manual download.
_RETRYABLE = {"network", "disk", "error"}


def _mb(n: int) -> str:
    return f"{n / (1024 * 1024):.1f}"


# ─────────────────────────────────────────────
#  Background Worker
# ─────────────────────────────────────────────

class DownloadWorker(QThread):
    """Verifies the release's signed checksums, then downloads the update."""

    progress = pyqtSignal(int, int, int)          # percent, done, total bytes
    status = pyqtSignal(str)
    finished_download = pyqtSignal(str, str, str)  # path, asset_url, sha256
    error = pyqtSignal(str, str)                   # kind, message

    def __init__(self, asset_url: str, assets: list[dict]):
        super().__init__()
        self.asset_url = asset_url
        self.assets = assets
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self):
        try:
            self.status.emit("Checking the release signature…")
            plan = plan_update(self.assets, self.asset_url)
            sha256 = fetch_verified_checksum(plan)
            output_path = update_file_path(plan.asset_name)
            # Old downloads go; this update's partial file stays for resuming.
            clean_updates_dir(keep=(output_path + ".part",))
            self.status.emit("Downloading…")
            download_update(
                plan.asset_url,
                output_path,
                self.progress.emit,
                expected_sha256=sha256,
                cancel_event=self._cancel,
                status_callback=self.status.emit,
            )
            self.finished_download.emit(output_path, plan.asset_url, sha256)
        except UpdateError as exc:
            self.error.emit(exc.kind, str(exc))
        except Exception as exc:  # noqa: BLE001 — reported, never swallowed
            self.error.emit("error", f"Unexpected error: {exc}")


# ─────────────────────────────────────────────
#  Dialog
# ─────────────────────────────────────────────

class UpdaterDialog(QDialog):
    def __init__(self, update_info: dict, asset_url: str, parent=None):
        super().__init__(parent)
        self.update_info = update_info
        self.asset_url = asset_url
        self.worker: DownloadWorker | None = None
        self._close_when_stopped = False

        self.setObjectName("UpdaterDialog")
        self.setWindowTitle("Update Available")
        self.setModal(True)
        self.resize(500, 420)
        flags = (
            Qt.WindowType.Dialog | Qt.WindowType.WindowCloseButtonHint
        )
        self.setWindowFlags(flags)

        self._build_ui()

    # ── UI construction ──────────────────────────────────────────────────────

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 20)
        root.setSpacing(14)

        version = self.update_info.get("version", "")
        channel = (self.update_info.get("channel") or "stable").lower()
        badge = f"  [{channel.upper()}]" if channel != "stable" else ""
        title = QLabel(f"🚀  New Update: {version}{badge}")
        title.setObjectName("UpdaterTitle")
        root.addWidget(title)

        info = QLabel(f"You are currently running {APP_VERSION}.")
        info.setObjectName("UpdaterInfo")
        root.addWidget(info)

        self.browser = QTextBrowser()
        body = self.update_info.get("body", "No changelog provided.")
        self.browser.setMarkdown(body)
        self.browser.setObjectName("UpdaterBrowser")
        root.addWidget(self.browser)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setObjectName("UpdaterProgressBar")
        self.progress_bar.hide()
        root.addWidget(self.progress_bar)

        self.status_label = QLabel()
        self.status_label.setObjectName("UpdaterInfo")
        self.status_label.setWordWrap(True)
        self.status_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.status_label.hide()
        root.addWidget(self.status_label)

        btn_row = QHBoxLayout()

        self.release_btn = QPushButton("Open Release Page")
        self.release_btn.setObjectName("UpdaterCancelBtn")
        self.release_btn.clicked.connect(self._open_release_page)
        self.release_btn.hide()
        btn_row.addWidget(self.release_btn)

        btn_row.addStretch()

        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setObjectName("UpdaterCancelBtn")
        self.cancel_btn.clicked.connect(self._on_cancel_clicked)
        btn_row.addWidget(self.cancel_btn)

        self.download_btn = QPushButton("Download && Install")
        self.download_btn.setObjectName("UpdaterDownloadBtn")
        self.download_btn.clicked.connect(self._start_download)
        btn_row.addWidget(self.download_btn)

        root.addLayout(btn_row)

    def _release_page_url(self) -> str:
        tag = self.update_info.get("version", "")
        base = f"https://github.com/{GITHUB_REPO}/releases"
        return f"{base}/tag/{tag}" if tag else base

    def _open_release_page(self):
        QDesktopServices.openUrl(QUrl(self._release_page_url()))

    def _set_status(self, text: str, error: bool = False):
        self.status_label.setText(text)
        self.status_label.setStyleSheet("color: #ff6b6b;" if error else "")
        self.status_label.setVisible(bool(text))

    # ── Download flow ────────────────────────────────────────────────────────

    @property
    def downloading(self) -> bool:
        return bool(self.worker and self.worker.isRunning())

    def _start_download(self):
        if self.downloading:
            return
        self.download_btn.setEnabled(False)
        self.download_btn.setText("⏳ Preparing…")
        self.release_btn.hide()
        self.progress_bar.setValue(0)
        self.progress_bar.show()
        self._set_status("Checking the release signature…")
        self.cancel_btn.setText("Cancel Download")
        self.cancel_btn.setEnabled(True)

        self.worker = DownloadWorker(
            self.asset_url, self.update_info.get("assets", [])
        )
        self.worker.progress.connect(self._on_download_progress)
        self.worker.status.connect(self._set_status)
        self.worker.finished_download.connect(self._on_download_finished)
        self.worker.error.connect(self._on_error)
        self.worker.start()

    def _on_download_progress(self, percent: int, done: int, total: int):
        self.progress_bar.setValue(percent)
        self.download_btn.setText(f"⏳ Downloading… {percent}%")
        self._set_status(f"Downloading… {_mb(done)} of {_mb(total)} MB")

    def _on_cancel_clicked(self):
        if self.downloading:
            self._stop_download(close_after=True)
        else:
            self.reject()

    def _stop_download(self, close_after: bool):
        """Ask the worker to stop; it ends at the next chunk or timeout."""
        self._close_when_stopped = close_after
        self.cancel_btn.setEnabled(False)
        self.download_btn.setEnabled(False)
        self._set_status("Stopping the download…")
        self.worker.cancel()

    def _release_worker(self):
        if self.worker:
            self.worker.wait()
            self.worker.deleteLater()
            self.worker = None

    # ── Slots ────────────────────────────────────────────────────────────────

    def _on_download_finished(self, output_path: str, asset_url: str,
                              sha256: str):
        self._release_worker()
        self.progress_bar.setValue(100)
        self.download_btn.setText("⚙️ Installing…")
        self.accept()   # close the download dialog first

        # Open the terminal-style install log screen
        from ui.update_log_screen import UpdateLogScreen
        from ui.window_utils import prepare_dialog_for_current_workspace
        log_screen = UpdateLogScreen(
            downloaded_file=output_path,
            asset_url=asset_url,
            expected_sha256=sha256,
            new_version=self.update_info.get("version", "latest"),
            current_version=APP_VERSION,
            release_notes=self.update_info.get("body", ""),
            parent=self.parent(),
        )
        prepare_dialog_for_current_workspace(log_screen)
        log_screen.exec()

    def _on_error(self, kind: str, message: str):
        self._release_worker()
        if kind == "cancelled" and self._close_when_stopped:
            self.reject()
            return

        self.cancel_btn.setText("Close")
        self.cancel_btn.setEnabled(True)
        self.progress_bar.setVisible(kind in ("network", "cancelled"))

        if kind == "cancelled":
            self._set_status(
                "Download paused. Click Resume to continue where it stopped."
            )
            self.download_btn.setText("Resume Download")
            self.download_btn.setEnabled(True)
            return

        title = _ERROR_TITLES.get(kind, _ERROR_TITLES["error"])
        self._set_status(f"{title}\n{message}", error=True)
        if kind in _RETRYABLE:
            self.download_btn.setText("Try Again")
            self.download_btn.setEnabled(True)
        else:
            self.download_btn.setText("Download && Install")
            self.download_btn.setEnabled(False)
        self.release_btn.show()

    # ── Window close (X button) ───────────────────────────────────────────

    def closeEvent(self, event):
        # The worker may be blocked on a slow read: stop it, then close.
        if self.downloading:
            event.ignore()
            self._stop_download(close_after=True)
            return
        super().closeEvent(event)

    def reject(self):
        if self.downloading:
            self._stop_download(close_after=True)
            return
        super().reject()
