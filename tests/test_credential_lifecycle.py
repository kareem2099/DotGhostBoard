"""Crash consistency, complete-profile recovery and ephemeral key handoff."""
import io
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from core import crypto, storage
from core.clipboard.events import ClipboardEvent
from core.security import credential_transaction as tx
from core.security.vault import database, media_jobs, VaultUnlockError
from core.security.vault.recovery_restore import needs_recovery
from core.services import SecurityService

OLD = "Original-Password-2026"
NEW = "Replacement-Password-2026"
PRIVATE = "Separate-Vault-Password"
CLIP = "sensitive clipboard sample"


@pytest.fixture
def profile(tmp_path, monkeypatch):
    for key, name in (("_CFG_DIR", "."), ("_VERIFY_FILE", "eclipse.verify"),
                      ("_SALT_FILE", "eclipse.salt")):
        monkeypatch.setattr(crypto, key, str(tmp_path / name))
    monkeypatch.setattr(storage, "DB_PATH", str(tmp_path / "ghost.db"))
    monkeypatch.setattr(database, "VAULT_DB_PATH", str(tmp_path / "vault.db"))
    monkeypatch.setenv("DOTGHOST_HOME", str(tmp_path))
    storage.init_db()
    service = SecurityService()
    service.setup_master_password(OLD)
    uid = storage.add_item("text", CLIP)
    assert service.encrypt_clip(uid)
    service.vault.media.prepare(service.vault._require_unlocked())
    return service, uid


def crash(operation, step):
    script = Path(__file__).parent / "fixtures" / "credential_crash.py"
    result = subprocess.run([sys.executable, str(script), operation, step],
                            capture_output=True, timeout=30)
    assert result.returncode == 73, result.stderr.decode()


def add_media(service):
    data = os.urandom(1024 * 1024 + 197)
    service.vault.media.add(io.BytesIO(data), len(data),
                            {"kind": "video", "name": "private.mp4"})
    return data


@pytest.mark.parametrize("step", ["journal", "rows", "wrapped", "inbox",
                                  "verifier", "committed", "undo"])
def test_rotation_after_abrupt_process_exit(profile, step):
    service, uid = profile
    secret = service.vault.add_secret("login", "old value")
    service.vault.update_secret(secret, secret_text="current value")
    media = add_media(service)
    service.capture_inbox.append(ClipboardEvent("text", "cold capture"))
    service.lock()
    crash("rotate", step)
    fresh = SecurityService()
    assert not tx.journal().exists()
    assert not needs_recovery()
    committed = step == "committed"
    assert not fresh.unlock(OLD if committed else NEW)
    assert fresh.unlock(NEW if committed else OLD)
    assert fresh.decrypt_clip_for_view(uid) == CLIP
    assert fresh.vault.get_secret(secret) == "current value"
    history = fresh.vault.get_secret_history(secret)
    assert history[0]["plaintext"] == "old value"
    store = fresh.vault.media
    entry, = store.entries(fresh.vault.media_private())
    store.verify(*entry)
    out = store.path.parent / "restored.mp4"
    store.save_copy(entry, out, lambda: None)
    assert out.read_bytes() == media
    result = []
    assert fresh.capture_inbox.replay(
        fresh.active_key, lambda e: result.append(e.content) or True) == 1
    assert result == ["cold capture"]
    tx.recover()
    assert fresh.decrypt_clip_for_view(uid) == CLIP


@pytest.mark.parametrize("step", ["journal", "inbox", "vault",
                                  "recovery_config", "verifier", "rows",
                                  "committed"])
def test_removal_after_abrupt_process_exit(profile, step):
    service, uid = profile
    before = storage.get_item_by_id(uid)["content"]
    service.lock()
    crash("remove", step)
    committed = step == "committed"
    # Even before recovery exposes the profile, SQLite has one complete state.
    row = storage.get_item_by_id(uid)
    assert row["is_secret"] == int(not committed)
    assert row["content"] == (CLIP if committed else before)
    fresh = SecurityService()
    assert not tx.journal().exists()
    assert not needs_recovery()
    assert fresh.has_master_password() != committed
    if committed:
        assert not fresh.capture_inbox.available
        fresh.setup_master_password(NEW)
    else:
        assert fresh.unlock(OLD)
        assert fresh.capture_inbox.available
        assert fresh.decrypt_clip_for_view(uid) == CLIP
    fresh.vault.media.prepare(fresh.vault._require_unlocked())


@pytest.mark.parametrize("component",
                         ["verifier", "salt", "both", "truncated"])
def test_damaged_credentials_enter_recovery(profile, component):
    service, _ = profile
    service.lock()
    if component in ("verifier", "both"):
        Path(crypto._VERIFY_FILE).unlink()
    if component in ("salt", "both"):
        Path(crypto._SALT_FILE).unlink()
    if component == "truncated":
        Path(crypto._VERIFY_FILE).write_bytes(b"x")
    assert needs_recovery()
    assert not service.verify_master_password(OLD)
    assert service.is_locked


@pytest.mark.parametrize("content", ["media", "pending"])
def test_media_only_profile_never_mints_replacement_key(profile, content):
    service, _ = profile
    if content == "media":
        add_media(service)
    else:
        pending = media_jobs.folder(service.vault.media)
        pending.mkdir()
        (pending / ("a" * 32)).touch()
    assert not service.vault.count()
    repo = service.vault._repo
    repo.delete_metadata("wrapped_dek")
    repo.delete_metadata("credential_config")
    service.lock()
    assert needs_recovery()
    with pytest.raises(VaultUnlockError):
        service.unlock(OLD)
    assert repo.get_metadata("wrapped_dek") is None


def test_concurrent_media_write_blocks_password_removal(profile):
    service, uid = profile
    entered, release = Event(), Event()

    def progress(_):
        entered.set()
        assert release.wait(10)

    with ThreadPoolExecutor(2) as pool:
        save = pool.submit(service.vault.media.add, io.BytesIO(b"image"), 5,
                           {"kind": "image"}, progress)
        assert entered.wait(10)
        remove = pool.submit(service.remove_master_password, OLD)
        release.set()
        assert save.result(timeout=10)
        assert not remove.result(timeout=10)[0]
    assert storage.get_item_by_id(uid)["is_secret"]
    assert service.decrypt_clip_for_view(uid) == CLIP


def test_lock_screen_transfers_key_once(profile, qapp):
    from ui.lock_screen import LockScreen
    dialog = LockScreen()
    dialog.pw_input.setText(OLD)
    dialog._on_submit()
    assert dialog.get_key() == crypto.derive_key(OLD)
    assert dialog.get_key() is None


@pytest.mark.parametrize("operation", ["rotate", "remove"])
def test_io_failure_rolls_back_and_retry_succeeds(
        profile, monkeypatch, operation):
    service, uid = profile
    key_file = service.capture_inbox.key_path
    original_key = key_file.read_bytes()
    original = storage.get_item_by_id(uid)["content"]
    with monkeypatch.context() as patch:
        def unavailable(*args, **kwargs):
            raise OSError("simulated full disk")
        if operation == "rotate":
            patch.setattr(crypto, "save_master_password", unavailable)
            ok, _ = service.change_master_password(OLD, NEW)
        else:
            patch.setattr(storage, "rewrite_secret_items", unavailable)
            ok, _, _ = service.remove_master_password(OLD)
        assert not ok
    assert not tx.journal().exists()
    assert crypto.verify_password(OLD)
    assert original == storage.get_item_by_id(uid)["content"]
    assert service.decrypt_clip_for_view(uid) == CLIP
    assert key_file.read_bytes() == original_key
    assert service.change_master_password(OLD, NEW)[0]
    service.lock()
    assert service.unlock(NEW)
    ok, count, _ = service.remove_master_password(NEW)
    assert ok and count == 1


def test_corrupt_undo_is_preserved_and_blocks_open(profile):
    service, uid = profile
    service.lock()
    crash("remove", "verifier")
    packet = tx.journal().read_text()
    tx.journal().write_text(packet.replace("sha256", "damaged"))
    with pytest.raises((ValueError, KeyError)):
        SecurityService()
    assert tx.journal().exists()
    assert storage.get_item_by_id(uid)["is_secret"] == 1
    tx.journal().write_text(packet)
    assert SecurityService().unlock(OLD)


def test_independent_vault_survives_interrupted_rotation(profile):
    service, uid = profile
    service.vault.configure_password(OLD, PRIVATE)
    add_media(service)
    service.lock()
    crash("rotate", "verifier")
    fresh = SecurityService()
    assert fresh.unlock(OLD) and fresh.decrypt_clip_for_view(uid) == CLIP
    assert not fresh.vault.is_unlocked
    assert fresh.change_master_password(OLD, NEW)[0]
    fresh.lock()
    assert fresh.unlock(NEW)
    assert not fresh.vault.unlock(NEW)
    assert fresh.vault.unlock(PRIVATE)
    entry, = fresh.vault.media.entries(fresh.vault.media_private())
    fresh.vault.media.verify(*entry)


def test_queued_screenshot_preserves_password(profile):
    from core.security.profile_access import capture_lease

    service, uid = profile
    with capture_lease():
        assert not service.remove_master_password(OLD)[0]
        assert not service.change_master_password(OLD, NEW)[0]
    assert service.decrypt_clip_for_view(uid) == CLIP
    assert service.change_master_password(OLD, NEW)[0]


@pytest.mark.parametrize("only", ["eclipse", "media", "inbox", "vault"])
def test_startup_detects_remaining_encrypted_store(profile, only):
    service, uid = profile
    if only == "media":
        add_media(service)
    elif only == "inbox":
        service.capture_inbox.append(ClipboardEvent("text", CLIP))
    elif only == "vault":
        service.vault.add_secret("entry", "value")
    if only != "eclipse":
        storage.delete_item(uid, force=True)
    if only != "vault":
        service.vault._repo.delete_metadata("wrapped_dek")
        service.vault._repo.delete_metadata("credential_config")
    service.lock()
    Path(crypto._VERIFY_FILE).unlink()
    Path(crypto._SALT_FILE).unlink()
    service.capture_inbox.key_path.unlink()
    assert needs_recovery()
    assert not Path(crypto._VERIFY_FILE).exists()


def test_unprotected_new_profile_starts_normally(profile):
    service, _ = profile
    assert service.remove_master_password(OLD)[0]
    assert not needs_recovery()
    assert not SecurityService().is_locked
