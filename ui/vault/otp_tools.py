"""
ui/vault/otp_tools.py
─────────────────────
The 2FA tab's tools:

  • Export — every 2FA account into one encrypted file (Aegis format) that
    Aegis on Android or DotGhostBoard itself can import. The Vault password
    is checked first; the file gets its own password.
  • Coverage — sites with a saved password but no 2FA yet, and 2FA accounts
    with no backup codes saved.
"""

from __future__ import annotations

import os
import time

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.security.otp_export import MIN_EXPORT_PASSWORD
from core.security.totp import OtpError
from ui.widgets.password_input import PasswordInputWidget

# ── Export ──────────────────────────────────────────────────────────────


class ExportPasswordDialog(QDialog):
    """Choose the password that will protect the export file."""

    def __init__(self, count: int, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Export 2FA accounts")
        self.setObjectName("VaultUnlockDialog")
        self.setModal(True)
        self.setMinimumWidth(440)
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 20)
        root.setSpacing(0)

        title = QLabel("📤  Export 2FA accounts")
        title.setObjectName("VaultUnlockTitle")
        intro = QLabel(
            f"{count} account{'s' if count != 1 else ''} will be saved in one "
            "encrypted file. Aegis Authenticator (Android) and DotGhostBoard can "
            "import it.\n\nChoose a password for the file. You'll need it to "
            "import, and there is no way to recover it.")
        intro.setObjectName("VaultUnlockSubtitle")
        intro.setWordWrap(True)
        self.pw_input = PasswordInputWidget(placeholder="File password…", parent=self)
        self.confirm_input = PasswordInputWidget(placeholder="Repeat the password…",
                                                 parent=self)
        self.confirm_input.returnPressed.connect(self._on_accept)
        self.error_lbl = QLabel("")
        self.error_lbl.setObjectName("VaultUnlockError")
        self.error_lbl.setWordWrap(True)

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        cancel = QPushButton("Cancel")
        cancel.setObjectName("VaultUnlockCancelBtn")
        cancel.setFixedHeight(36)
        cancel.clicked.connect(self.reject)
        self.ok_btn = QPushButton("Choose where to save…")
        self.ok_btn.setObjectName("VaultUnlockSubmitBtn")
        self.ok_btn.setFixedHeight(36)
        self.ok_btn.setDefault(True)
        self.ok_btn.clicked.connect(self._on_accept)
        buttons.addWidget(cancel)
        buttons.addWidget(self.ok_btn)

        root.addWidget(title)
        root.addSpacing(8)
        root.addWidget(intro)
        root.addSpacing(16)
        root.addWidget(self.pw_input)
        root.addSpacing(8)
        root.addWidget(self.confirm_input)
        root.addSpacing(6)
        root.addWidget(self.error_lbl)
        root.addSpacing(10)
        root.addLayout(buttons)

    @property
    def password(self) -> str:
        return self.pw_input.text()

    def _on_accept(self) -> None:
        if len(self.pw_input.text()) < MIN_EXPORT_PASSWORD:
            self.error_lbl.setText(
                f"Use at least {MIN_EXPORT_PASSWORD} characters.")
            return
        if self.pw_input.text() != self.confirm_input.text():
            self.error_lbl.setText("The passwords don't match.")
            return
        self.accept()

    def scrub(self) -> None:
        self.pw_input.clear()
        self.confirm_input.clear()


def default_export_name(now: float | None = None) -> str:
    stamp = time.strftime("%Y-%m-%d", time.localtime(now))
    return f"dotghostboard-2fa-{stamp}.json"


def export_otp_accounts(panel, controller, *, confirm=None, ask_password=None,
                        ask_path=None) -> int:
    """Run the export flow; return how many accounts were written (0 if not)."""
    from ui.vault.confirm_password import require_password

    count = len(controller.list_otp(""))
    if not count:
        QMessageBox.information(panel, "Export 2FA accounts",
                                "There are no 2FA accounts to export yet.")
        return 0
    confirm = confirm or (lambda: require_password(
        controller,
        "Exporting copies the secrets of all your 2FA accounts into a file. "
        "Enter your password to continue.",
        parent=panel))
    if not confirm():
        return 0

    if ask_password is None:
        def ask_password():
            dlg = ExportPasswordDialog(count, parent=panel)
            controller.vault_locked.connect(dlg.reject)
            try:
                return dlg.password if dlg.exec() == QDialog.DialogCode.Accepted else None
            finally:
                dlg.scrub()
                dlg.deleteLater()
    password = ask_password()
    if not password:
        return 0

    if ask_path is None:
        def ask_path():
            path, _ = QFileDialog.getSaveFileName(
                panel, "Save the encrypted 2FA export",
                os.path.join(os.path.expanduser("~"), default_export_name()),
                "Aegis vault (*.json)")
            return path
    path = ask_path()
    if not path:
        return 0
    if not path.lower().endswith(".json"):
        path += ".json"
    try:
        return controller.export_otp_accounts(path, password)
    except (OSError, OtpError, PermissionError) as exc:
        QMessageBox.warning(panel, "Export failed", f"Nothing was exported.\n\n{exc}")
        return 0
    finally:
        del password


# ── Coverage ────────────────────────────────────────────────────────────


class CoverageDialog(QDialog):
    """Sites that need 2FA, and 2FA accounts that need backup codes."""

    def __init__(self, controller, coverage, parent: QWidget | None = None):
        super().__init__(parent)
        self._controller = controller
        self.set_up_requested: str | None = None
        self.setWindowTitle("2FA coverage")
        self.setModal(True)
        self.resize(480, 520)
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(8)

        missing, no_codes = coverage.missing_2fa, coverage.missing_backup_codes
        protected = sum(1 for s in coverage.sites if s.otp)
        summary = QLabel(
            f"🛡️ <b>{protected}</b> site{'s' if protected != 1 else ''} protected by 2FA"
            f" · <b>{len(missing)}</b> without 2FA"
            f" · <b>{len(no_codes)}</b> without backup codes")
        summary.setWordWrap(True)
        root.addWidget(summary)

        self.missing_list = self._section(
            root, "Password saved, no 2FA yet",
            "Turn on two-factor sign-in on these sites, then add them here.",
            missing, "🔓")
        self.codes_list = self._section(
            root, "2FA without backup codes",
            "Save each site's backup codes in the Vault (+ Add Secret → Import "
            "2FA backup codes). They get you back in if this key is lost.",
            no_codes, "⚠")

        buttons = QHBoxLayout()
        self.hide_btn = QPushButton("Hide selected")
        self.hide_btn.setToolTip("Stop listing these sites here")
        self.hide_btn.clicked.connect(self._hide_selected)
        self.setup_btn = QPushButton("Add 2FA for selected…")
        self.setup_btn.setObjectName("VaultAddBtn")
        self.setup_btn.clicked.connect(self._set_up_selected)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        buttons.addWidget(self.hide_btn)
        buttons.addStretch()
        buttons.addWidget(self.setup_btn)
        buttons.addWidget(close)
        root.addLayout(buttons)
        for lst in (self.missing_list, self.codes_list):
            lst.itemSelectionChanged.connect(self._sync_buttons)
        self._sync_buttons()

    def _section(self, root, heading, hint, sites, icon) -> QListWidget:
        label = QLabel(f"<b>{heading}</b> ({len(sites)})")
        root.addWidget(label)
        tip = QLabel(hint)
        tip.setObjectName("OtpAccountLabel")
        tip.setWordWrap(True)
        root.addWidget(tip)
        lst = QListWidget()
        lst.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        for site in sites:
            item = QListWidgetItem(f"{icon}  {site.name}")
            item.setData(Qt.ItemDataRole.UserRole, site.key)
            lst.addItem(item)
        if not sites:
            done = QListWidgetItem("✓ Nothing here")
            done.setFlags(Qt.ItemFlag.NoItemFlags)
            lst.addItem(done)
        root.addWidget(lst, 1)
        return lst

    def _selected(self, lst=None) -> list[str]:
        lists = [lst] if lst else [self.missing_list, self.codes_list]
        return [i.data(Qt.ItemDataRole.UserRole) for x in lists
                for i in x.selectedItems() if i.data(Qt.ItemDataRole.UserRole)]

    def _sync_buttons(self) -> None:
        self.hide_btn.setEnabled(bool(self._selected()))
        self.setup_btn.setEnabled(len(self.missing_list.selectedItems()) == 1)

    def _hide_selected(self) -> None:
        keys = self._selected()
        if not keys:
            return
        self._controller.hide_from_coverage(keys)
        for lst in (self.missing_list, self.codes_list):
            for item in list(lst.selectedItems()):
                lst.takeItem(lst.row(item))

    def _set_up_selected(self) -> None:
        items = self.missing_list.selectedItems()
        if len(items) == 1:
            self.set_up_requested = items[0].text().split("  ", 1)[-1]
            self.accept()
