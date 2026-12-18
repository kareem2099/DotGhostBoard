"""Bridge the profile reminder schedule to the desktop tray and phone QR."""
import logging
import time

from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QDialog, QLabel, QVBoxLayout

from core.security.vault.database import get_vault_db_path
from core.security.vault.expiry_reminders import ExpiryReminders, phone_code


def show_phone_code(controller, summary, parent):
    import io
    import qrcode

    if not controller.is_unlocked:
        return
    code = phone_code(controller._service._require_unlocked(), summary)
    output = io.BytesIO()
    qrcode.make(code).save(output, format="PNG")
    pixmap = QPixmap()
    pixmap.loadFromData(output.getvalue(), "PNG")
    dialog = QDialog(parent)
    dialog.setWindowTitle("Remind me on my phone")
    layout = QVBoxLayout(dialog)
    label = QLabel()
    label.setPixmap(pixmap)
    layout.addWidget(label)
    layout.addWidget(QLabel("On Android open Token reminders → Scan QR.\n"
                            "Scan again after changing the date."))
    text = QLabel(code)
    text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    layout.addWidget(text)
    controller.vault_locked.connect(dialog.reject)
    try:
        dialog.exec()
    finally:
        dialog.deleteLater()


def attach_reminders(dashboard, controller, panel):
    store = ExpiryReminders(controller._service._repo._db_path
                            or get_vault_db_path())

    def open_tokens():
        dashboard.show_and_raise()
        if dashboard._is_locked():
            return
        panel.show_panel()
        if controller.is_unlocked or panel._prompt_unlock():
            panel._on_category_selected("token")

    def notify(expired):
        tray = getattr(dashboard, "tray_manager", None)
        if not tray or not tray._notifications_allowed("security"):
            return False
        text = ("A token has expired." if expired else
                "A token expires within 24 hours.")
        tray.show_message("Token reminder", text + " Review your Vault.",
                          category="security", action_callback=open_tokens,
                          action_label="Review tokens")
        return True

    def deliver():
        try:
            store.deliver(time.time(), notify)
        except (OSError, ValueError) as error:
            logging.getLogger(__name__).warning(
                "Token reminder schedule unavailable: %s",
                type(error).__name__)

    def refresh():
        if controller.is_unlocked:
            try:
                store.sync(controller._service._require_unlocked(),
                           controller.list_secrets(category="token"))
            except (OSError, ValueError) as error:
                logging.getLogger(__name__).warning(
                    "Could not refresh token reminders: %s",
                    type(error).__name__)
                return
        deliver()

    timer = QTimer(controller)
    timer.timeout.connect(deliver)
    timer.start(60_000)
    controller.vault_unlocked.connect(refresh)
    controller.secrets_changed.connect(refresh)
    security = getattr(dashboard, "security_controller", None)
    if security is not None:
        security.lock_state_changed.connect(refresh)
    refresh()
