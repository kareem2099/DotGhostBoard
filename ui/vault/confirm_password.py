"""
ui/vault/confirm_password.py
────────────────────────────
Ask for the Vault password again before 2FA secrets leave the app: a QR code
for a phone, or an export file. Being unlocked is not enough, because an
unlocked Vault may be in front of someone else.

After a correct password the question is not asked again for two minutes.
Three wrong passwords lock the Vault.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ui.widgets.password_input import PasswordInputWidget


class ConfirmPasswordDialog(QDialog):
    def __init__(self, controller, reason: str, parent: QWidget | None = None):
        super().__init__(parent)
        self._controller = controller
        self.setWindowTitle("Confirm it's you")
        self.setObjectName("VaultUnlockDialog")
        self.setWindowFlags(Qt.WindowType.Dialog
                            | Qt.WindowType.WindowStaysOnTopHint
                            | Qt.WindowType.FramelessWindowHint)
        self.setModal(True)
        self._build_ui(reason)
        self.setFixedWidth(420)
        self.ensurePolished()
        self.setFixedHeight(self.sizeHint().height())
        controller.vault_locked.connect(self.reject)
        QTimer.singleShot(80, self.pw_input.setFocus)

    def _build_ui(self, reason: str) -> None:
        independent = getattr(self._controller.service, "independent_password", False)
        root = QVBoxLayout(self)
        root.setContentsMargins(32, 26, 32, 22)
        root.setSpacing(0)

        title = QLabel("🛡️  Confirm it's you")
        title.setObjectName("VaultUnlockTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.reason_lbl = QLabel(reason)
        self.reason_lbl.setObjectName("VaultUnlockSubtitle")
        self.reason_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.reason_lbl.setWordWrap(True)
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setObjectName("VaultUnlockDivider")

        self.pw_input = PasswordInputWidget(
            placeholder="Vault password…" if independent else "Master password…",
            parent=self)
        self.pw_input.returnPressed.connect(self._on_submit)
        self.error_lbl = QLabel("")
        self.error_lbl.setObjectName("VaultUnlockError")
        self.error_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        cancel = QPushButton("Cancel")
        cancel.setObjectName("VaultUnlockCancelBtn")
        cancel.setFixedHeight(38)
        cancel.clicked.connect(self.reject)
        self.submit_btn = QPushButton("Continue")
        self.submit_btn.setObjectName("VaultUnlockSubmitBtn")
        self.submit_btn.setFixedHeight(38)
        self.submit_btn.setDefault(True)
        self.submit_btn.clicked.connect(self._on_submit)
        buttons.addWidget(cancel)
        buttons.addWidget(self.submit_btn)

        root.addWidget(title)
        root.addSpacing(6)
        root.addWidget(self.reason_lbl)
        root.addSpacing(16)
        root.addWidget(divider)
        root.addSpacing(18)
        root.addWidget(self.pw_input)
        root.addSpacing(6)
        root.addWidget(self.error_lbl)
        root.addSpacing(10)
        root.addLayout(buttons)

    def _on_submit(self) -> None:
        password = self.pw_input.text()
        self.pw_input.clear()
        if not password:
            self.error_lbl.setText("Enter your password.")
            return
        if self._controller.confirm_password(password):
            self.accept()
            return
        left = self._controller.confirm_tries_left
        if left:
            self.error_lbl.setText(
                f"Wrong password. {left} {'try' if left == 1 else 'tries'} left "
                "before the Vault locks.")


def require_password(controller, reason: str, parent: QWidget | None = None,
                     dialog_cls=ConfirmPasswordDialog) -> bool:
    """True once the user has proved they know the Vault password."""
    if not controller.is_unlocked:
        return False
    if controller.recently_confirmed():
        return True
    dialog = dialog_cls(controller, reason, parent)
    try:
        from ui.window_utils import prepare_dialog_for_current_workspace
        prepare_dialog_for_current_workspace(dialog)
    except Exception as exc:  # noqa: BLE001 - placement is cosmetic
        print(f"[Vault] Could not place the password check: {exc}")
    try:
        return dialog.exec() == QDialog.DialogCode.Accepted
    finally:
        dialog.deleteLater()
