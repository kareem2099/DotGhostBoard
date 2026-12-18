"""
core/services/security_service.py
─────────────────────────────────
Session security orchestrator, auto-lock manager, and encryption coordinator.
"""

from __future__ import annotations

import sqlite3
import time
from typing import Optional
from core import crypto, storage
from core.crypto import secure_zero
from core.security import credential_transaction
from core.security.profile_access import guarded, profile_access
from core.security.vault import VaultService
from core.security.passwords import validate_new_password


class SecurityService:
    """
    Coordinates session lock state, master password lifecycle, Eclipse item
    encryption,
    and ties into VaultService with domain-separated keys and envelope
    encryption.
    """

    def __init__(
        self,
        crypto_mod=None,
        storage_mod=None,
        vault_service: Optional[VaultService] = None,
    ):
        self._crypto = crypto_mod or crypto
        self._storage = storage_mod or storage
        credential_transaction.recover(
            vault_service._repo._db_path if vault_service else None)
        self._vault = vault_service or VaultService()
        self._capture_inbox = None

        self._active_key: Optional[bytearray] = None
        self._is_locked: bool = True
        self._last_activity: float = time.time()

    # ── Master Password Lifecycle ───────────────────────────────────────────

    def has_master_password(self) -> bool:
        """Check if master password has been configured."""
        return self._crypto.has_master_password()

    def setup_master_password(self, password: str) -> None:
        """Configure master password and unlock session immediately."""
        with profile_access(exclusive=True):
            if self.has_master_password():
                raise RuntimeError("Master password already exists.")
            validate_new_password(password)
            self._crypto.save_master_password(password)
            if not self.unlock(password):
                raise RuntimeError(
                    "Failed to unlock session after password setup."
                )

    def verify_master_password(self, password: str) -> bool:
        """Check if password matches stored master password."""
        return self._crypto.verify_password(password)

    def change_master_password(
        self, old_password: str, new_password: str
    ) -> tuple[bool, str]:
        try:
            with profile_access(exclusive=True, wait=False):
                return self._rotate(old_password, new_password)
        except BlockingIOError:
            return False, "Capture is busy. Retry after it finishes."
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            if credential_transaction.journal().exists():
                self.lock()
            return False, f"Password change could not finish. {exc}"

    def _rotate(self, old_password, new_password):
        if not self.verify_master_password(old_password):
            return False, "Current master password is incorrect."
        validate_new_password(new_password)
        self._vault.recovery.before_change("password")
        old = self._crypto.derive_key(old_password)
        new = self._crypto.derive_key(new_password)
        old_kek = self._crypto.derive_vault_key_from_session_key(old)
        new_kek = self._crypto.derive_vault_key_from_session_key(new)
        if self._vault.independent_password:
            credentials = self._vault._credentials
            try:
                credentials.unwrap(credentials.key_for_password(new_password))
            except ValueError:
                pass
            else:
                return False, "Choose a different Dashboard password."
        config = self.capture_inbox.rewrapped_config(old, new)
        with credential_transaction.change(self._vault._repo._db_path) as db:
            self._storage.rewrite_secret_items(db, old, new)
            if not self._vault.rewrap_dek(old_kek, new_kek):
                raise ValueError("Could not re-wrap the Vault key.")
            if config is not None:
                self.capture_inbox.write_config(config)
            self._crypto.save_master_password(new_password)
        if not self._is_locked:
            secure_zero(self._active_key)
            self._active_key = bytearray(new)
        self.touch()
        return True, "Master password changed successfully."

    def remove_master_password(self, password: str) -> tuple[bool, int, str]:
        try:
            with profile_access(exclusive=True, wait=False):
                return self._remove_password(password)
        except BlockingIOError:
            return False, 0, "Capture is busy. Retry after it finishes."
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            if credential_transaction.journal().exists():
                self.lock()
            self._vault.reload_recovery_settings()
            return False, 0, f"Password removal could not finish. {exc}"

    def _remove_password(self, password):
        if not self.verify_master_password(password):
            return False, 0, "Master password is incorrect."
        if self.capture_inbox.count() or self._vault.media.has_pending():
            return False, 0, "Review pending captures and media imports first."
        if self._vault.count() or self._vault.media.count():
            return False, 0, "Vault contains items. Empty the Vault first."

        root = self._crypto.derive_key(password)
        with credential_transaction.change(self._vault._repo._db_path) as db:
            self.capture_inbox.reset_empty()
            self._vault.reset_empty_envelope(lock=False)
            self._vault.recovery.disable()
            self._crypto.remove_master_password()
            count = self._storage.rewrite_secret_items(db, root, None)
        self.lock()
        message = f"Master password removed. {count} items decrypted."
        return True, count, message

    # ── Session Lifecycle ───────────────────────────────────────────────────

    @property
    def is_locked(self) -> bool:
        """Return True if session is locked or if master password is set and
        unauthenticated."""
        if not self.has_master_password():
            return False
        return self._is_locked or self._active_key is None

    @property
    def active_key(self) -> Optional[bytes]:
        """Return current in-memory Eclipse key or None if locked."""
        if self._active_key is None or self._is_locked:
            return None
        return bytes(self._active_key)

    @property
    def vault(self) -> VaultService:
        """Access the attached VaultService."""
        return self._vault

    @property
    def capture_inbox(self):
        if self._capture_inbox is None:
            from core.security.capture_inbox import CaptureInbox

            self._capture_inbox = CaptureInbox()
        return self._capture_inbox

    @guarded
    def unlock(self, password: str) -> bool:
        """
        Authenticate against master password.
        Derives Eclipse key and Vault key with independent domain separation.
        """
        if not self._crypto.verify_password(password):
            return False

        self.set_session_key(self._crypto.derive_key(password))
        return True

    @guarded
    def set_session_key(self, key: bytes) -> None:
        """
        Restore an authenticated session and unlock both Dashboard and Vault.
        Used by SecurityController when a key is obtained outside the normal
        password-unlock flow (e.g., restored from LockScreen dialog).

        Caller is responsible for ensuring `key` is a valid AES-256 key (32
        bytes).

        The existing Vault KEK is an HKDF of this same Eclipse key. Initialize
        Vault recognition before publishing the unlocked session, so capture
        can
        immediately exclude stored secrets. If unwrapping fails, keep both
        locked.
        """
        try:
            if len(key) != 32:
                raise ValueError(
                    "An Eclipse session key must contain exactly 32 bytes."
                )
            if (
                self.has_master_password()
                and not self._vault.independent_password
            ):
                vault_kek = self._crypto.derive_vault_key_from_session_key(key)
                self._vault.unlock_with_key(vault_kek)
        except Exception:
            self.lock()
            raise
        if self._active_key is not None:
            secure_zero(self._active_key)
        self._active_key = bytearray(key)
        self._is_locked = False
        if self.has_master_password():
            from core.security.capture_inbox import CaptureInboxError

            try:
                self.capture_inbox.prepare(key)
            except CaptureInboxError:
                # Preserve damaged queues while allowing access to other
                # stores.
                pass
        self.touch()

    def lock(self) -> None:
        """Lock session, scrub keys in-memory, and lock Vault."""
        if self._active_key is not None:
            secure_zero(self._active_key)
            self._active_key = None
        self._is_locked = True
        self._vault.lock()

    def touch(self) -> None:
        """Record user activity to reset auto-lock countdown."""
        self._last_activity = time.time()

    def is_auto_lock_expired(self, timeout_seconds: int) -> bool:
        """
        Check if inactivity exceeds timeout_seconds.
        timeout_seconds <= 0 disables auto-lock.
        """
        if timeout_seconds <= 0 or self.is_locked:
            return False
        return (time.time() - self._last_activity) >= timeout_seconds

    # ── Clip Encryption Operations (Eclipse in ghost.db) ─────────────────────

    @guarded
    def encrypt_clip(self, item_id: int) -> bool:
        """Encrypt a clip in ghost.db using active key."""
        key = self.active_key
        if key is None:
            return False
        return self._storage.encrypt_item(item_id, key)

    def decrypt_clip_for_view(self, item_id: int) -> Optional[str]:
        """Decrypt a clip in-memory for preview/copying. Does not alter DB."""
        key = self.active_key
        if key is None:
            return None
        return self._storage.decrypt_item(item_id, key)

    def decrypt_clip_permanent(self, item_id: int) -> bool:
        """Permanently remove encryption from a clip in ghost.db."""
        key = self.active_key
        if key is None:
            return False
        return self._storage.decrypt_item_permanent(item_id, key)
