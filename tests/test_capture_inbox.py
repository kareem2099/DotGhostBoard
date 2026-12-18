"""
Durability and confidentiality for capture before the first password entry.
"""

import sqlite3

import pytest
from PyQt6.QtGui import QImage, QColor
from core import crypto
from core.clipboard.events import ClipboardEvent
from core.security.capture_inbox import CaptureInbox, CaptureInboxError


@pytest.fixture
def inbox(tmp_path):
    inbox = CaptureInbox(tmp_path / "sealed")
    inbox.prepare(b"A" * 32)
    return inbox


def test_cold_writer_needs_no_decryption_key_and_survives_restart(inbox):
    text = "محتوى مهم قبل أول دخول " * 1000
    fresh = CaptureInbox(inbox.directory)
    assert fresh.available
    fresh.append(
        ClipboardEvent("text", text, source_app="editor", timestamp=1234)
    )
    assert fresh.count() == 1
    for path in inbox.directory.iterdir():
        raw = path.read_bytes()
        assert text.encode() not in raw and b"A" * 32 not in raw
    assert oct(inbox.db_path.stat().st_mode & 0o777) == "0o600"
    events = []
    assert (
        CaptureInbox(inbox.directory).replay(
            b"A" * 32, lambda e: events.append(e) or True
        )
        == 1
    )
    assert events[0].content == text and events[0].timestamp == 1234
    assert events[0].source_app == "editor"
    assert not inbox.count()


def test_wrong_password_and_failed_consumer_preserve_pending_capture(inbox):
    inbox.append(ClipboardEvent("text", "keep until actually saved"))
    with pytest.raises(ValueError):
        inbox.replay(b"B" * 32, lambda _: True)
    assert inbox.count() == 1
    assert inbox.replay(b"A" * 32, lambda _: False) == 0
    assert inbox.count() == 1

    def fail(_):
        raise OSError("disk full")

    with pytest.raises(OSError):
        inbox.replay(b"A" * 32, fail)
    assert inbox.count() == 1


@pytest.mark.parametrize("tamper", ["packet", "record_id", "key_id"])
def test_corrupt_capture_preserved_without_blocking_later_records(
    inbox, tamper
):
    inbox.append(ClipboardEvent("text", "damaged"))
    inbox.append(ClipboardEvent("text", "valid"))
    with sqlite3.connect(inbox.db_path) as conn:
        column = {"packet": "packet", "record_id": "id", "key_id": "key_id"}[
            tamper
        ]
        value = b"damaged packet" if column == "packet" else "different"
        conn.execute(f"UPDATE captures SET {column}=? WHERE seq=1", (value,))
    events = []
    assert (
        inbox.replay(b"A" * 32, lambda e: events.append(e.content) or True)
        == 1
    )
    assert events == ["valid"] and inbox.count() == 1
    assert "preserved" in inbox.error


def test_image_is_sealed_in_memory_without_plaintext_file(inbox, qapp):
    image = QImage(20, 30, QImage.Format.Format_RGB32)
    image.fill(QColor("red"))
    inbox.append(ClipboardEvent("image", image))
    assert sorted(p.name for p in inbox.directory.iterdir()) == [
        "capture-inbox-key.json",
        "capture-inbox.db",
    ]
    events = []
    inbox.replay(b"A" * 32, lambda e: events.append(e) or True)
    assert events[0].content == image


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_damaged_key_is_never_replaced_when_captures_exist(inbox, damage):
    inbox.append(ClipboardEvent("text", "unrecoverable without original key"))
    if damage == "missing":
        inbox.key_path.unlink()
    else:
        inbox.key_path.write_text("damaged original")
    assert not inbox.available
    with pytest.raises(CaptureInboxError):
        inbox.prepare(b"A" * 32)
    assert inbox.count() == 1
    if damage == "corrupt":
        assert inbox.key_path.read_text() == "damaged original"


@pytest.mark.parametrize("rollback", [False, True])
def test_password_rotation_keeps_pending_captures_readable(
    mock_dashboard, monkeypatch, rollback
):
    service = mock_dashboard.security_service
    old, new = "OriginalDashboard2026!", "NewDashboard2027!"
    service.setup_master_password(old)
    service.capture_inbox.append(
        ClipboardEvent("text", "pending across password rotation")
    )
    if rollback:

        def fail(_):
            raise OSError("verifier write failed")

        monkeypatch.setattr(crypto, "save_master_password", fail)
    ok, message = service.change_master_password(old, new)
    assert ok is not rollback, message
    expected = old if rollback else new
    events = []
    assert crypto.verify_password(expected)
    assert (
        service.capture_inbox.replay(
            crypto.derive_key(expected), lambda e: events.append(e) or True
        )
        == 1
    )
    assert events[0].content == "pending across password rotation"


def test_password_removal_refuses_pending_data_and_clears_empty_key(
    mock_dashboard,
):
    service = mock_dashboard.security_service
    password = "OriginalDashboard2026!"
    service.setup_master_password(password)
    service.capture_inbox.append(ClipboardEvent("text", "pending"))
    ok, _, message = service.remove_master_password(password)
    assert not ok and "pending" in message
    service.capture_inbox.replay(service.active_key, lambda _: True)
    ok, _, message = service.remove_master_password(password)
    assert ok, message
    assert not service.capture_inbox.key_path.exists()
