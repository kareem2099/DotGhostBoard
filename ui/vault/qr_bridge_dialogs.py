"""
ui/vault/qr_bridge_dialogs.py
─────────────────────────────
The QR bridge between DotGhostBoard for Linux and Android, with no network.

* Send to phone: show the transfer code, then the QR codes one after another
  for the phone's camera.
* Receive from phone: read the phone's QR codes with the webcam, then ask
  for the transfer code the phone showed.

The format is in docs/mobile/qr-bridge.md. Camera frames stay in memory and
are dropped as soon as they've been read.
"""

from __future__ import annotations

import io
import time

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QImage, QPixmap
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core.security import qr_bridge
from core.security.qr_bridge import BridgeError, Receiver, WrongCode

ADVANCE_MS = 1600          # time each QR code stays up while sending
SCAN_INTERVAL_S = 0.18     # read at most ~5 camera frames a second


QR_SIDE = 400              # pixels; every module gets the same whole number of pixels


def qr_pixmap(text: str, side: int = QR_SIDE) -> QPixmap:
    import qrcode

    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=2)
    qr.add_data(text)
    qr.make(fit=True)
    qr.box_size = max(2, side // (qr.modules_count + 2 * qr.border))
    buf = io.BytesIO()
    qr.make_image().save(buf, format="PNG")
    image = QImage.fromData(buf.getvalue(), "PNG")
    buf.seek(0)
    buf.truncate()
    return QPixmap.fromImage(image)


class SendToPhoneDialog(QDialog):
    """Transfer code first, then the QR codes, until the transfer expires."""

    def __init__(self, outgoing, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("VaultUnlockDialog")
        self.setWindowTitle("Send to phone")
        self.setModal(True)
        self.setMinimumWidth(460)
        self._parts = list(outgoing.parts)
        self._index = 0
        self._until = time.monotonic() + qr_bridge.MAX_AGE_S

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(10)
        self.pages = QStackedWidget()
        root.addWidget(self.pages)

        # Page 1: the transfer code.
        intro = QWidget()
        lay = QVBoxLayout(intro)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        step = QLabel(
            f"<b>Sending {outgoing.count} 2FA account"
            f"{'s' if outgoing.count != 1 else ''}.</b><br>On your phone, open "
            "DotGhostBoard → 2FA → Scan QR. When it has read every code, "
            "type this transfer code on the phone:")
        step.setWordWrap(True)
        lay.addWidget(step)
        self.code_label = QLabel(qr_bridge.format_code(outgoing.code))
        self.code_label.setObjectName("BridgeCode")
        self.code_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.code_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.code_label.setStyleSheet(
            "color: #00ff41; padding: 14px; font-family: monospace;"
            " font-size: 34px; font-weight: 700; letter-spacing: 3px;")
        lay.addWidget(self.code_label)
        hint = QLabel("The code is never inside the QR codes, so a photo of the "
                      "screen alone is useless. Don't share it.")
        hint.setObjectName("OtpLinks")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.show_btn = QPushButton(f"Show the QR codes ({len(self._parts)})")
        self.show_btn.setObjectName("VaultAddBtn")
        self.show_btn.clicked.connect(self._show_codes)
        lay.addWidget(self.show_btn)
        self.pages.addWidget(intro)

        # Page 2: the QR codes.
        codes = QWidget()
        lay = QVBoxLayout(codes)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self.qr_label = QLabel()
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_label.setStyleSheet("background: white; border-radius: 10px; padding: 8px;")
        self.qr_label.setMinimumSize(QR_SIDE + 16, QR_SIDE + 16)
        lay.addWidget(self.qr_label)
        nav = QHBoxLayout()
        self.prev_btn = QPushButton("◀")
        self.prev_btn.clicked.connect(lambda: self._step(-1))
        self.part_label = QLabel()
        self.part_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pause_btn = QPushButton("Pause")
        self.pause_btn.clicked.connect(self._toggle_pause)
        self.next_btn = QPushButton("▶")
        self.next_btn.clicked.connect(lambda: self._step(1))
        for w in (self.prev_btn, self.part_label, self.pause_btn, self.next_btn):
            nav.addWidget(w, 1 if w is self.part_label else 0)
        lay.addLayout(nav)
        self.back_btn = QPushButton("Show the transfer code again")
        self.back_btn.clicked.connect(lambda: self.pages.setCurrentIndex(0))
        lay.addWidget(self.back_btn)
        self.pages.addWidget(codes)

        bottom = QHBoxLayout()
        self.timer_label = QLabel()
        self.timer_label.setObjectName("OtpLinks")
        close = QPushButton("Done")
        close.clicked.connect(self.accept)
        bottom.addWidget(self.timer_label, 1)
        bottom.addWidget(close)
        root.addLayout(bottom)

        self._advance = QTimer(self)
        self._advance.timeout.connect(lambda: self._step(1))
        self._clock = QTimer(self)
        self._clock.timeout.connect(self._tick)
        self._clock.start(500)
        self._tick()
        multi = len(self._parts) > 1
        for w in (self.prev_btn, self.pause_btn, self.next_btn):
            w.setVisible(multi)
        self.finished.connect(self._clear)

    def _show_codes(self) -> None:
        self.pages.setCurrentIndex(1)
        self._render()
        if len(self._parts) > 1:
            self._advance.start(ADVANCE_MS)

    def _step(self, delta: int) -> None:
        if self._parts:
            self._index = (self._index + delta) % len(self._parts)
            self._render()

    def _toggle_pause(self) -> None:
        if self._advance.isActive():
            self._advance.stop()
            self.pause_btn.setText("Play")
        else:
            self._advance.start(ADVANCE_MS)
            self.pause_btn.setText("Pause")

    def _render(self) -> None:
        self.qr_label.setPixmap(qr_pixmap(self._parts[self._index]))
        self.part_label.setText(f"Part {self._index + 1} of {len(self._parts)}")

    def _tick(self) -> None:
        left = int(self._until - time.monotonic())
        if left <= 0:
            self.reject()
            return
        self.timer_label.setText(f"Expires in {left // 60}:{left % 60:02d}")

    def _clear(self, *_args) -> None:
        self._advance.stop()
        self._clock.stop()
        self.qr_label.clear()
        self.code_label.clear()
        self._parts = []


class ReceiveFromPhoneDialog(QDialog):
    """Reads the phone's QR codes with a webcam, then opens the transfer."""

    def __init__(self, controller, parent: QWidget | None = None, *, use_camera: bool = True):
        super().__init__(parent)
        self._controller = controller
        self.setObjectName("VaultUnlockDialog")
        self.setWindowTitle("Receive from phone")
        self.setModal(True)
        self.setMinimumWidth(500)
        self.receiver = Receiver()
        self.result_counts: dict[str, int] | None = None
        self._last_scan = 0.0
        self._camera = None
        self._session = None

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 16)
        root.setSpacing(8)
        intro = QLabel(
            "On your phone, open DotGhostBoard → 2FA → ⋯ → Send to computer. "
            "Note the transfer code, tap <b>Show the QR codes</b>, and hold the "
            "phone up to this computer's camera.")
        intro.setWordWrap(True)
        root.addWidget(intro)

        self.camera_box = QComboBox()
        self.camera_box.hide()
        self.camera_box.currentIndexChanged.connect(self._start_camera)
        root.addWidget(self.camera_box)
        self.preview = None
        self.preview_holder = QVBoxLayout()
        root.addLayout(self.preview_holder)
        self.status = QLabel("Waiting for the first QR code…")
        self.status.setWordWrap(True)
        root.addWidget(self.status)

        row = QHBoxLayout()
        row.addWidget(QLabel("Transfer code:"))
        self.code_edit = QLineEdit()
        self.code_edit.setPlaceholderText("XXXXX-XXXXX")
        self.code_edit.setMaxLength(16)
        self.code_edit.textChanged.connect(self._update_buttons)
        self.code_edit.returnPressed.connect(self._open)
        row.addWidget(self.code_edit, 1)
        root.addLayout(row)
        self.error = QLabel()
        self.error.setObjectName("OtpLinks")
        self.error.setProperty("warn", True)
        self.error.setWordWrap(True)
        self.error.hide()
        root.addWidget(self.error)

        buttons = QHBoxLayout()
        self.restart_btn = QPushButton("Start over")
        self.restart_btn.clicked.connect(self._restart)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        self.receive_btn = QPushButton("Receive")
        self.receive_btn.setObjectName("VaultAddBtn")
        self.receive_btn.clicked.connect(self._open)
        buttons.addWidget(self.restart_btn)
        buttons.addStretch()
        buttons.addWidget(cancel)
        buttons.addWidget(self.receive_btn)
        root.addLayout(buttons)
        self._update_buttons()
        self.finished.connect(self._stop)
        if use_camera:
            self._list_cameras()

    # ── Camera ──

    def _list_cameras(self) -> None:
        try:
            from PyQt6.QtMultimedia import QMediaDevices
        except ImportError:
            self._no_camera("Camera support isn't available in this build.")
            return
        cameras = QMediaDevices.videoInputs()
        if not cameras:
            self._no_camera("No camera found. Connect a webcam, or send from this "
                            "computer to the phone instead.")
            return
        self.camera_box.blockSignals(True)
        for device in cameras:
            self.camera_box.addItem(device.description(), device)
        self.camera_box.blockSignals(False)
        self.camera_box.setVisible(len(cameras) > 1)
        self._start_camera(0)

    def _no_camera(self, text: str) -> None:
        self.camera_box.hide()
        self.status.setText("⚠ " + text)

    def _start_camera(self, index: int) -> None:
        from PyQt6.QtMultimedia import QCamera, QMediaCaptureSession
        from PyQt6.QtMultimediaWidgets import QVideoWidget

        self._stop()
        device = self.camera_box.itemData(index)
        if device is None:
            return
        if self.preview is None:
            self.preview = QVideoWidget()
            self.preview.setMinimumSize(440, 300)
            self.preview_holder.addWidget(self.preview)
        self._camera = QCamera(device)
        self._camera.errorOccurred.connect(
            lambda *_: self._no_camera("The camera couldn't be opened."))
        self._session = QMediaCaptureSession()
        self._session.setCamera(self._camera)
        self._session.setVideoOutput(self.preview)
        self.preview.videoSink().videoFrameChanged.connect(self._on_frame)
        self._camera.start()

    def _on_frame(self, frame) -> None:
        if self.receiver.complete:
            return
        now = time.monotonic()
        if now - self._last_scan < SCAN_INTERVAL_S:
            return
        self._last_scan = now
        image = frame.toImage()
        if image.isNull():
            return
        self.feed_image(image)

    def _stop(self, *_args) -> None:
        if self.preview is not None:
            try:
                self.preview.videoSink().videoFrameChanged.disconnect(self._on_frame)
            except TypeError:
                pass
        if self._camera is not None:
            self._camera.stop()
            self._camera.deleteLater()
            self._camera = None
        self._session = None

    # ── Parts ──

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
        if not qr_bridge.looks_like_part(text):
            self.status.setText("That QR code isn't from DotGhostBoard's Send to computer.")
            return
        try:
            self.receiver.add(text)
        except BridgeError as exc:
            self.status.setText("⚠ " + str(exc))
            return
        if self.receiver.complete:
            self.status.setText(f"✓ All {self.receiver.total} parts received. "
                                "Type the transfer code from the phone.")
            # Never stop the camera inside its own frame callback: Qt's V4L2
            # backend keeps using the frame's buffer after it returns (crash).
            QTimer.singleShot(0, self._stop)
            self.code_edit.setFocus()
        else:
            self.status.setText(f"Received {self.receiver.received} of "
                                f"{self.receiver.total} parts. Keep the phone steady…")
        self._update_buttons()

    def _code_ok(self) -> bool:
        try:
            qr_bridge.normalize_code(self.code_edit.text())
        except WrongCode:
            return False
        return True

    def _update_buttons(self, *_args) -> None:
        self.error.hide()
        self.receive_btn.setEnabled(self.receiver.complete and self._code_ok())

    def _restart(self) -> None:
        self.receiver.clear()
        self.status.setText("Waiting for the first QR code…")
        self._update_buttons()
        if self._camera is None and self.camera_box.count():
            self._start_camera(self.camera_box.currentIndex())

    def _open(self) -> None:
        if not self.receive_btn.isEnabled():
            return
        try:
            items = self.receiver.open(self.code_edit.text())
        except WrongCode:
            self._show_error("Wrong transfer code. Check the code on the phone.")
            return
        except BridgeError as exc:
            self.receiver.clear()
            self.receive_btn.setEnabled(False)
            self._show_error(f"{exc} Tap Start over.")
            return
        try:
            self.result_counts = self._controller.import_bridge_items(items)
        finally:
            self.receiver.clear()
        self.code_edit.clear()
        self.accept()

    def _show_error(self, text: str) -> None:
        self.error.setText("⚠ " + text)
        self.error.show()


def send_to_phone(panel, controller, confirm=None, dialog_cls=SendToPhoneDialog) -> bool:
    """Password check, then the send dialog. True if anything was shown."""
    from PyQt6.QtWidgets import QMessageBox

    from ui.vault.confirm_password import require_password

    confirm = confirm or (lambda: require_password(
        controller, "2FA secrets are about to leave this computer.", panel))
    if not controller.list_otp():
        QMessageBox.information(panel, "Send to phone", "There are no 2FA accounts to send.")
        return False
    if not confirm():
        return False
    dialog = dialog_cls(controller.bridge_transfer(), panel)
    controller.vault_locked.connect(dialog.reject)
    try:
        from ui.window_utils import prepare_dialog_for_current_workspace
        prepare_dialog_for_current_workspace(dialog)
    except Exception as exc:  # noqa: BLE001 - placement is cosmetic
        print(f"[Vault] Could not place the send dialog: {exc}")
    try:
        dialog.exec()
    finally:
        dialog.deleteLater()
    return True


def receive_from_phone(panel, controller, dialog_cls=ReceiveFromPhoneDialog) -> dict | None:
    dialog = dialog_cls(controller, panel)
    controller.vault_locked.connect(dialog.reject)
    try:
        from ui.window_utils import prepare_dialog_for_current_workspace
        prepare_dialog_for_current_workspace(dialog)
    except Exception as exc:  # noqa: BLE001 - placement is cosmetic
        print(f"[Vault] Could not place the receive dialog: {exc}")
    try:
        dialog.exec()
        return dialog.result_counts
    finally:
        dialog.deleteLater()
