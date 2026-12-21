"""
ui/vault/vault_controller.py
────────────────────────────
Behavioral controller managing The Vault cryptographic operations,
in-memory reveals, clipboard copying, self-paste suppression, and auto-scrub.

v2.0.0 Cerberus — Phase 7 Vault UI Subsystem.
"""

from __future__ import annotations

import hashlib
import logging
import math
import time
from typing import Optional

from PyQt6.QtCore import QMimeData, QObject, QTimer, pyqtSignal
from PyQt6.QtWidgets import QApplication

from core.constants import VAULT_IDLE_TIMEOUT_SECONDS
from core.security.totp import VAULT_CATEGORY, code_for, seconds_left, to_otpauth
from core.security.vault import (
    VaultLockedError,
    VaultService,
    VaultSummary,
)

logger = logging.getLogger(__name__)


class VaultController(QObject):
    """
    Controller coordinating between the VaultService backend and the
    VaultPanel UI.
    Dispatches Qt signals for state changes and enforces secure in-memory
    handling.
    """

    vault_unlocked = pyqtSignal()
    vault_locked = pyqtSignal()
    secrets_changed = pyqtSignal()
    # item_id (never emit plaintext over signal bus)
    secret_revealed = pyqtSignal(int)
    # emitted immediately before clipboard.setText()
    secret_copy_starting = pyqtSignal()
    secret_copied = pyqtSignal(int)  # item_id
    # item_id removed from clipboard history by vault sweep
    history_item_removed = pyqtSignal(int)
    status_message = pyqtSignal(str)
    recovery_backup_failed = pyqtSignal()
    panel_visibility_changed = pyqtSignal(bool)

    def __init__(
        self,
        vault_service: Optional[VaultService] = None,
        parent: Optional[QObject] = None,
    ):
        super().__init__(parent)
        self._service = (
            vault_service if vault_service is not None else VaultService()
        )
        self._pending_clipboard_hash: Optional[str] = None

        self._clipboard_scrub_timer = QTimer(self)
        self._clipboard_scrub_timer.setSingleShot(True)
        self._clipboard_scrub_timer.timeout.connect(
            self._on_clipboard_scrub_timeout
        )

        self._confirmed_until = 0.0
        self._confirm_failures = 0
        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.timeout.connect(self.lock)
        self._recovery_timer = QTimer(self)
        self._recovery_timer.setInterval(60_000)
        self._recovery_timer.timeout.connect(self._check_recovery)
        self._recovery_timer.start()
        self._last_recovery_error = ""

    def _check_recovery(self):
        self._service.recovery.tick()
        self._report_recovery_error()

    def _report_recovery_error(self):
        error = self._service.recovery.error
        if error and error != self._last_recovery_error:
            self.status_message.emit("⚠ " + error)
            self.recovery_backup_failed.emit()
        self._last_recovery_error = error

    @property
    def service(self) -> VaultService:
        return self._service

    @property
    def is_unlocked(self) -> bool:
        return self._service.is_unlocked

    def touch(self, idle_seconds: int = VAULT_IDLE_TIMEOUT_SECONDS) -> None:
        """Reset the vault idle auto-lock countdown timer if unlocked."""
        if self.is_unlocked:
            self._idle_timer.start(idle_seconds * 1000)

    def unlock(self, password: str) -> bool:
        """
        Authenticate against master password and unwrap the Vault DEK.
        Emits vault_unlocked on success and resets idle timer.
        """
        success = self._service.unlock(password)
        if success:
            self.on_session_unlocked()
            self.status_message.emit("🔓 The Vault unlocked ✓")
        else:
            self.status_message.emit(
                "⚠ Failed to unlock The Vault: Incorrect password."
            )
        return success

    def on_session_unlocked(self) -> None:
        """Adopt a Vault opened by session authentication, including its
        timer/UI."""
        if self.is_unlocked:
            self.touch()
            self.vault_unlocked.emit()

    def lock(self, *, wipe_clipboard: bool = True) -> None:
        """
        Lock the Vault, scrub DEK from memory, purge pending clipboard secret
        (if wipe_clipboard=True), and notify UI.
        """
        self._idle_timer.stop()
        self._confirmed_until = 0.0
        self._confirm_failures = 0
        if wipe_clipboard:
            self._clipboard_scrub_timer.stop()
            self._on_clipboard_scrub_timeout()
        self._service.lock()
        self.vault_locked.emit()
        self.status_message.emit("🔒 The Vault locked")

    # ── Password check before revealing 2FA secrets ──

    CONFIRM_GRACE_SECONDS = 120
    CONFIRM_MAX_FAILURES = 3

    def recently_confirmed(self) -> bool:
        return self.is_unlocked and time.monotonic() < self._confirmed_until

    def confirm_password(self, password: str) -> bool:
        """Check the Vault password again. Three wrong tries lock the Vault."""
        if not self.is_unlocked:
            return False
        if self._service.confirm_password(password):
            self._confirm_failures = 0
            self._confirmed_until = time.monotonic() + self.CONFIRM_GRACE_SECONDS
            self.touch()
            return True
        self._confirm_failures += 1
        if self._confirm_failures >= self.CONFIRM_MAX_FAILURES:
            logger.warning("Vault locked after %s wrong password checks",
                           self._confirm_failures)
            self.lock()
        return False

    @property
    def confirm_tries_left(self) -> int:
        return max(0, self.CONFIRM_MAX_FAILURES - self._confirm_failures)

    def add_secret(
        self,
        title: str,
        secret_text: str,
        category: str = "generic",
        expires_at: Optional[str] = None,
    ) -> int:
        """
        Encrypt and persist a new secret to vault.db.
        """
        if not self.is_unlocked:
            self.status_message.emit("⚠ Cannot add secret: Vault is locked.")
            raise VaultLockedError("Vault is locked.")

        clean_title = title.strip()
        if not clean_title:
            raise ValueError("Secret title cannot be empty.")
        if not secret_text:
            raise ValueError("Secret content cannot be empty.")

        item_id = self._service.add_secret(
            clean_title,
            secret_text,
            category=category,
            expires_at=expires_at,
        )
        self.secrets_changed.emit()
        self.status_message.emit(f"Secret '{clean_title}' encrypted & saved ✓")
        self._report_recovery_error()
        return item_id

    def update_secret(
        self,
        item_id: int,
        title: Optional[str] = None,
        secret_text: Optional[str] = None,
        category: Optional[str] = None,
        expires_at: Optional[str] = None,
    ) -> bool:
        """
        Update an existing secret's metadata or payload.
        """
        if not self.is_unlocked:
            self.status_message.emit(
                "⚠ Cannot update secret: Vault is locked."
            )
            raise VaultLockedError("Vault is locked.")

        clean_title = title.strip() if title is not None else None
        if clean_title == "":
            raise ValueError("Secret title cannot be empty.")

        success = self._service.update_secret(
            item_id=item_id,
            title=clean_title,
            secret_text=secret_text,
            category=category,
            expires_at=expires_at,
        )
        if success:
            self.secrets_changed.emit()
            self.status_message.emit("Secret updated ✓")
        self._report_recovery_error()
        return success

    def delete_secret(self, item_id: int) -> bool:
        """
        Permanently delete a secret from vault.db.
        Also removes any matching plain-text copy from the clipboard history
        so the secret is not left orphaned in the public dashboard.
        """
        if not self.is_unlocked:
            self.status_message.emit(
                "⚠ Cannot delete secret: Vault is locked."
            )
            raise VaultLockedError("Vault is locked.")

        # Decrypt the secret in-memory before deleting so we can match against
        # history
        plaintext: str | None = None
        try:
            plaintext = self._service.get_secret(item_id)
        except Exception:
            pass

        success = self._service.delete_secret(item_id)
        if success:
            # Sweep clipboard history for any matching plain-text copy and
            # remove it
            if plaintext:
                try:
                    from core import storage

                    history_item = storage.get_item_by_content(plaintext)
                    if history_item:
                        storage.delete_item(
                            history_item["id"],
                            secure=True,
                            force=True,  # remove even if pinned
                        )
                        self.history_item_removed.emit(history_item["id"])
                        logger.debug(
                            "Removed matching history item id=%s after "
                            "Vault deletion",
                            history_item["id"],
                        )
                except Exception as exc:
                    logger.warning(
                        "Could not sweep history after Vault deletion: %s", exc
                    )

            self.secrets_changed.emit()
            self.status_message.emit("Secret deleted from Vault")
        return success

    def reveal_secret(self, item_id: int) -> Optional[str]:
        """
        Decrypt and return a secret payload in-memory for ephemeral card
        display.
        Catches decryption errors gracefully.
        """
        if not self.is_unlocked:
            self.status_message.emit(
                "⚠ Vault is locked — unlock first to reveal."
            )
            return None

        try:
            plaintext = self._service.get_secret(item_id)
        except Exception as exc:
            logger.error("Failed to decrypt secret id=%s: %s", item_id, exc)
            self.status_message.emit(
                "⚠ Decryption error: Failed to retrieve secret."
            )
            return None

        if plaintext is not None:
            self.secret_revealed.emit(item_id)
            self.status_message.emit(
                "Secret revealed in-memory (hidden on lock)"
            )
        else:
            self.status_message.emit(
                "⚠ Secret not found or failed to decrypt."
            )
        return plaintext

    def copy_secret(self, item_id: int, auto_clear_seconds: int = 30) -> bool:
        """
        Decrypt secret in-memory, notify watcher to prevent capture into
        clips history,
        and schedule auto-scrub of system clipboard.
        """
        if not self.is_unlocked:
            self.status_message.emit(
                "⚠ Vault is locked — unlock first to copy."
            )
            return False

        try:
            plaintext = self._service.get_secret(item_id)
        except Exception as exc:
            logger.error(
                "Failed to decrypt secret id=%s for copy: %s", item_id, exc
            )
            self.status_message.emit(
                "⚠ Decryption error: Failed to copy secret."
            )
            return False

        if plaintext is None:
            self.status_message.emit("⚠ Failed to decrypt secret for copy.")
            return False

        # 1. Announce intent to copy secret so ClipboardWatcher marks
        # self-paste
        self.secret_copy_starting.emit()

        # 2. Put plaintext into clipboard with password manager hint
        clipboard = QApplication.clipboard()
        if clipboard:
            md = QMimeData()
            md.setText(plaintext)
            md.setData("x-kde-passwordManagerHint", b"secret")
            clipboard.setMimeData(md)
            self._schedule_clipboard_auto_clear(
                plaintext, timeout_ms=auto_clear_seconds * 1000
            )
            self.secret_copied.emit(item_id)
            self.status_message.emit(
                "Secret copied to clipboard (auto-clears in "
                f"{auto_clear_seconds}"
                "s) ✓"
            )
            return True
        return False

    def _schedule_clipboard_auto_clear(
        self, plaintext: str, timeout_ms: int = 30_000
    ) -> None:
        """Store only SHA-256 digest of copied secret and start auto-clear
        countdown."""
        expected_hash = hashlib.sha256(plaintext.encode("utf-8")).hexdigest()
        self._pending_clipboard_hash = expected_hash
        self._clipboard_scrub_timer.start(timeout_ms)

    def _on_clipboard_scrub_timeout(self) -> None:
        """Scrub clipboard only if it still contains the secret (matched via
        digest)."""
        if not self._pending_clipboard_hash:
            return
        clipboard = QApplication.clipboard()
        if clipboard:
            current_text = clipboard.text()
            cur_hash = hashlib.sha256(current_text.encode("utf-8")).hexdigest()
            if cur_hash == self._pending_clipboard_hash:
                # clear() alone is sufficient; setText("") would create a new
                # MimeData
                clipboard.clear()
                self.status_message.emit("Clipboard cleared")
        self._pending_clipboard_hash = None

    def list_secrets(
        self,
        category: Optional[str] = None,
        search_query: str = "",
    ) -> list[VaultSummary]:
        """
        Retrieve secret metadata summaries with optional category and search
        filter.
        Locked listings expose placeholders; private metadata requires the
        Vault key.
        """
        cat = (
            category.strip().lower()
            if category and category != "all"
            else None
        )
        summaries = self._service.list_secrets(category=cat)
        if search_query:
            q = search_query.strip().lower()
            summaries = [s for s in summaries if q in s.title.lower()]
        return summaries

    def count(self, category: Optional[str] = None) -> int:
        """Return total secret count for category."""
        cat = (
            category.strip().lower()
            if category and category != "all"
            else None
        )
        return self._service.count(category=cat)

    def find_duplicate(self, plaintext: str) -> Optional[VaultSummary]:
        """
        Search in-memory for an existing secret matching plaintext using
        constant-time comparison.
        Returns VaultSummary if found, None if not found or if Vault is locked.
        Safe against offline brute-force attacks by keeping search in-memory
        only.
        """
        return self._service.find_duplicate(plaintext)

    def copy_text(self, text: str, auto_clear_seconds: int = 30) -> bool:
        """
        Copy arbitrary sensitive plaintext (e.g. historical secret) with
        self-paste
        suppression, password-manager hint, and auto-scrub.
        """
        if not self.is_unlocked:
            self.status_message.emit(
                "⚠ Vault is locked — unlock first to copy."
            )
            return False

        self.secret_copy_starting.emit()
        clipboard = QApplication.clipboard()
        if clipboard:
            md = QMimeData()
            md.setText(text)
            md.setData("x-kde-passwordManagerHint", b"secret")
            clipboard.setMimeData(md)
            self._schedule_clipboard_auto_clear(
                text, timeout_ms=auto_clear_seconds * 1000
            )
            self.status_message.emit(
                "Secret copied to clipboard (auto-clears in "
                f"{auto_clear_seconds}"
                "s) ✓"
            )
            return True
        return False

    # ── 2FA accounts ──

    def list_otp(self, search_query: str = "") -> list:
        """2FA accounts (empty while locked)."""
        if not self.is_unlocked:
            return []
        try:
            return self._service.authenticator.search(search_query)
        except Exception as exc:
            logger.error("Failed to load 2FA accounts: %s", exc)
            self.status_message.emit("⚠ Couldn't read your 2FA accounts.")
            return []

    def get_otp(self, item_id: int):
        if not self.is_unlocked:
            return None
        return self._service.authenticator.get(item_id)

    def copy_code_text(self, code: str, label: str, clear_after: int) -> bool:
        """Copy a one-time code without history capture; clear it later."""
        if not self.copy_text(code, auto_clear_seconds=max(5, clear_after)):
            return False
        self.status_message.emit(
            f"{label} code copied (clears in {max(5, clear_after)} s) ✓"
        )
        return True

    def copy_otp_code(self, item_id: int) -> bool:
        """Copy the current TOTP code.

        The clipboard is cleared once the code stops being accepted: the rest
        of this period plus one more, the usual server allowance for drift.
        """
        account = self.get_otp(item_id)
        if account is None:
            self.status_message.emit("⚠ Vault is locked — unlock first to copy.")
            return False
        if account.kind != "totp":
            code = self.next_hotp_code(item_id)
            return bool(code) and self.copy_code_text(code, account.title, 30)
        clear_after = math.ceil(seconds_left(account)) + account.period
        return self.copy_code_text(code_for(account), account.title, clear_after)

    def next_hotp_code(self, item_id: int) -> Optional[str]:
        try:
            code = self._service.authenticator.next_hotp(item_id)
        except Exception as exc:
            logger.error("Failed to advance HOTP counter id=%s: %s", item_id, exc)
            code = None
        if code is None:
            self.status_message.emit("⚠ Couldn't make the next code.")
        return code

    def add_otp_accounts(self, accounts):
        """Save new 2FA accounts, skipping ones already in the Vault."""
        result = self._service.authenticator.add_many(accounts)
        if result.added:
            self.secrets_changed.emit()
        return result

    def rename_otp(self, item_id: int, issuer: str, account: str) -> bool:
        ok = self._service.authenticator.rename(item_id, issuer, account)
        if ok:
            self.secrets_changed.emit()
        return ok

    def set_otp_favorite(self, item_id: int, favorite: bool) -> bool:
        """Pin a 2FA account to the top (or unpin it)."""
        if not self.is_unlocked:
            return False
        ok = self._service.authenticator.set_favorite(item_id, favorite)
        if ok:
            self.secrets_changed.emit()
            self.status_message.emit("⭐ Pinned to the top" if favorite else "Unpinned")
        return ok

    def otp_candidates(self) -> list:
        """Saved secrets that look like 2FA keys (empty while locked)."""
        if not self.is_unlocked:
            return []
        try:
            return self._service.authenticator.candidates()
        except Exception as exc:
            logger.error("Failed to scan for 2FA keys: %s", exc)
            return []

    def convert_otp_candidates(self, pairs) -> int:
        """Convert (item_id, OtpAccount) pairs in place; return how many."""
        auth = self._service.authenticator
        done = sum(1 for item_id, account in pairs if auth.convert(item_id, account))
        if done:
            self.secrets_changed.emit()
        return done

    def dismiss_otp_candidates(self, item_ids) -> None:
        self._service.authenticator.dismiss(item_ids)
        self.secrets_changed.emit()

    def otp_favorites(self) -> set[int]:
        if not self.is_unlocked:
            return set()
        try:
            return self._service.authenticator.favorites()
        except Exception as exc:
            logger.error("Failed to read 2FA favorites: %s", exc)
            return set()

    def otp_coverage(self):
        """Sites with a password but no 2FA, and 2FA without backup codes."""
        from core.security.vault.otp_coverage import Coverage

        if not self.is_unlocked:
            return Coverage()
        try:
            return self._service.authenticator.coverage()
        except Exception as exc:
            logger.error("Failed to check 2FA coverage: %s", exc)
            return Coverage()

    def hide_from_coverage(self, keys) -> None:
        self._service.authenticator.hide_from_coverage(keys)
        self.secrets_changed.emit()

    def export_otp_accounts(self, file_path: str, password: str) -> int:
        """Write every 2FA account to an encrypted Aegis file; return the count.

        Callers must have confirmed the Vault password first.
        """
        from core.security.otp_export import build_aegis_export, write_private_file

        if not self.is_unlocked:
            raise PermissionError("The Vault is locked.")
        accounts = self._service.authenticator.accounts()
        write_private_file(file_path, build_aegis_export(accounts, password))
        for stored in accounts:
            self.secret_revealed.emit(stored.item_id)
        self.status_message.emit(
            f"📤 Exported {len(accounts)} 2FA account"
            f"{'s' if len(accounts) != 1 else ''} (encrypted) ✓")
        return len(accounts)

    def bridge_transfer(self):
        """Seal every 2FA account for the QR bridge to the phone.

        Callers must have confirmed the Vault password first. Returns an
        ``Outgoing`` with the transfer code and the QR texts.
        """
        from core.security.qr_bridge import BridgeItem, build_transfer

        if not self.is_unlocked:
            raise PermissionError("The Vault is locked.")
        accounts = self._service.authenticator.accounts()
        items = [BridgeItem(title=stored.title, category=VAULT_CATEGORY,
                            secret=to_otpauth(stored.account))
                 for stored in accounts]
        outgoing = build_transfer(items, sender="linux")
        for stored in accounts:
            self.secret_revealed.emit(stored.item_id)
        return outgoing

    def import_bridge_items(self, items) -> dict[str, int]:
        """Add items received over the QR bridge, skipping duplicates."""
        from core.security.vault.backup import merge_items

        if not self.is_unlocked:
            raise VaultLockedError("Vault is locked.")
        result = merge_items(self._service, [item.to_json() for item in items],
                             reason="bridge")
        if result["imported_count"] > 0:
            self.secrets_changed.emit()
        self.status_message.emit(
            f"📲 Received {result['imported_count']} item"
            f"{'s' if result['imported_count'] != 1 else ''} from your phone"
            f" ({result['skipped_count']} already here) ✓")
        return result

    def otp_link(self, item_id: int) -> Optional[str]:
        """The account's otpauth:// link, for moving it to another app."""
        account = self.get_otp(item_id)
        if account is None:
            return None
        self.secret_revealed.emit(item_id)
        return to_otpauth(account)

    def get_secret_history(self, item_id: int) -> list[dict]:
        """
        Fetch historical plaintext versions for a secret (in-memory only).
        """
        if not self.is_unlocked:
            self.status_message.emit(
                "⚠ Vault is locked — unlock first to view history."
            )
            return []
        try:
            return self._service.get_secret_history(item_id)
        except Exception as exc:
            logger.error(
                "Failed to fetch history for secret id=%s: %s", item_id, exc
            )
            return []

    def restore_secret_history(self, item_id: int, history_id: int) -> bool:
        """Restore an older password version from history."""
        if not self.is_unlocked:
            self.status_message.emit("⚠ Vault is locked.")
            raise VaultLockedError("Vault is locked.")
        success = self._service.restore_secret_history(item_id, history_id)
        if success:
            self.secrets_changed.emit()
            self.status_message.emit("Secret restored from history ✓")
        return success

    def count_secret_history(self, item_id: int) -> int:
        return self._service.count_secret_history(item_id)

    def export_vault(self, passphrase: str, file_path: str) -> int:
        """
        Export unlocked vault into an encrypted .vault backup file.
        Returns the number of exported items.
        """
        if not self.is_unlocked:
            self.status_message.emit("⚠ Cannot export: Vault is locked.")
            raise VaultLockedError("Vault is locked.")

        from core.security.vault.backup import export_vault_package
        from core.security.vault.recovery_archive import atomic_write

        data = export_vault_package(self._service, passphrase)
        atomic_write(file_path, data)
        count = self._service.count()
        self.status_message.emit(
            f"Vault exported successfully ({count} items) ✓"
        )
        return count

    def import_vault(self, passphrase: str, file_path: str) -> dict[str, int]:
        """
        Import entries from an encrypted .vault file into the unlocked Vault.
        Returns a dict with import metrics.
        """
        if not self.is_unlocked:
            self.status_message.emit("⚠ Cannot import: Vault is locked.")
            raise VaultLockedError("Vault is locked.")

        from core.security.vault.backup import (
            MAX_PACKAGE_BYTES,
            import_vault_package,
        )

        with open(file_path, "rb") as f:
            data = f.read(MAX_PACKAGE_BYTES + 1)
        result = import_vault_package(self._service, data, passphrase)
        if result["imported_count"] > 0:
            self.secrets_changed.emit()
        self.status_message.emit(
            "Imported "
            f"{result['imported_count']}"
            " secrets ("
            f"{result['skipped_count']}"
            " skipped) ✓"
        )
        return result
