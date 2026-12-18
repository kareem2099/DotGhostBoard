"""
ui/vault/wiring.py
──────────────────
Wires The Vault subsystem into the Dashboard window.
Unifies drawer resize handling, keyboard shortcuts, and signal routing.

v2.0.0 Cerberus — Phase 7 Vault UI Subsystem.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import QBoxLayout

from core.constants import VAULT_DRAWER_WIDTH
from ui.vault.vault_controller import VaultController
from ui.vault.vault_panel import VaultPanel

if TYPE_CHECKING:
    from ui.dashboard import Dashboard


def open_recovery(dashboard):
    from ui.vault.recovery_dialog import RecoveryDialog
    from ui.window_utils import prepare_dialog_for_current_workspace

    dialog = RecoveryDialog(
        service=dashboard.security_service,
        dashboard=dashboard,
        parent=dashboard,
    )
    prepare_dialog_for_current_workspace(dialog)
    try:
        dialog.exec()
    finally:
        dialog.deleteLater()


def attach_vault(
    dashboard: Dashboard, container_layout: QBoxLayout
) -> tuple[VaultController, VaultPanel]:
    """
    Instantiate and attach The Vault controller, drawer panel, shortcut, and
    signals
    to the Dashboard window. Encapsulates drawer width adjustments on
    visibility change.
    """
    controller = VaultController(
        vault_service=dashboard.security_service.vault, parent=dashboard
    )
    controller.status_message.connect(dashboard.statusBar().showMessage)

    def recovery_warning():
        tray = getattr(dashboard, "tray_manager", None)
        if tray:
            tray.show_message(
                "Vault backup needs attention",
                "A recovery copy could not be saved. Open Settings → "
                "Recovery to check the backup folder.",
                category="security",
                dedupe_key="recovery-failure",
                cooldown=300,
                action_callback=dashboard._open_settings,
                action_label="Open settings",
            )

    controller.recovery_backup_failed.connect(recovery_warning)

    panel = VaultPanel(controller=controller, parent=dashboard)
    from ui.vault.expiry_reminders import attach_reminders
    attach_reminders(dashboard, controller, panel)
    panel.hide()
    container_layout.addWidget(panel)

    shortcut = QShortcut(QKeySequence("Ctrl+Shift+V"), dashboard)

    def _toggle() -> None:
        panel.toggle_panel()

    def _on_visibility(shown: bool) -> None:
        if not dashboard.isVisible():
            return
        if dashboard.isMaximized() or dashboard.isFullScreen():
            dashboard.setMinimumWidth(
                400 + (VAULT_DRAWER_WIDTH if shown else 0)
            )
            return
        if not shown:
            dashboard.setMinimumWidth(400)
        delta = VAULT_DRAWER_WIDTH if shown else -VAULT_DRAWER_WIDTH
        new_width = max(400, dashboard.width() + delta)
        dashboard.resize(new_width, dashboard.height())
        if shown:
            dashboard.setMinimumWidth(400 + VAULT_DRAWER_WIDTH)

    shortcut.activated.connect(_toggle)

    if hasattr(dashboard, "topbar") and dashboard.topbar:
        dashboard.topbar.vault_clicked.connect(_toggle)

    if hasattr(dashboard, "sidebar_widget") and dashboard.sidebar_widget:
        dashboard.sidebar_widget.vault_toggle_requested.connect(_toggle)

    controller.secret_copy_starting.connect(
        lambda: getattr(dashboard, "watcher", None)
        and dashboard.watcher.mark_self_paste()
    )
    controller.panel_visibility_changed.connect(_on_visibility)

    # When a Vault deletion also sweeps clipboard history, remove the card
    # from the UI
    def _on_history_item_removed(item_id: int) -> None:
        hc = getattr(dashboard, "history_controller", None)
        if hc and hasattr(hc, "remove_card"):
            hc.remove_card(item_id)

    controller.history_item_removed.connect(_on_history_item_removed)

    # Expose attributes on dashboard instance for backward compatibility and
    # tests
    dashboard.vault_controller = controller
    dashboard.vault_panel = panel
    dashboard.vault_shortcut = shortcut
    dashboard._toggle_vault = _toggle
    dashboard._on_vault_visibility = _on_visibility

    from ui.vault.media_capture import MediaCapture
    from ui.vault.media_gallery import MediaGallery

    media = dashboard.media_capture = MediaCapture(dashboard, controller)
    gallery = dashboard.media_gallery = MediaGallery(media, controller,
                                                     dashboard)

    def open_media():
        if dashboard._is_locked():
            dashboard.show_and_raise()
        if dashboard._is_locked():
            return
        if not controller.is_unlocked and not panel._prompt_unlock():
            return
        controller.touch()
        gallery.show()
        gallery.raise_()
        gallery.activateWindow()
        gallery.refresh()

    def _refresh_media_badge() -> None:
        count = None
        if controller.is_unlocked:
            try:
                count = media.store.count()
            except Exception:
                count = None
        if hasattr(dashboard.sidebar_widget, "set_media_count"):
            dashboard.sidebar_widget.set_media_count(count)
        if hasattr(panel, "set_media_count"):
            panel.set_media_count(count)

    controller.vault_unlocked.connect(_refresh_media_badge)
    controller.vault_locked.connect(_refresh_media_badge)
    media.changed.connect(_refresh_media_badge)
    _refresh_media_badge()

    dashboard.sidebar_widget.media_btn.clicked.connect(open_media)
    panel.media_btn.clicked.connect(open_media)
    media_shortcut = QShortcut(QKeySequence("Ctrl+Shift+M"), dashboard)
    media_shortcut.activated.connect(open_media)
    return controller, panel
