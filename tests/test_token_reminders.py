from types import SimpleNamespace

from core.security.vault.expiry_reminders import (
    ExpiryReminders, deadline, phone_code,
)


def test_offline_locked_delivery_renewal_and_deletion(tmp_path):
    store = ExpiryReminders(tmp_path / "vault.db")
    token = SimpleNamespace(id=1, category="token", title="private company",
                            expires_at="2030-01-01T12:00:00+00:00")
    key = bytes(range(32))
    at = deadline(token.expires_at)
    code = phone_code(key, token)
    assert code.startswith("DGB1:") and code.endswith(f":{at}")
    store.sync(key, [token])
    assert token.title not in store.path.read_text()
    sent = []

    def notify(expired):
        sent.append(expired)
        return True

    store.deliver(at - 86401, notify)
    store.deliver(at - 86400, notify)
    store.deliver(at - 86000, notify)
    ExpiryReminders(tmp_path / "vault.db").deliver(at, notify)
    store.deliver(at + 1, notify)
    assert sent == [False, True]
    token.expires_at = "2031-01-01T12:00:00+00:00"
    store.sync(key, [token])
    assert code.split(":")[1] == phone_code(key, token).split(":")[1]
    after = deadline(token.expires_at) + 100000
    store.deliver(after, lambda _: False)
    store.deliver(after, notify)
    assert sent == [False, True, True]
    store.sync(key, [])
    assert store.path.read_text() == "{}"


def test_dashboard_qr_and_locked_notification(mock_dashboard, monkeypatch):
    from unittest.mock import MagicMock
    from PyQt6.QtWidgets import QDialog, QLabel, QPushButton
    from ui.vault import expiry_reminders as ui

    dashboard = mock_dashboard
    controller = dashboard.vault_controller
    dashboard.tray_manager = MagicMock()
    dashboard.security_service.setup_master_password("Expiry-Test-Password")
    controller.add_secret("Private account", "Secret test value",
                          category="token",
                          expires_at="2090-01-01T12:00:00+00:00")
    dashboard.vault_panel.show_panel()
    codes = []

    def inspect(dialog):
        labels = dialog.findChildren(QLabel)
        assert any(not label.pixmap().isNull() for label in labels)
        codes.extend(label.text() for label in labels
                     if label.text().startswith("DGB1:"))
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QDialog, "exec", inspect)
    buttons = dashboard.vault_panel.findChildren(QPushButton)
    next(btn for btn in buttons if btn.text() == "Phone reminder").click()
    assert len(codes) == 1
    _, uid, at = codes[0].split(":")
    assert len(uid) == 32
    controller.lock()
    monkeypatch.setattr(ui, "time",
                        SimpleNamespace(time=lambda: int(at) + 15))
    dashboard.security_controller.lock_state_changed.emit(True)
    tray = dashboard.tray_manager
    tray.show_message.assert_called_once()
    assert tray.show_message.call_args.args == (
        "Token reminder", "A token has expired. Review your Vault.")
