"""
ui/vault/vault_panel.py
───────────────────────
The Vault drawer / slide-in panel widget for DotGhostBoard.
Features debounced filtering, category pills, locked/unlocked state
transitions,
ephemeral secret reveal scrubbing, and guarded mutation slots.

v2.0.0 Cerberus — Phase 7 Vault UI Subsystem.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from typing import Callable, Optional

from PyQt6.QtCore import QEvent, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.constants import (
    SEARCH_DEBOUNCE_MS,
    VAULT_CATEGORIES,
    VAULT_DRAWER_WIDTH,
)
from core.security.vault import VaultLockedError
from core.security.vault.authenticator import StoredOtp
from ui.vault.otp_card import OtpCard
from ui.vault.secret_card import SecretCard
from ui.vault.secret_dialog import SecretDialog
from ui.vault.unlock_dialog import VaultUnlockDialog
from ui.vault.backup_dialog import VaultBackupDialog
from ui.vault.guide_dialog import VaultGuideDialog
from ui.vault.csv_import_dialog import CsvImportDialog
from ui.vault.vault_controller import VaultController
from ui.window_utils import prepare_dialog_for_current_workspace

logger = logging.getLogger(__name__)


class VaultPanel(QFrame):
    """
    Drawer panel providing full UI interaction with The Vault subsystem.
    Can be shown/hidden via sidebar action or Ctrl+Shift+V shortcut.
    """

    close_requested = pyqtSignal()

    def __init__(
        self,
        controller: VaultController,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._controller = controller
        self._active_category = "all"
        self._search_query = ""

        self.setObjectName("VaultPanel")
        self.setFixedWidth(VAULT_DRAWER_WIDTH)
        self.setFrameShape(QFrame.Shape.NoFrame)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(SEARCH_DEBOUNCE_MS)
        self._search_timer.timeout.connect(self._apply_debounced_search)

        # Redraws 2FA codes and countdown rings while any are on screen.
        self._otp_timer = QTimer(self)
        self._otp_timer.setInterval(250)
        self._otp_timer.timeout.connect(self._tick_otp_cards)

        self._build_ui()
        self._sync_lock_ui()
        self._wire_signals()
        self.refresh_list()

    @property
    def controller(self) -> VaultController:
        return self._controller

    def _belongs_to_panel(self, obj) -> bool:
        if not isinstance(obj, QWidget):
            return False
        if obj is self or self.isAncestorOf(obj):
            return True
        owner = obj.window().parentWidget()
        return owner is not None and (
            owner is self or self.isAncestorOf(owner)
        )

    def eventFilter(self, obj, ev):
        if ev.type() in (
            QEvent.Type.MouseButtonPress,
            QEvent.Type.KeyPress,
        ) and self._belongs_to_panel(obj):
            self._controller.touch()
            main_win = self.window()
            if hasattr(main_win, "_reset_auto_lock"):
                main_win._reset_auto_lock()
        return False

    def _build_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(10, 10, 10, 10)
        root_layout.setSpacing(10)

        # ── Header Row 1: Title + Badge + Close ──
        header = QHBoxLayout()
        header.setSpacing(8)

        self.title_lbl = QLabel("🛡️ The Vault")
        self.title_lbl.setObjectName("VaultTitle")

        self.badge_lbl = QLabel("🔒 Locked")
        self.badge_lbl.setObjectName("VaultBadge")
        self.badge_lbl.setProperty("unlocked", "false")

        self.close_btn = QPushButton("✕")
        self.close_btn.setObjectName("VaultToolBtn")
        self.close_btn.setFixedSize(28, 28)
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.setToolTip("Close Vault Panel")
        self.close_btn.clicked.connect(self.hide_panel)

        header.addWidget(self.title_lbl)
        header.addWidget(self.badge_lbl)
        header.addStretch()
        header.addWidget(self.close_btn)
        root_layout.addLayout(header)

        self.media_btn = QPushButton("🖼️  Media Vault  ·  Photos && videos")
        self.media_btn.setObjectName("VaultMediaBtn")
        self.media_btn.setFixedHeight(30)
        self.media_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.media_btn.setToolTip(
            "Open encrypted photos and videos (Ctrl+Shift+M)"
        )
        root_layout.addWidget(self.media_btn)

        # ── Toolbar Row 2: Add Secret + Utility Tools ──
        toolbar = QHBoxLayout()
        toolbar.setSpacing(6)

        self.add_btn = QPushButton("+ Add Secret")
        self.add_btn.setObjectName("VaultAddBtn")
        self.add_btn.setFixedHeight(28)
        self.add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_btn.setToolTip("Add new encrypted secret")
        self.add_btn.clicked.connect(self._on_add_clicked)

        self.otp_tools_btn = QPushButton("⋯")
        self.otp_tools_btn.setObjectName("VaultToolBtn")
        self.otp_tools_btn.setFixedSize(30, 28)
        self.otp_tools_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.otp_tools_btn.setToolTip("2FA tools: export, coverage check, phone transfer")
        self.otp_tools_btn.clicked.connect(self._show_otp_tools)
        self.otp_tools_btn.setVisible(False)

        self.lock_toggle_btn = QPushButton("🔓")
        self.lock_toggle_btn.setObjectName("VaultToolBtn")
        self.lock_toggle_btn.setFixedSize(30, 28)
        self.lock_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lock_toggle_btn.setToolTip("Lock / Unlock Vault")
        self.lock_toggle_btn.clicked.connect(self._toggle_lock)

        self.export_btn = QPushButton("📤")
        self.export_btn.setObjectName("VaultToolBtn")
        self.export_btn.setFixedSize(30, 28)
        self.export_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.export_btn.setToolTip("Export Encrypted Vault Backup (.vault)")
        self.export_btn.clicked.connect(self._on_export_vault)

        self.import_btn = QPushButton("📥")
        self.import_btn.setObjectName("VaultToolBtn")
        self.import_btn.setFixedSize(30, 28)
        self.import_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.import_btn.setToolTip("Import Encrypted Vault Backup (.vault)")
        self.import_btn.clicked.connect(self._on_import_vault)

        self.csv_import_btn = QPushButton("📋")
        self.csv_import_btn.setObjectName("VaultToolBtn")
        self.csv_import_btn.setFixedSize(30, 28)
        self.csv_import_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.csv_import_btn.setToolTip(
            "Import from CSV (Google, Edge, Firefox, Bitwarden…)"
        )
        self.csv_import_btn.clicked.connect(self._on_import_csv)

        self.help_btn = QPushButton("❓")
        self.help_btn.setObjectName("VaultToolBtn")
        self.help_btn.setFixedSize(30, 28)
        self.help_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.help_btn.setToolTip("The Vault Security & Shortcuts Guide")
        self.help_btn.clicked.connect(self._show_guide)

        toolbar.addWidget(self.add_btn)
        toolbar.addWidget(self.otp_tools_btn)
        toolbar.addStretch()
        toolbar.addWidget(self.lock_toggle_btn)
        toolbar.addWidget(self.export_btn)
        toolbar.addWidget(self.import_btn)
        toolbar.addWidget(self.csv_import_btn)
        toolbar.addWidget(self.help_btn)
        root_layout.addLayout(toolbar)

        # ── Search Box ──
        self.search_box = QLineEdit()
        self.search_box.setObjectName("SearchBox")
        self.search_box.setFixedHeight(34)
        self.search_box.setPlaceholderText("Search secrets…")
        self.search_box.textChanged.connect(self._on_search_changed)
        root_layout.addWidget(self.search_box)

        # ── Category Pills Bar ──
        self.cat_btn_group = QButtonGroup(self)
        self.cat_btn_group.setExclusive(True)
        self._cat_buttons: dict[str, QPushButton] = {}
        cats_layout = QHBoxLayout()
        cats_layout.setSpacing(4)

        CAT_LABELS = {
            "all": "All",
            "password": "Pass",
            "token": "Token",
            "key": "Key",
            "2fa": "2FA",
            "note": "Note",
            "generic": "Gen",
        }
        for cat in VAULT_CATEGORIES:
            btn = QPushButton(CAT_LABELS.get(cat, cat.capitalize()))
            btn.setObjectName("VaultCategoryBtn")
            btn.setToolTip(
                "Two-factor codes (authenticator)"
                if cat == "2fa"
                else f"{cat.capitalize()} secrets"
            )
            btn.setCheckable(True)
            if cat == "all":
                btn.setChecked(True)
            self.cat_btn_group.addButton(btn)
            self._cat_buttons[cat] = btn
            cats_layout.addWidget(btn)
            btn.clicked.connect(
                lambda checked, c=cat: self._on_category_selected(c)
            )

        cats_layout.addStretch()
        root_layout.addLayout(cats_layout)

        # ── Scroll Area for Secret Cards ──
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )

        self.cards_container = QWidget()
        self.cards_layout = QVBoxLayout(self.cards_container)
        self.cards_layout.setContentsMargins(2, 2, 2, 2)
        self.cards_layout.setSpacing(8)
        self.cards_layout.addStretch()

        self.scroll_area.setWidget(self.cards_container)
        root_layout.addWidget(self.scroll_area)

    def set_media_count(self, count: Optional[int]) -> None:
        """Show Media Vault item count while unlocked, neutral text locked."""
        if count and count > 0:
            noun = "item" if count == 1 else "items"
            self.media_btn.setText(f"🖼️  Media Vault  ·  {count} {noun}")
        else:
            self.media_btn.setText("🖼️  Media Vault  ·  Photos && videos")

    def _sync_lock_ui(self) -> None:
        """Synchronize badge and lock button to current controller state."""
        is_unlocked = self._controller.is_unlocked
        self.badge_lbl.setText("🔓 Unlocked" if is_unlocked else "🔒 Locked")
        self.badge_lbl.setProperty(
            "unlocked", "true" if is_unlocked else "false"
        )
        if self.badge_lbl.style():
            self.badge_lbl.style().unpolish(self.badge_lbl)
            self.badge_lbl.style().polish(self.badge_lbl)
        self.lock_toggle_btn.setText("🔒" if is_unlocked else "🔓")
        self.lock_toggle_btn.setToolTip(
            "Lock Vault" if is_unlocked else "Unlock Vault"
        )

    def _wire_signals(self) -> None:
        self._controller.vault_unlocked.connect(self._on_vault_unlocked)
        self._controller.vault_locked.connect(self._on_vault_locked)
        self._controller.secrets_changed.connect(self.refresh_list)

    def showEvent(self, event) -> None:
        """Ensure global event filter is attached whenever panel becomes
        visible."""
        app = QApplication.instance()
        if app:
            app.installEventFilter(self)
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        """Ensure global event filter is detached whenever panel is hidden."""
        self._otp_timer.stop()
        app = QApplication.instance()
        if app:
            app.removeEventFilter(self)
        super().hideEvent(event)

    def show_panel(self) -> None:
        """Display the drawer panel and notify."""
        self.show()
        self.refresh_list()
        self._controller.panel_visibility_changed.emit(True)

    def hide_panel(self) -> None:
        """Hide the drawer panel, scrub revealed plaintexts, and notify."""
        self.scrub_all_revealed()
        self.hide()
        self.close_requested.emit()
        self._controller.panel_visibility_changed.emit(False)

    def scrub_all_revealed(self) -> None:
        """Immediately purge revealed plaintext across all rendered cards."""
        for i in range(self.cards_layout.count()):
            item = self.cards_layout.itemAt(i)
            if (
                item
                and item.widget()
                and isinstance(item.widget(), SecretCard)
            ):
                item.widget().scrub_revealed()

    def toggle_panel(self) -> None:
        """Toggle panel visibility safely based on hidden state."""
        if not self.isHidden():
            self.hide_panel()
        else:
            self.show_panel()

    def _on_search_changed(self, text: str) -> None:
        self._search_query = text
        self._search_timer.start()

    def _apply_debounced_search(self) -> None:
        self.refresh_list()

    def _on_category_selected(self, category: str) -> None:
        self._active_category = category
        is_otp = category == "2fa"
        self.otp_tools_btn.setVisible(is_otp)
        self.add_btn.setText("+ Add 2FA" if is_otp else "+ Add Secret")
        self.add_btn.setToolTip(
            "Add a two-factor account (QR code, link or key)"
            if is_otp
            else "Add new encrypted secret"
        )
        self.search_box.setPlaceholderText(
            "Search 2FA accounts…" if is_otp else "Search secrets…"
        )
        self.refresh_list()

    def show_category(self, category: str) -> None:
        """Select a category pill from outside (e.g. tray, Spotlight)."""
        btn = self._cat_buttons.get(category)
        if btn is None:
            return
        btn.setChecked(True)
        self._on_category_selected(category)

    def _on_add_clicked(self) -> None:
        if self._active_category == "2fa":
            self._prompt_add_otp()
        else:
            self._prompt_add_secret()

    def _toggle_lock(self) -> None:
        if self._controller.is_unlocked:
            self._controller.lock()
        else:
            self._prompt_unlock()

    def _on_vault_unlocked(self) -> None:
        self._sync_lock_ui()
        self.refresh_list()

    def _on_vault_locked(self) -> None:
        self.scrub_all_revealed()
        self._sync_lock_ui()
        self.refresh_list()

    def _guarded(self, fn: Callable, *args, **kwargs):
        """Execute a controller mutation safely, catching any domain exceptions
        at UI boundary."""
        try:
            return fn(*args, **kwargs)
        except (VaultLockedError, ValueError, OSError, sqlite3.Error) as exc:
            self._controller.status_message.emit(f"⚠ {exc}")
            return None

    def _save_with_relock_retry(self, fn: Callable, *args, **kwargs):
        """Execute mutation; if failed because vault locked in background,
        prompt unlock and retry."""
        res = self._guarded(fn, *args, **kwargs)
        if (
            res is None
            and not self._controller.is_unlocked
            and self._prompt_unlock()
        ):
            res = self._guarded(fn, *args, **kwargs)
        return res

    def _prompt_unlock(self) -> bool:
        dlg = VaultUnlockDialog(self._controller, parent=self)
        prepare_dialog_for_current_workspace(dlg)
        try:
            return dlg.exec() == VaultUnlockDialog.DialogCode.Accepted
        finally:
            dlg.deleteLater()

    def _prompt_add_secret(
        self,
        prefill_secret: str = "",
        prefill_title: str = "",
        prefill_category: str = "generic",
    ) -> Optional[int]:
        if not self._controller.is_unlocked:
            if not self._prompt_unlock():
                return None

        dlg = SecretDialog(
            title=prefill_title,
            category=prefill_category,
            secret_payload=prefill_secret,
            parent=self,
        )
        self._controller.vault_locked.connect(dlg.reject)
        prepare_dialog_for_current_workspace(dlg)
        try:
            if dlg.exec() == SecretDialog.DialogCode.Accepted:
                data = dlg.get_data()
                title, secret_text, category = data
                expires_at = data.expires_at
                if title and secret_text:
                    as_otp = self._offer_otp_instead(
                        title, secret_text, category
                    )
                    if as_otp is not False:  # saved as 2FA, or cancelled
                        return as_otp
                    dup = self._controller.find_duplicate(secret_text)
                    if dup is not None:
                        self._controller.status_message.emit(
                            f"🛡️ Already saved as '{dup.title}'"
                        )
                        return dup.id
                    return self._save_with_relock_retry(
                        self._controller.add_secret,
                        title,
                        secret_text,
                        category=category,
                        expires_at=expires_at,
                    )
            return None
        finally:
            dlg.scrub_inputs()
            dlg.deleteLater()

    def _prompt_edit_secret(self, item_id: int) -> None:
        if not self._controller.is_unlocked:
            if not self._prompt_unlock():
                return

        summaries = self._controller.list_secrets()
        matching = [s for s in summaries if s.id == item_id]
        if not matching:
            return

        summary = matching[0]

        # Pre-fill current secret so user can see and edit it (not type from
        # scratch)
        current_secret = ""
        try:
            current_secret = self._controller.reveal_secret(item_id) or ""
        except Exception:
            pass

        dlg = SecretDialog(
            title=summary.title,
            category=summary.category,
            item_id=item_id,
            secret_payload=current_secret,
            expires_at=summary.expires_at,
            parent=self,
        )
        self._controller.vault_locked.connect(dlg.reject)
        prepare_dialog_for_current_workspace(dlg)
        try:
            if dlg.exec() == SecretDialog.DialogCode.Accepted:
                data = dlg.get_data()
                title, secret_text, category = data
                expires_at = data.expires_at
                self._save_with_relock_retry(
                    self._controller.update_secret,
                    item_id=item_id,
                    title=title,
                    secret_text=secret_text,
                    category=category,
                    expires_at=expires_at or "",
                )
        finally:
            dlg.scrub_inputs()
            dlg.deleteLater()

    def _on_export_vault(self) -> None:
        if not self._controller.is_unlocked:
            if not self._prompt_unlock():
                return

        dlg = VaultBackupDialog(mode="export", parent=self)
        prepare_dialog_for_current_workspace(dlg)
        if dlg.exec() != VaultBackupDialog.DialogCode.Accepted:
            return
        passphrase = dlg.get_passphrase()
        if not passphrase:
            return

        file_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Encrypted Vault Backup",
            "dotghost_vault_backup.vault",
            "Vault Backup (*.vault);;All Files (*)",
        )
        if not file_path:
            return

        try:
            count = self._controller.export_vault(passphrase, file_path)
            QMessageBox.information(
                self,
                "Export Complete",
                f"Successfully exported {count} secret(s)"
                f" to:\n{file_path}\n\n🔒 Package is fully encrypted with"
                " AES-256-GCM.\nKeep your export passphrase safe to restore"
                " it later.",
            )
            self._controller.status_message.emit(
                f"📦 Exported {count} encrypted secrets"
            )
        except Exception as exc:
            logger.error("Failed to export vault backup: %s", exc)
            QMessageBox.critical(
                self, "Export Failed", f"Failed to export vault: {exc}"
            )

    def _on_import_vault(self) -> None:
        if not self._controller.is_unlocked:
            if not self._prompt_unlock():
                return

        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Encrypted Vault Backup to Import",
            "",
            "Vault Backup (*.vault);;All Files (*)",
        )
        if not file_path:
            return

        dlg = VaultBackupDialog(
            mode="import", file_path=file_path, parent=self
        )
        prepare_dialog_for_current_workspace(dlg)
        if dlg.exec() != VaultBackupDialog.DialogCode.Accepted:
            return
        passphrase = dlg.get_passphrase()
        if not passphrase:
            return

        try:
            result = self._controller.import_vault(passphrase, file_path)
            imported = result.get("imported_count", 0)
            skipped = result.get("skipped_count", 0)
            QMessageBox.information(
                self,
                "Import Complete",
                "Successfully verified and imported "
                f"{imported}"
                " secret(s).\n"
                f"{skipped}"
                " duplicate(s) skipped.",
            )
            self._controller.status_message.emit(
                f"📥 Imported {imported} secrets ({skipped} skipped)"
            )
            self.refresh_list()
        except Exception as exc:
            logger.error("Failed to import vault backup: %s", exc)
            QMessageBox.critical(
                self, "Import Failed", f"Failed to import vault: {exc}"
            )

    def _handle_delete_secret(self, item_id: int) -> None:
        self._guarded(self._controller.delete_secret, item_id)

    def _prompt_history_secret(self, item_id: int) -> None:
        if not self._controller.is_unlocked:
            if not self._prompt_unlock():
                return

        summaries = self._controller.list_secrets()
        matching = [s for s in summaries if s.id == item_id]
        if not matching:
            return

        from ui.vault.history_dialog import PasswordHistoryDialog

        dlg = PasswordHistoryDialog(matching[0], self._controller, parent=self)
        prepare_dialog_for_current_workspace(dlg)
        try:
            dlg.exec()
        finally:
            dlg.deleteLater()

    def _on_import_csv(self) -> None:
        """Open the CSV import dialog to import passwords from Google, Edge,
        Firefox, etc."""
        if not self._controller.is_unlocked:
            if not self._prompt_unlock():
                return

        dlg = CsvImportDialog(self._controller, parent=self)
        prepare_dialog_for_current_workspace(dlg)
        try:
            if dlg.exec() == CsvImportDialog.DialogCode.Accepted:
                self.refresh_list()
                self._controller.status_message.emit(
                    "📋 CSV import complete ✓"
                )
        finally:
            dlg.deleteLater()

    def _show_guide(self) -> None:
        """Display the comprehensive Vault security, architecture, and
        shortcuts guide."""
        dlg = VaultGuideDialog(parent=self)
        prepare_dialog_for_current_workspace(dlg)
        try:
            dlg.exec()
        finally:
            dlg.deleteLater()

    def refresh_list(self) -> None:
        """Clear and repopulate secret cards matching current filters."""
        # Clear existing cards and disconnect signals to avoid calling scrub on
        # deleted widgets
        while self.cards_layout.count() > 1:
            child = self.cards_layout.takeAt(0)
            widget = child.widget() if child else None
            if widget and isinstance(widget, SecretCard):
                try:
                    self._controller.vault_locked.disconnect(
                        widget.scrub_revealed
                    )
                except (TypeError, RuntimeError):
                    pass
            if widget:
                widget.hide()
                widget.deleteLater()
        self._otp_timer.stop()

        summaries = self._controller.list_secrets(
            category=self._active_category,
            search_query=self._search_query,
        )

        # ── State 1: Locked Banner if locked ──
        if not self._controller.is_unlocked:
            banner = QFrame()
            banner.setObjectName("SecretCard")
            b_layout = QVBoxLayout(banner)
            b_layout.setContentsMargins(16, 20, 16, 20)
            b_layout.setSpacing(10)

            lock_icon = QLabel("🔒")
            lock_icon.setStyleSheet(
                "font-size: 28px; background: transparent;"
            )
            lock_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)

            msg = QLabel(
                "The Vault is Locked\nUnlock to view and manage encrypted "
                "secrets."
            )
            msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
            msg.setStyleSheet(
                "color: #8c969d; font-size: 12px; background: transparent;"
            )

            unlock_btn = QPushButton("🔓 Unlock Vault")
            unlock_btn.setObjectName("VaultAddBtn")
            unlock_btn.setFixedHeight(34)
            unlock_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            unlock_btn.clicked.connect(self._prompt_unlock)

            b_layout.addWidget(lock_icon)
            b_layout.addWidget(msg)
            b_layout.addWidget(unlock_btn)

            self.cards_layout.insertWidget(0, banner)
            return

        # ── 2FA: keys saved as ordinary secrets before this tab existed ──
        idx = 0
        if self._active_category == "2fa" and not self._search_query:
            candidates = self._controller.otp_candidates()
            if candidates:
                self.cards_layout.insertWidget(
                    idx, self._build_candidates_banner(candidates)
                )
                idx += 1
            coverage = self._controller.otp_coverage()
            if coverage.missing_2fa:
                self.cards_layout.insertWidget(
                    idx, self._build_coverage_banner(coverage)
                )
                idx += 1

        # ── State 2: Empty State if 0 items ──
        if not summaries and self._active_category == "2fa":
            self.cards_layout.insertWidget(idx, self._build_otp_empty_state())
            return
        if not summaries:
            empty_frame = QFrame()
            e_layout = QVBoxLayout(empty_frame)
            e_layout.setContentsMargins(16, 28, 16, 28)
            e_layout.setSpacing(8)

            icon_lbl = QLabel("🛡️")
            icon_lbl.setStyleSheet("font-size: 28px; background: transparent;")
            icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)

            text_lbl = QLabel("No secrets stored in The Vault.")
            text_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            text_lbl.setStyleSheet(
                "color: #6d767c; font-size: 12px; background: transparent;"
            )

            add_first_btn = QPushButton("+ Add First Secret")
            add_first_btn.setObjectName("VaultAddBtn")
            add_first_btn.setFixedHeight(32)
            add_first_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            add_first_btn.clicked.connect(self._prompt_add_secret)

            e_layout.addWidget(icon_lbl)
            e_layout.addWidget(text_lbl)
            e_layout.addWidget(add_first_btn)

            # Quick Security Guide Card
            guide_card = QFrame()
            guide_card.setObjectName("VaultEmptyGuideCard")
            g_layout = QVBoxLayout(guide_card)
            g_layout.setContentsMargins(12, 12, 12, 12)
            g_layout.setSpacing(6)

            g_title = QLabel("💡 Quick Security Guide")
            g_title.setObjectName("VaultEmptyGuideTitle")
            g_layout.addWidget(g_title)

            tips = [
                (
                    "⌨️",
                    "Toggle Vault",
                    (
                        "Press <b>Ctrl+Shift+V</b> anytime to summon or close "
                        "this drawer."
                    ),
                ),
                (
                    "⏱️",
                    "Auto-Scrub",
                    (
                        "Copied secrets auto-clear from clipboard after 30"
                        " seconds."
                    ),
                ),
                (
                    "📜",
                    "Version History",
                    (
                        "Retains last 3 encrypted versions for single-click "
                        "rollback."
                    ),
                ),
                (
                    "⏳",
                    "Expiration",
                    (
                        "Set expiration dates to track temporary tokens with "
                        "status badges."
                    ),
                ),
                (
                    "📦",
                    "Encrypted Backups",
                    (
                        "Click <b>📤</b> in the top bar to export an"
                        " AES-256-GCM (.vault) package."
                    ),
                ),
            ]

            for icon, label, text in tips:
                tip_lbl = QLabel(f"{icon} <b>{label}:</b> {text}")
                tip_lbl.setObjectName("VaultEmptyGuideItem")
                tip_lbl.setWordWrap(True)
                g_layout.addWidget(tip_lbl)

            e_layout.addWidget(guide_card)

            self.cards_layout.insertWidget(0, empty_frame)
            return

        # ── State 3: Populated Cards ──
        if self._active_category == "2fa" and self._otp_tip_needed():
            self.cards_layout.insertWidget(idx, self._build_otp_tip())
            idx += 1
        has_otp = any(s.category == "2fa" for s in summaries)
        favorites = self._controller.otp_favorites() if has_otp else set()
        coverage = self._controller.otp_coverage() if has_otp else None
        if self._active_category == "2fa":
            summaries = sorted(summaries, key=lambda s: s.id not in favorites)
        for summary in summaries:
            otp = (
                self._controller.get_otp(summary.id)
                if summary.category == "2fa"
                else None
            )
            if otp is not None:
                card = OtpCard(
                    StoredOtp(summary.id, otp, summary.id in favorites),
                    self._controller,
                    parent=self.cards_container,
                    site=coverage.for_otp(summary.id) if coverage else None,
                )
                card.rename_requested.connect(self._prompt_rename_otp)
                card.delete_requested.connect(self._confirm_delete_otp)
                card.qr_requested.connect(self._show_otp_qr)
            else:
                card = SecretCard(
                    summary, self._controller, parent=self.cards_container
                )
                card.edit_requested.connect(self._prompt_edit_secret)
                card.delete_requested.connect(self._handle_delete_secret)
                card.history_requested.connect(self._prompt_history_secret)
            self.cards_layout.insertWidget(idx, card)
            idx += 1
        if self._otp_cards():
            self._otp_timer.start()

    # ── 2FA ──

    def _otp_cards(self) -> list:
        cards = []
        for i in range(self.cards_layout.count()):
            item = self.cards_layout.itemAt(i)
            widget = item.widget() if item else None
            if isinstance(widget, OtpCard):
                cards.append(widget)
        return cards

    def _tick_otp_cards(self) -> None:
        if not self._controller.is_unlocked:
            self._otp_timer.stop()
            return
        now = time.time()
        for card in self._otp_cards():
            card.tick(now)

    def _otp_tip_needed(self) -> bool:
        try:
            return not self._controller.service.independent_password
        except Exception:
            return False

    def _build_candidates_banner(self, candidates) -> QFrame:
        banner = QFrame()
        banner.setObjectName("VaultEmptyGuideCard")
        row = QHBoxLayout(banner)
        row.setContentsMargins(10, 8, 10, 8)
        count = len(candidates)
        text = QLabel(
            f"🔑 {count} saved secret{'s look' if count != 1 else ' looks'} "
            "like a 2FA key. Turn "
            f"{'them' if count != 1 else 'it'} into live codes?"
        )
        text.setWordWrap(True)
        text.setObjectName("VaultEmptyGuideItem")
        review = QPushButton("Review")
        review.setObjectName("VaultAddBtn")
        review.setCursor(Qt.CursorShape.PointingHandCursor)
        review.clicked.connect(self._review_otp_candidates)
        row.addWidget(text, 1)
        row.addWidget(review)
        return banner

    def _build_coverage_banner(self, coverage) -> QFrame:
        banner = QFrame()
        banner.setObjectName("VaultEmptyGuideCard")
        row = QHBoxLayout(banner)
        row.setContentsMargins(10, 8, 10, 8)
        missing = coverage.missing_2fa
        names = ", ".join(s.name for s in missing[:3])
        more = f" and {len(missing) - 3} more" if len(missing) > 3 else ""
        text = QLabel(
            f"🛡️ {len(missing)} site{'s have' if len(missing) != 1 else ' has'} a "
            f"saved password but no 2FA: {names}{more}."
        )
        text.setTextFormat(Qt.TextFormat.PlainText)
        text.setWordWrap(True)
        text.setObjectName("VaultEmptyGuideItem")
        review = QPushButton("Check")
        review.setObjectName("VaultAddBtn")
        review.setCursor(Qt.CursorShape.PointingHandCursor)
        review.clicked.connect(self._show_otp_coverage)
        row.addWidget(text, 1)
        row.addWidget(review)
        return banner

    def _show_otp_tools(self) -> None:
        menu = QMenu(self)
        menu.addAction("📤 Export all (encrypted, Aegis format)…",
                       self._export_otp_accounts)
        menu.addAction("🛡️ 2FA coverage check…", self._show_otp_coverage)
        menu.addSeparator()
        menu.addAction("📲 Send to phone (QR, no network)…", self._send_otp_to_phone)
        menu.addAction("📷 Receive from phone (webcam)…", self._receive_from_phone)
        menu.exec(self.otp_tools_btn.mapToGlobal(
            self.otp_tools_btn.rect().bottomLeft()))

    def _export_otp_accounts(self) -> int:
        if not self._controller.is_unlocked and not self._prompt_unlock():
            return 0
        from ui.vault.otp_tools import export_otp_accounts

        return export_otp_accounts(self, self._controller)

    def _send_otp_to_phone(self) -> bool:
        if not self._controller.is_unlocked and not self._prompt_unlock():
            return False
        from ui.vault.qr_bridge_dialogs import send_to_phone

        return send_to_phone(self, self._controller)

    def _receive_from_phone(self) -> None:
        if not self._controller.is_unlocked and not self._prompt_unlock():
            return
        from ui.vault.qr_bridge_dialogs import receive_from_phone

        if receive_from_phone(self, self._controller) is not None:
            self.refresh_list()

    def _show_otp_coverage(self) -> None:
        if not self._controller.is_unlocked and not self._prompt_unlock():
            return
        from ui.vault.otp_tools import CoverageDialog

        dlg = CoverageDialog(self._controller, self._controller.otp_coverage(),
                             parent=self)
        self._controller.vault_locked.connect(dlg.reject)
        prepare_dialog_for_current_workspace(dlg)
        try:
            dlg.exec()
            issuer = dlg.set_up_requested
        finally:
            dlg.deleteLater()
        self.refresh_list()
        if issuer:
            self._prompt_add_otp(issuer_hint=issuer)

    def _review_otp_candidates(self) -> None:
        candidates = self._controller.otp_candidates()
        if not candidates:
            self.refresh_list()
            return
        from ui.vault.otp_add_dialog import ConvertKeysDialog

        dlg = ConvertKeysDialog(self._controller, candidates, parent=self)
        self._controller.vault_locked.connect(dlg.reject)
        prepare_dialog_for_current_workspace(dlg)
        try:
            dlg.exec()
        finally:
            dlg.deleteLater()

    def _offer_otp_instead(self, title: str, secret_text: str, category: str):
        """If a new secret is clearly a 2FA key, offer to save it as one.

        Returns the new 2FA item id, False to save normally, or None if the
        user cancelled.
        """
        if category == "password":
            return False
        from core.security.vault.authenticator import key_from_secret

        account = key_from_secret(secret_text, title)
        if account is None:
            return False
        reply = QMessageBox.question(
            self,
            "Save as a 2FA account?",
            f"“{title}” looks like a 2FA key. Save it in the 2FA tab so the "
            "app shows its codes?",
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.No
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Yes,
        )
        if reply == QMessageBox.StandardButton.Cancel:
            return None
        if reply != QMessageBox.StandardButton.Yes:
            return False
        result = self._save_with_relock_retry(
            self._controller.add_otp_accounts, [account]
        )
        if result is None:
            return None
        if result.added:
            self._controller.status_message.emit("🔐 Saved as a 2FA account ✓")
            return result.added[0]
        dup = self._controller.service.authenticator.find_duplicate(account)
        self._controller.status_message.emit("🔐 Already in your 2FA accounts")
        return dup.item_id if dup else None

    def _build_otp_tip(self) -> QLabel:
        tip = QLabel(
            "💡 Your 2FA codes open with the same password as the app. "
            "For real two-factor protection, turn on <b>Settings → Security → "
            "Use a separate password for The Vault</b>."
        )
        tip.setObjectName("VaultEmptyGuideItem")
        tip.setWordWrap(True)
        return tip

    def _build_otp_empty_state(self) -> QFrame:
        frame = QFrame()
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(16, 24, 16, 24)
        layout.setSpacing(8)
        icon = QLabel("🔐")
        icon.setStyleSheet("font-size: 28px; background: transparent;")
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title = QLabel("Add your first 2FA account")
        title.setObjectName("SecretTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body = QLabel(
            "Scan the QR code a site shows when you turn on two-factor "
            "sign-in. Codes stay encrypted in The Vault and never enter "
            "clipboard history."
        )
        body.setWordWrap(True)
        body.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body.setStyleSheet(
            "color: #8c969d; font-size: 12px; background: transparent;"
        )
        add = QPushButton("+ Add 2FA account")
        add.setObjectName("VaultAddBtn")
        add.setFixedHeight(32)
        add.setCursor(Qt.CursorShape.PointingHandCursor)
        add.clicked.connect(self._prompt_add_otp)
        hint = QLabel(
            "Moving from Google Authenticator? Show its Transfer accounts "
            "QR code to your webcam. For Microsoft accounts, pick “use a different "
            "authenticator app”."
        )
        hint.setObjectName("VaultEmptyGuideItem")
        hint.setWordWrap(True)
        for widget in (icon, title, body, add, hint):
            layout.addWidget(widget)
        if self._otp_tip_needed():
            layout.addWidget(self._build_otp_tip())
        return frame

    def _prompt_add_otp(self, prefill_text: str = "", issuer_hint: str = "") -> int:
        """Open the add-account dialog; return how many accounts were added."""
        if not self._controller.is_unlocked and not self._prompt_unlock():
            return 0
        from ui.vault.otp_add_dialog import AddOtpDialog

        dlg = AddOtpDialog(self._controller, prefill_text=prefill_text, parent=self)
        if issuer_hint:
            dlg.issuer_edit.setText(issuer_hint)
        self._controller.vault_locked.connect(dlg.reject)
        prepare_dialog_for_current_workspace(dlg)
        try:
            dlg.exec()
            return dlg.added_count
        finally:
            dlg.scrub()
            dlg.deleteLater()

    def _prompt_rename_otp(self, item_id: int) -> None:
        account = self._controller.get_otp(item_id)
        if account is None:
            return
        from ui.vault.otp_add_dialog import RenameOtpDialog

        dlg = RenameOtpDialog(account.issuer, account.account, parent=self)
        self._controller.vault_locked.connect(dlg.reject)
        prepare_dialog_for_current_workspace(dlg)
        try:
            if dlg.exec() == RenameOtpDialog.DialogCode.Accepted:
                issuer, name = dlg.values()
                self._save_with_relock_retry(
                    self._controller.rename_otp, item_id, issuer, name
                )
        finally:
            dlg.deleteLater()

    def _confirm_delete_otp(self, item_id: int) -> None:
        account = self._controller.get_otp(item_id)
        if account is None:
            return
        reply = QMessageBox.warning(
            self,
            "Delete 2FA account",
            f"Delete the 2FA account “{account.title}”?\n\n"
            "If two-factor sign-in is still on for this account and you have "
            "no backup codes, you could be locked out. Turn 2FA off on the "
            "site first, or move the account to another app.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._guarded(self._controller.delete_secret, item_id)

    def _show_otp_qr(self, item_id: int) -> None:
        from ui.vault.otp_add_dialog import OtpQrDialog

        from ui.vault.confirm_password import require_password

        title = getattr(self._controller.get_otp(item_id), "title", "")
        if not require_password(
            self._controller,
            "Anyone who sees or photographs this QR code can make your codes "
            f"for “{title}”. Show it only to scan it into your own phone.",
            parent=self,
        ):
            return
        link = self._controller.otp_link(item_id)
        if not link:
            return
        dlg = OtpQrDialog(link, title, parent=self)
        del link
        self._controller.vault_locked.connect(dlg.reject)
        prepare_dialog_for_current_workspace(dlg)
        try:
            dlg.exec()
        finally:
            dlg.deleteLater()
