"""Read 2FA QR codes with the webcam for the Add 2FA dialog.

Used for QR codes shown on another device, such as Google Authenticator's
Transfer accounts → Export screen on a phone, which usually can't be
screenshotted. Frames are decoded in memory and never saved.
"""

from __future__ import annotations

import time
from typing import Callable

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget,
)

SCAN_INTERVAL_S = 0.18      # read at most ~5 camera frames a second
PREVIEW_INTERVAL_S = 0.06   # redraw the preview at most ~15 times a second
CLOSE_DELAY_MS = 900        # leave the "✓" on screen briefly before closing


class WebcamQrDialog(QDialog):
    """Show the camera and pass each new QR text to *on_text*.

    *on_text(text)* returns ``(message, finished)``: the message is shown under
    the preview, and the dialog closes itself once *finished* is true.
    """

    def __init__(self, on_text: Callable[[str], tuple[str, bool]],
                 parent: QWidget | None = None, *, use_camera: bool = True):
        super().__init__(parent)
        self._on_text = on_text
        self._seen: set[str] = set()
        self._last_scan = 0.0
        self._last_preview = 0.0
        self._camera = None
        self._session = None
        self._sink = None
        self.finished_scan = False
        self.setObjectName("VaultUnlockDialog")
        self.setWindowTitle("Scan with webcam")
        self.setModal(True)
        self.setMinimumWidth(500)

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(8)
        intro = QLabel(
            "Hold the QR code up to this computer's camera: a site's 2FA QR "
            "code, or Google Authenticator's <b>Transfer accounts → Export</b> "
            "screen. If it shows several QR codes, show each one.")
        intro.setWordWrap(True)
        root.addWidget(intro)

        self.camera_box = QComboBox()
        self.camera_box.hide()
        self.camera_box.currentIndexChanged.connect(self._start_camera)
        root.addWidget(self.camera_box)
        # A plain label fed from a QVideoSink. QVideoWidget inside a nested
        # dialog crashes Qt 6.11's FFmpeg camera backend on X11.
        self.preview = QLabel()
        self.preview.setMinimumSize(440, 300)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setStyleSheet("background: #000; border-radius: 8px;")
        self.preview.setVisible(use_camera)
        root.addWidget(self.preview)
        self.status = QLabel("Looking for a QR code…")
        self.status.setWordWrap(True)
        root.addWidget(self.status)

        buttons = QHBoxLayout()
        buttons.addStretch()
        self.done_btn = QPushButton("Done")
        self.done_btn.clicked.connect(self.accept)
        buttons.addWidget(self.done_btn)
        root.addLayout(buttons)
        self.finished.connect(self._stop)
        if use_camera:
            # Start once the dialog's event loop is running.
            QTimer.singleShot(0, self._list_cameras)

    # ── Camera ──

    def _list_cameras(self) -> None:
        try:
            from PyQt6.QtMultimedia import QMediaDevices
        except ImportError:
            self._no_camera("Camera support isn't available in this build.")
            return
        cameras = QMediaDevices.videoInputs()
        if not cameras:
            self._no_camera("No camera found. Connect a webcam, or use another "
                            "way to add the account.")
            return
        self.camera_box.blockSignals(True)
        for device in cameras:
            self.camera_box.addItem(device.description(), device)
        self.camera_box.blockSignals(False)
        self.camera_box.setVisible(len(cameras) > 1)
        self._start_camera(0)

    def _no_camera(self, text: str) -> None:
        self.camera_box.hide()
        self.preview.hide()
        self.status.setText("⚠ " + text)

    def _start_camera(self, index: int) -> None:
        from PyQt6.QtMultimedia import QCamera, QMediaCaptureSession, QVideoSink

        self._stop()
        if self.finished_scan or not self.isVisible():
            return
        device = self.camera_box.itemData(index)
        if device is None:
            return
        self._camera = QCamera(device, self)
        self._camera.errorOccurred.connect(
            lambda *_: self._no_camera("The camera couldn't be opened."))
        self._sink = QVideoSink(self)
        self._sink.videoFrameChanged.connect(self._on_frame)
        self._session = QMediaCaptureSession(self)
        self._session.setCamera(self._camera)
        self._session.setVideoSink(self._sink)
        self._camera.start()

    def _on_frame(self, frame) -> None:
        if self.finished_scan:
            return
        now = time.monotonic()
        preview_due = now - self._last_preview >= PREVIEW_INTERVAL_S
        scan_due = now - self._last_scan >= SCAN_INTERVAL_S
        if not (preview_due or scan_due):
            return
        image = frame.toImage()
        if image.isNull():
            return
        if preview_due:
            self._last_preview = now
            self.preview.setPixmap(QPixmap.fromImage(image).scaled(
                self.preview.size(), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.FastTransformation))
        if scan_due:
            self._last_scan = now
            self.feed_image(image)

    def _stop(self, *_args) -> None:
        if self._sink is not None:
            try:
                self._sink.videoFrameChanged.disconnect(self._on_frame)
            except TypeError:
                pass
        if self._camera is not None:
            self._camera.stop()
        if self._session is not None:
            self._session.setVideoSink(None)
            self._session.setCamera(None)
            self._session.deleteLater()
        if self._camera is not None:
            self._camera.deleteLater()
        if self._sink is not None:
            self._sink.deleteLater()
        self._camera = self._session = self._sink = None
        self.preview.clear()
        if self.finished_scan or not self.isVisible():
            self._seen.clear()      # QR texts can hold secrets

    # ── QR codes ──

    def feed_image(self, image) -> None:
        """Read QR codes from one camera frame (or any image)."""
        from core.security.qr_scan import QrUnavailable, decode_texts

        try:
            texts = decode_texts(image)
        except QrUnavailable as exc:
            self._no_camera(str(exc))
            QTimer.singleShot(0, self._stop)   # see feed_text
            return
        except ValueError:
            return
        for text in texts:
            self.feed_text(text)

    def feed_text(self, text: str) -> None:
        if self.finished_scan or text in self._seen:
            return
        self._seen.add(text)
        message, finished = self._on_text(text)
        self.status.setText(message)
        if finished:
            self.finished_scan = True
            # Never stop the camera inside its own frame callback: Qt's V4L2
            # backend keeps using the frame's buffer after it returns (crash).
            QTimer.singleShot(0, self._stop)
            QTimer.singleShot(CLOSE_DELAY_MS, self.accept)
