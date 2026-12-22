"""
tests/test_qr_bridge.py
───────────────────────
The QR bridge to and from DotGhostBoard for Android (docs/mobile/qr-bridge.md).
tests/vectors/bridge_v1.json is shared with the Android app's tests.
"""

import json
from pathlib import Path

import pytest

from core.crypto import save_master_password
from core.security import qr_bridge
from core.security.qr_bridge import BridgeError, BridgeItem, Receiver, WrongCode
from core.security.totp import OtpAccount, parse_otpauth, to_otpauth
from core.security.vault import VaultRepository, VaultService, init_vault_db

VECTORS = json.loads((Path(__file__).parent / "vectors" / "bridge_v1.json").read_text())
GH = OtpAccount(b"0123456789", issuer="GitHub", account="kareem2099")


def _items(case):
    return [BridgeItem.from_json(item) for item in case["items"]]


# ── Format ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("name", ["transfer", "multipart"])
def test_vectors_open_in_any_order(name):
    case = VECTORS[name]
    receiver = Receiver()
    for part in reversed(case["parts"]):
        assert receiver.add(part)
    assert not receiver.add(case["parts"][0])
    assert receiver.complete
    assert receiver.open(case["code"].lower(), now=case["now"]) == _items(case)


def test_seal_matches_the_vector_byte_for_byte():
    case = VECTORS["transfer"]
    blob = qr_bridge.seal(bytes.fromhex(case["plain_hex"]), case["code"], case["id"],
                          salt=bytes.fromhex(case["salt_hex"]),
                          nonce=bytes.fromhex(case["nonce_hex"]))
    assert blob.hex() == case["blob_hex"]
    assert qr_bridge.split(blob, case["id"]) == case["parts"]


def test_small_parts_from_the_phone_open_too():
    case = VECTORS["multipart"]
    blob = bytes.fromhex(case["blob_hex"])
    parts = qr_bridge.split(blob, case["id"], chunk_bytes=280)
    assert len(parts) == 5
    receiver = Receiver()
    for part in parts:
        receiver.add(part)
    assert receiver.open(case["code"], now=case["now"]) == _items(case)
    with pytest.raises(ValueError):
        qr_bridge.split(blob, case["id"], chunk_bytes=601)


def test_wrong_codes_bad_codes_and_bad_parts():
    case = VECTORS["transfer"]
    receiver = Receiver()
    for part in case["parts"]:
        receiver.add(part)
    for code in VECTORS["wrong_codes"]:
        with pytest.raises(WrongCode):
            receiver.open(code, now=case["now"])
    for code in VECTORS["invalid_codes"]:
        with pytest.raises(WrongCode):
            qr_bridge.normalize_code(code)
    for part in VECTORS["invalid_parts"]:
        with pytest.raises(BridgeError):
            Receiver().add(part)
    with pytest.raises(BridgeError):
        receiver.add("DGBQ1:ffffffff:1/1:AAAA")


def test_round_trip_and_expiry():
    items = [BridgeItem("GitHub (kareem2099)", "2fa", to_otpauth(GH))]
    out = qr_bridge.build_transfer(items, now=1_000_000)
    assert len(out.code) == 10 and out.count == 1
    assert all(out.code not in part for part in out.parts)
    receiver = Receiver()
    for part in out.parts:
        receiver.add(part)
    assert receiver.open(qr_bridge.format_code(out.code), now=1_000_100) == items
    with pytest.raises(BridgeError):
        receiver.open(out.code, now=1_000_000 + 11 * 60)
    with pytest.raises(BridgeError):
        receiver.open(out.code, now=1_000_000 - 3 * 60)


# ── Vault ───────────────────────────────────────────────────────────────


@pytest.fixture
def vault(tmp_path, monkeypatch):
    import core.security.vault.database as vdb
    from core import crypto, storage

    vault_db = str(tmp_path / "vault.db")
    monkeypatch.setattr(crypto, "_CFG_DIR", str(tmp_path))
    monkeypatch.setattr(crypto, "_SALT_FILE", str(tmp_path / "eclipse.salt"))
    monkeypatch.setattr(crypto, "_VERIFY_FILE", str(tmp_path / "eclipse.verify"))
    monkeypatch.setattr(vdb, "VAULT_DB_PATH", vault_db)
    monkeypatch.setattr(storage, "DB_PATH", str(tmp_path / "ghost.db"))
    storage.init_db()
    init_vault_db(vault_db)
    save_master_password("MasterPass123!")
    service = VaultService(VaultRepository(vault_db))
    assert service.unlock("MasterPass123!")
    yield service
    service.lock()


@pytest.fixture
def controller(vault, qapp):
    from ui.vault.vault_controller import VaultController

    ctl = VaultController(vault_service=vault)
    yield ctl
    ctl.lock(wipe_clipboard=False)


def test_controller_sends_2fa_only_and_merges_without_duplicates(controller):
    controller.add_otp_accounts([GH])
    controller.add_secret("GitHub", "hunter2", "password")
    out = controller.bridge_transfer()
    receiver = Receiver()
    for part in out.parts:
        receiver.add(part)
    sent = receiver.open(out.code)
    assert [item.category for item in sent] == ["2fa"]
    assert parse_otpauth(sent[0].secret) == GH

    steam = BridgeItem("Steam (gamer)", "2fa",
                       "otpauth://totp/Steam:gamer?secret=ON2XAZLSMR2XAZLSONSWG4TFOQ"
                       "&issuer=Steam&digits=5&encoder=steam")
    result = controller.import_bridge_items(sent + [steam])
    assert result["imported_count"] == 1
    assert result["skipped_count"] == 1
    assert sorted(s.title for s in controller.list_otp()) == ["GitHub (kareem2099)", "Steam (gamer)"]


def test_send_to_phone_needs_the_password(controller, qapp):
    from ui.vault.qr_bridge_dialogs import send_to_phone

    controller.add_otp_accounts([GH])
    shown = []

    class FakeDialog:
        def __init__(self, outgoing, parent):
            shown.append(outgoing)

        def reject(self):
            pass

        def exec(self):
            return 0

        def deleteLater(self):
            pass

    assert send_to_phone(None, controller, confirm=lambda: False, dialog_cls=FakeDialog) is False
    assert shown == []
    assert send_to_phone(None, controller, confirm=lambda: True, dialog_cls=FakeDialog) is True
    assert len(shown) == 1 and shown[0].count == 1


def test_send_dialog_shows_the_code_then_cycles_parts(qapp):
    from ui.vault.qr_bridge_dialogs import SendToPhoneDialog

    case = VECTORS["multipart"]
    out = qr_bridge.Outgoing(code=case["code"].replace("-", ""), parts=case["parts"], count=24)
    dlg = SendToPhoneDialog(out)
    assert dlg.pages.currentIndex() == 0
    assert dlg.code_label.text() == case["code"]
    dlg.show_btn.click()
    assert dlg.pages.currentIndex() == 1
    assert dlg.part_label.text() == "Part 1 of 3"
    assert not dlg.qr_label.pixmap().isNull()
    dlg.next_btn.click()
    assert dlg.part_label.text() == "Part 2 of 3"
    dlg.prev_btn.click()
    dlg.prev_btn.click()
    assert dlg.part_label.text() == "Part 3 of 3"
    dlg.pause_btn.click()
    assert not dlg._advance.isActive()
    dlg.accept()
    assert dlg.code_label.text() == ""
    dlg.deleteLater()


def test_receive_dialog_collects_parts_and_opens_with_the_code(qapp):
    from ui.vault.qr_bridge_dialogs import ReceiveFromPhoneDialog

    received = []

    class FakeController:
        def import_bridge_items(self, items):
            received.extend(items)
            return {"imported_count": len(items), "skipped_count": 0}

    case = VECTORS["multipart"]
    dlg = ReceiveFromPhoneDialog(FakeController(), use_camera=False)
    dlg.feed_text("otpauth://totp/x?secret=GEZDGNBVGE")
    assert "isn't from DotGhostBoard" in dlg.status.text()
    dlg.feed_text(case["parts"][1])
    assert "1 of 3" in dlg.status.text()
    for part in case["parts"]:
        dlg.feed_text(part)
    assert dlg.receiver.complete
    assert not dlg.receive_btn.isEnabled()

    # The vector is older than ten minutes, so it opens as expired.
    dlg.code_edit.setText(case["code"])
    assert dlg.receive_btn.isEnabled()
    dlg._open()
    assert "expired" in dlg.error.text()
    assert received == []

    # A fresh transfer opens, and a wrong code first just asks again.
    out = qr_bridge.build_transfer(_items(case))
    dlg._restart()
    for part in out.parts:
        dlg.feed_text(part)
    dlg.code_edit.setText("ABCDE-23456" if out.code != "ABCDE23456" else "ABCDE-23457")
    dlg._open()
    assert "Wrong transfer code" in dlg.error.text()
    assert dlg.receiver.complete
    dlg.code_edit.setText(out.code)
    dlg._open()
    assert received == _items(case)
    assert dlg.result_counts == {"imported_count": 24, "skipped_count": 0}
    assert not dlg.receiver.complete
    dlg.deleteLater()


def test_receive_dialog_reads_qr_codes_from_an_image(qapp):
    pytest.importorskip("zxingcpp")
    from ui.vault.qr_bridge_dialogs import ReceiveFromPhoneDialog, qr_pixmap

    dlg = ReceiveFromPhoneDialog(object(), use_camera=False)
    part = VECTORS["transfer"]["parts"][0]
    dlg.feed_image(qr_pixmap(part).toImage())
    assert dlg.receiver.complete
    dlg.deleteLater()


def test_receive_dialog_never_stops_camera_inside_frame_callback(qapp):
    # Stopping the camera inside its frame callback crashed Qt's V4L2 backend.
    from core.security import qr_bridge
    from ui.vault.qr_bridge_dialogs import ReceiveFromPhoneDialog

    class FakeCamera:
        stopped = 0

        def stop(self):
            FakeCamera.stopped += 1

        def deleteLater(self):
            pass

    out = qr_bridge.build_transfer([qr_bridge.BridgeItem("A", "2fa", "x")])
    dlg = ReceiveFromPhoneDialog(object(), use_camera=False)
    dlg._camera = FakeCamera()
    for part in out.parts:
        dlg.feed_text(part)
    assert dlg.receiver.complete and FakeCamera.stopped == 0
    qapp.processEvents()
    assert FakeCamera.stopped == 1 and dlg._camera is None
