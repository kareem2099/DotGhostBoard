"""
ui/vault/screen_qr.py
─────────────────────
Capture the screen to read a 2FA QR code.

Wayland (and any desktop with xdg-desktop-portal) goes through the
Screenshot portal with ``interactive`` set: the desktop shows its own capture
tool, the user picks the area with the QR code, and the portal hands us a
file. That file may show a 2FA secret, so it is wiped as soon as it's read.

Without the portal (plain X11), every screen is grabbed directly.
"""

from __future__ import annotations

import os
import secrets
import urllib.parse

from PyQt6.QtCore import QObject, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QGuiApplication, QImage

try:
    from PyQt6.QtDBus import (
        QDBusConnection,
        QDBusInterface,
        QDBusMessage,
    )
except ImportError:  # Qt built without D-Bus
    QDBusConnection = QDBusInterface = QDBusMessage = None

from core.security.qr_scan import wipe_file

PORTAL_SERVICE = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
PORTAL_TIMEOUT_MS = 180_000


def portal_file_path(uri: str) -> str | None:
    """Local path from the portal's file:// URI (None for anything else)."""
    parts = urllib.parse.urlsplit(uri or "")
    if parts.scheme != "file" or parts.netloc not in ("", "localhost"):
        return None
    path = urllib.parse.unquote(parts.path)
    return path if os.path.isabs(path) else None


def load_and_wipe(path: str) -> QImage:
    image = QImage(path)
    wipe_file(path)
    return image


class ScreenQrCapture(QObject):
    """Emits ``captured`` with screen images, or ``failed`` with a reason."""

    captured = pyqtSignal(list)        # list[QImage]
    failed = pyqtSignal(str)           # "" means the user cancelled

    def __init__(self, parent=None):
        super().__init__(parent)
        self._bus = None
        self._handle = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)

    def start(self) -> None:
        if not self._start_portal():
            QTimer.singleShot(350, self._grab_screens)

    # ── Portal ──

    def _start_portal(self) -> bool:
        if QDBusConnection is None:
            return False
        bus = QDBusConnection.sessionBus()
        if not bus.isConnected():
            return False
        token = "dotghost_" + secrets.token_hex(8)
        sender = bus.baseService().lstrip(":").replace(".", "_")
        self._bus = bus
        self._handle = f"{PORTAL_PATH}/request/{sender}/{token}"
        self._subscribe(self._handle)
        iface = QDBusInterface(PORTAL_SERVICE, PORTAL_PATH,
                               "org.freedesktop.portal.Screenshot", bus)
        if not iface.isValid():
            self._unsubscribe()
            return False
        reply = iface.call("Screenshot", "", {
            "handle_token": token, "interactive": True, "modal": True})
        if reply.type() == QDBusMessage.MessageType.ErrorMessage:
            self._unsubscribe()
            return False
        args = reply.arguments()
        actual = args[0].path() if args and hasattr(args[0], "path") else None
        if actual and actual != self._handle:      # portals older than 0.9
            self._unsubscribe()
            self._handle = actual
            self._subscribe(actual)
        self._timer.start(PORTAL_TIMEOUT_MS)
        return True

    def _subscribe(self, path: str) -> None:
        self._bus.connect(PORTAL_SERVICE, path, "org.freedesktop.portal.Request",
                          "Response", self._on_response)

    def _unsubscribe(self) -> None:
        if self._bus is not None and self._handle:
            self._bus.disconnect(PORTAL_SERVICE, self._handle,
                                 "org.freedesktop.portal.Request", "Response",
                                 self._on_response)
        self._handle = None

    @pyqtSlot(QDBusMessage if QDBusMessage is not None else object)
    def _on_response(self, message) -> None:
        self._timer.stop()
        self._unsubscribe()
        args = message.arguments()
        code = args[0] if args else 2
        results = args[1] if len(args) > 1 and isinstance(args[1], dict) else {}
        self.handle_portal_result(code, results)

    def handle_portal_result(self, code: int, results: dict) -> None:
        if code == 1:
            self.failed.emit("")
            return
        path = portal_file_path(str(results.get("uri", ""))) if code == 0 else None
        if not path:
            self.failed.emit("The desktop didn't share a screenshot.")
            return
        image = load_and_wipe(path)
        if image.isNull():
            self.failed.emit("The screenshot couldn't be read.")
            return
        self.captured.emit([image])

    def _on_timeout(self) -> None:
        self._unsubscribe()
        self.failed.emit("The screenshot took too long.")

    # ── Direct grab (X11) ──

    def _grab_screens(self) -> None:
        images = []
        for screen in QGuiApplication.screens():
            pixmap = screen.grabWindow(0)
            if not pixmap.isNull():
                images.append(pixmap.toImage())
        if images:
            self.captured.emit(images)
        else:
            self.failed.emit("This desktop doesn't let apps capture the screen.")
