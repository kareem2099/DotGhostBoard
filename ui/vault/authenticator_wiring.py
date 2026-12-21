"""
ui/vault/authenticator_wiring.py
────────────────────────────────
Connect the Vault's 2FA accounts to Spotlight and the tray menu.

Both only list accounts while the app and The Vault are unlocked, and both
copy codes through VaultController.copy_otp_code (no history, auto-clear).
"""

from __future__ import annotations


def attach_authenticator(dashboard) -> None:
    controller = getattr(dashboard, "vault_controller", None)
    panel = getattr(dashboard, "vault_panel", None)
    if controller is None or panel is None:
        return

    def list_accounts(query: str = ""):
        if dashboard._is_locked() or not controller.is_unlocked:
            return []
        return controller.list_otp(query)

    def copy_code(item_id: int) -> None:
        if dashboard._is_locked():
            return
        controller.touch()
        controller.copy_otp_code(item_id)

    def open_2fa() -> None:
        dashboard.show_and_raise()        # shows the lock screen if locked
        if dashboard._is_locked():
            return
        if panel.isHidden():
            panel.show_panel()
        panel.show_category("2fa")
        if not controller.is_unlocked:
            panel._prompt_unlock()

    spotlight = getattr(dashboard, "spotlight_dialog", None)
    if spotlight is not None and hasattr(spotlight, "set_otp_source"):
        spotlight.set_otp_source(list_accounts, copy_code)

    tray = getattr(dashboard, "tray_manager", None)
    if tray is not None and hasattr(tray, "set_otp_source"):
        tray.set_otp_source(lambda: list_accounts(""), copy_code)
        tray.open_2fa_requested.connect(open_2fa)

        def refresh_tray(*_args) -> None:
            dashboard._update_tray_menu_and_tooltip()

        # The tray menu lists account names only while the Vault is open.
        controller.vault_unlocked.connect(refresh_tray)
        controller.vault_locked.connect(refresh_tray)
        controller.secrets_changed.connect(refresh_tray)
        refresh_tray()

    dashboard.open_2fa = open_2fa
