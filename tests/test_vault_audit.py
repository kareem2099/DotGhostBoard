"""Regressions found while auditing Vault import, dialogs and recovery."""

import os
import json
import io
import threading
import sqlite3
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PyQt6.QtWidgets import QDialog, QMessageBox

from core.security.vault import VaultRepository, VaultService
from core.security.vault.csv_importer import parse_csv_export
from ui.vault.history_dialog import PasswordHistoryDialog
from ui.vault.vault_controller import VaultController
from ui.vault.vault_panel import VaultPanel


@pytest.fixture
def vault(tmp_path):
    service = VaultService(VaultRepository(str(tmp_path / "vault.db")))
    service.unlock_with_key(b"k" * 32)
    yield service
    service.lock()


@pytest.mark.parametrize(
    "text",
    [
        "name,password\nAccount,  exact password  ",
        'name,password\nAccount,"  exact password  "\n',
        "\ufeffname,password\nAccount,  exact password  \n",
        (
            "name,login_uri,login_username,login_password\n"
            "Account,https://example.com,user,  exact password  \n"
        ),
    ],
)
def test_csv_preserves_password_whitespace(text):
    result = parse_csv_export(text)
    assert result.entries[0].password == "  exact password  "


def test_csv_rejects_extra_columns_with_useful_error():
    with pytest.raises(ValueError, match="CSV"):
        parse_csv_export(
            "name,password\nAccount,secret,unquoted-extra-column\n"
        )


def test_history_escape_scrubs_all_plaintext_references(vault, qapp):
    item = vault.add_secret("Account", "previous-secret")
    vault.update_secret(item, secret_text="current-secret")
    controller = VaultController(vault)
    dialog = PasswordHistoryDialog(vault.list_secrets()[0], controller)
    entry = dialog._entry_widgets[0]
    entry._toggle_reveal()
    dialog.reject()  # Esc goes through done(), without a closeEvent.
    assert entry._plaintext == ""
    assert "previous-secret" not in entry._data.values()
    assert entry._payload_label.text() != "previous-secret"
    dialog.deleteLater()


def test_edit_dialog_can_remove_expiry(vault, qapp, monkeypatch):
    item = vault.add_secret(
        "Account", "secret", expires_at="2030-12-31T23:59:59"
    )
    controller = VaultController(vault)
    panel = VaultPanel(controller)
    from ui.vault.secret_dialog import SecretDialog

    def accept_without_expiry(dialog):
        dialog._exp_check.setChecked(False)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(SecretDialog, "exec", accept_without_expiry)
    panel._prompt_edit_secret(item)
    assert vault.list_secrets()[0].expires_at is None
    panel.deleteLater()


def test_failed_manual_export_preserves_existing_backup(
    vault, qapp, tmp_path, monkeypatch
):
    from core.security.vault import recovery_archive

    vault.add_secret("Account", "secret")
    controller = VaultController(vault)
    target = tmp_path / "backup.vault"
    target.write_bytes(b"previous-backup")
    monkeypatch.setattr(
        recovery_archive.os,
        "replace",
        MagicMock(side_effect=OSError("disk full")),
    )
    with pytest.raises(OSError):
        controller.export_vault("BackupPassphrase2026!", str(target))
    assert target.read_bytes() == b"previous-backup"


def test_manual_export_is_private(vault, qapp, tmp_path):
    controller = VaultController(vault)
    target = tmp_path / "backup.vault"
    previous = os.umask(0o022)
    try:
        controller.export_vault("BackupPassphrase2026!", str(target))
    finally:
        os.umask(previous)
    assert target.stat().st_mode & 0o777 == 0o600


def test_recovery_retries_an_authorized_delete_after_write_failure(
    vault, tmp_path, monkeypatch
):
    from core.security.vault import recovery_archive
    from core.security.vault.recovery_archive import open_archive

    first = vault.add_secret("First", "first-secret")
    vault.add_secret("Second", "second-secret")
    folder = tmp_path / "backups"
    folder.mkdir()
    manager = vault.recovery
    manager.configure(directory=folder, password="BackupPassphrase2026!")
    original = recovery_archive.atomic_write

    def fail_after_delete(path, data):
        if vault.count() == 1 and path == manager.latest_path:
            raise OSError("disk full")
        return original(path, data)

    monkeypatch.setattr(recovery_archive, "atomic_write", fail_after_delete)
    assert vault.delete_secret(first)
    assert manager.error
    monkeypatch.setattr(recovery_archive, "atomic_write", original)
    # Retry must also work after an application restart.
    vault.reload_after_recovery()
    vault.unlock_with_key(b"k" * 32)
    manager = vault.recovery
    manager.tick()
    assert not manager.error
    assert not manager.config.get("pending_sync")
    assert [
        i["secret"]
        for i in open_archive(manager.latest_path, "BackupPassphrase2026!")[
            "items"
        ]
    ] == ["second-secret"]


def test_csv_import_deduplicates_and_publishes_changes_on_gui_thread(
    vault, qapp, monkeypatch
):
    from PyQt6.QtCore import QTimer
    from ui.vault.csv_import_dialog import CsvImportDialog

    controller = VaultController(vault)
    controller.touch()
    dialog = CsvImportDialog(controller)
    dialog._parse_result = parse_csv_export(
        "name,password\nAccount,secret\nAccount,secret\n"
    )
    monkeypatch.setattr(
        QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes
    )
    monkeypatch.setattr(QMessageBox, "information", lambda *a: None)
    main_thread = threading.get_ident()
    published, workers, blocked_closes = [], [], []
    controller.secrets_changed.connect(
        lambda: published.append(threading.get_ident())
    )
    original = vault.add_secret
    ready, release = threading.Event(), threading.Event()

    def add(*args, **kwargs):
        workers.append(threading.get_ident())
        assert not controller._idle_timer.isActive()
        ready.set()
        assert release.wait(3), "Import did not leave the GUI responsive"
        return original(*args, **kwargs)

    monkeypatch.setattr(vault, "add_secret", add)

    def heartbeat():
        if not ready.is_set() or release.is_set():
            return
        dialog.reject()
        dialog.close()
        blocked_closes.append(dialog._parse_result is not None)
        release.set()

    timer = QTimer()
    timer.timeout.connect(heartbeat)
    timer.start(10)
    try:
        dialog._on_import()
        assert vault.count() == 1
        assert published == [main_thread]
        assert workers and all(t != main_thread for t in workers)
        assert blocked_closes == [True]
        assert dialog.result() == QDialog.DialogCode.Accepted
        assert dialog._parse_result is None
        assert controller._idle_timer.isActive()
    finally:
        release.set()
        timer.stop()
        dialog.deleteLater()


def test_editor_scrubs_payload_when_vault_locks(vault, qapp, monkeypatch):
    vault.add_secret("Account", "visible-secret")
    controller = VaultController(vault)
    panel = VaultPanel(controller)
    from ui.vault.secret_dialog import SecretDialog

    def lock_while_editing(dialog):
        assert dialog.secret_input.toPlainText() == "visible-secret"
        controller.lock()
        assert dialog.secret_input.toPlainText() == ""
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(SecretDialog, "exec", lock_while_editing)
    panel._prompt_edit_secret(vault.list_secrets()[0].id)
    panel.deleteLater()


def test_retained_password_versions_are_protected_after_lock_and_restart(
    vault,
):
    from core.security.vault.csv_importer import CsvEntry

    old = CsvEntry(
        title="Account", username="user", password="previous-password"
    ).vault_secret_text
    item = vault.add_secret("Account", old, category="password")
    vault.update_secret(item, secret_text="current-password")
    for restarted in (False, True):
        if restarted:
            vault.reload_after_recovery()
            vault.unlock_with_key(b"k" * 32)
        vault.lock()
        assert vault.match_clipboard_secret("previous-password") is True
        assert vault.match_clipboard_secret(old) is True
        assert vault.match_clipboard_secret("user") is False
        vault.unlock_with_key(b"k" * 32)
    # Once a version is pruned from the Vault it no longer needs recognition.
    for index in range(3):
        vault.update_secret(item, secret_text=f"next-password-{index}")
    vault.lock()
    assert vault.match_clipboard_secret("previous-password") is False


def test_external_history_changes_require_verification_when_locked(vault):
    from core.security.vault.protected_records import ProtectedRecords

    item = vault.add_secret("Account", "current-password")
    key = vault._require_unlocked()
    vault.lock()
    ProtectedRecords(vault._repo).add_history(
        item, "imported-history-password", key
    )
    assert vault.match_clipboard_secret("imported-history-password") is None
    vault.unlock_with_key(b"k" * 32)
    vault.lock()
    assert vault.match_clipboard_secret("imported-history-password") is True


@pytest.mark.parametrize("changes", [{"title": "   "}, {"secret_text": ""}])
def test_service_rejects_edits_that_cannot_be_recovered(vault, changes):
    item = vault.add_secret("Account", "secret")
    with pytest.raises(ValueError, match="empty"):
        vault.update_secret(item, **changes)
    assert vault.get_secret(item) == "secret"


def test_history_reveal_masks_on_timer_without_losing_the_version(vault, qapp):
    item = vault.add_secret("Account", "previous-secret")
    vault.update_secret(item, secret_text="current-secret")
    controller = VaultController(vault)
    dialog = PasswordHistoryDialog(vault.list_secrets()[0], controller)
    entry = dialog._entry_widgets[0]
    entry._toggle_reveal()
    assert (
        entry._reveal_timer.isActive()
        and entry._reveal_timer.interval() == 15_000
    )
    entry._reveal_timer.timeout.emit()
    assert not entry._is_revealed
    assert entry._payload_label.text() != "previous-secret"
    entry._toggle_reveal()
    assert entry._payload_label.text() == "previous-secret"
    dialog.reject()
    assert not entry._reveal_timer.isActive()
    dialog.deleteLater()


@pytest.mark.parametrize(
    "error",
    [ValueError("Drive unavailable"), sqlite3.OperationalError("disk full")],
)
def test_history_revert_reports_write_failure(vault, qapp, monkeypatch, error):
    item = vault.add_secret("Account", "previous-secret")
    vault.update_secret(item, secret_text="current-secret")
    controller = VaultController(vault)
    dialog = PasswordHistoryDialog(vault.list_secrets()[0], controller)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes
    )
    warning = MagicMock()
    monkeypatch.setattr(QMessageBox, "warning", warning)
    monkeypatch.setattr(
        controller, "restore_secret_history", MagicMock(side_effect=error)
    )
    dialog._on_revert_entry(dialog._entry_widgets[0]._data["id"])
    warning.assert_called_once()
    assert vault.get_secret(item) == "current-secret"
    dialog.reject()
    dialog.deleteLater()


def test_manual_backup_rejects_missing_items_before_import(vault):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from core.security.vault.backup import (
        _derive_backup_key,
        import_vault_package,
    )

    password = "BackupPassphrase2026!"
    salt, nonce = os.urandom(16), os.urandom(12)
    header = b"DGBV\x02" + salt + nonce
    package = header + AESGCM(_derive_backup_key(password, salt)).encrypt(
        nonce, b'{"version":2}', header
    )
    with pytest.raises(ValueError, match="collection"):
        import_vault_package(vault, package, password)
    assert vault.count() == 0


def test_manual_backup_size_is_bounded_in_both_directions(
    vault, tmp_path, qapp, monkeypatch
):
    from core.security.vault import backup

    vault.add_secret("Account", "large-secret" * 100)
    monkeypatch.setattr(backup, "MAX_PACKAGE_BYTES", 128)
    with pytest.raises(ValueError, match="limit"):
        backup.export_vault_package(vault, "BackupPassphrase2026!")
    target = tmp_path / "oversized.vault"
    target.write_bytes(b"DGBV" + b"x" * 1024)
    controller = VaultController(vault)
    with pytest.raises(ValueError, match="limit"):
        controller.import_vault("BackupPassphrase2026!", str(target))


@pytest.mark.parametrize(
    "field,value",
    [
        ("retention", "10"),
        ("enabled", "false"),
        ("selected_ids", [{}]),
        ("last_scheduled", "yesterday"),
        ("last_scheduled", "2026-01-01"),
        ("last_success", "invalid"),
        ("last_count", "2"),
        ("pending_removed_ids", [{}]),
    ],
)
def test_damaged_recovery_fields_disable_backups_without_locking_the_vault(
    vault, tmp_path, field, value
):
    from core.security.vault.recovery import RecoveryError, load_config

    folder = tmp_path / "backups"
    folder.mkdir()
    manager = vault.recovery
    manager.configure(directory=folder, password="BackupPassphrase2026!")
    good_backup = manager.latest_path.read_bytes()
    cfg = dict(manager.config, **{field: value})
    manager.path.write_text(json.dumps(cfg))
    with pytest.raises(RecoveryError, match="damaged"):
        load_config(manager.path)
    vault.reload_after_recovery()
    vault.unlock_with_key(b"k" * 32)
    assert vault.is_unlocked and not vault.recovery.enabled
    assert vault.recovery.error
    assert manager.latest_path.read_bytes() == good_backup


@pytest.mark.parametrize("path", ["/api/items", "/api/sync"])
@pytest.mark.parametrize("availability", ["ready", "cold", "error"])
def test_api_and_sync_cannot_save_vault_values(
    vault, qapp, monkeypatch, path, availability
):
    from core import api_server
    from PyQt6.QtWidgets import QListWidget
    from ui.controllers.sync_controller import SyncController

    vault.add_secret("Account", "protected-secret")
    if availability == "cold":
        vault.reload_after_recovery()
    elif availability == "error":
        monkeypatch.setattr(
            vault,
            "match_clipboard_secret",
            MagicMock(side_effect=ValueError("Unavailable")),
        )
    sync_service = MagicMock()
    controller = SyncController(
        sync_service,
        QListWidget(),
        {},
        parent_window=SimpleNamespace(
            security_service=SimpleNamespace(is_locked=False, vault=vault)
        ),
    )
    controller.broadcast_text("protected-secret")
    sync_service.push_text.assert_not_called()
    saved = MagicMock()
    monkeypatch.setattr(api_server.storage, "add_item", saved)
    monkeypatch.setattr(
        api_server.storage,
        "get_trusted_peer",
        lambda _: {"shared_secret": "unused"},
    )
    monkeypatch.setattr(
        api_server, "decrypt_from_peer", lambda *a: "protected-secret"
    )
    handler = api_server.GhostAPIHandler.__new__(api_server.GhostAPIHandler)
    body = json.dumps(
        {"text": "protected-secret", "node_id": "peer", "payload": "encrypted"}
    ).encode()
    handler.path = path
    handler.headers = {"Content-Length": str(len(body))}
    handler.rfile = io.BytesIO(body)
    handler.server = SimpleNamespace(
        text_allowed=controller._public_text_allowed
    )
    handler._check_auth = lambda: True
    handler._send_response = MagicMock()
    handler.do_POST()
    assert handler._send_response.call_args.args[0] == 403
    saved.assert_not_called()


def test_api_masks_preexisting_vault_values(vault, monkeypatch):
    from core import api_server

    vault.add_secret("Account", "protected-secret")
    handler = api_server.GhostAPIHandler.__new__(api_server.GhostAPIHandler)
    handler.path = "/api/items"
    handler.server = SimpleNamespace(
        text_allowed=lambda text: vault.match_clipboard_secret(text) is False
    )
    handler._check_auth = lambda: True
    handler._send_response = MagicMock()
    monkeypatch.setattr(
        api_server.storage,
        "get_all_items",
        lambda **kw: [
            {"id": 1, "type": "text", "content": "protected-secret"},
            {"id": 2, "type": "text", "content": "ordinary note"},
        ],
    )
    handler.do_GET()
    code, items = handler._send_response.call_args.args
    assert code == 200
    assert items[0]["content"] == "[ENCRYPTED]"
    assert items[1]["content"] == "ordinary note"


def test_add_dialog_reports_disk_failure_without_crashing(
    vault, qapp, monkeypatch
):
    from ui.vault.secret_dialog import SecretDialog

    controller = VaultController(vault)
    panel = VaultPanel(controller)
    messages = []
    controller.status_message.connect(messages.append)
    monkeypatch.setattr(
        SecretDialog, "exec", lambda self: QDialog.DialogCode.Accepted
    )
    monkeypatch.setattr(
        vault._records,
        "add",
        MagicMock(side_effect=sqlite3.OperationalError("disk full")),
    )
    assert (
        panel._prompt_add_secret(
            prefill_title="Account", prefill_secret="secret"
        )
        is None
    )
    assert any("disk full" in message for message in messages)
    assert vault.count() == 0
    panel.deleteLater()
