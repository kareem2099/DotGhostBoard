"""
tests/test_authenticator_ui.py
──────────────────────────────
2FA in the Vault UI: cards, copying, the panel tab, the add dialog,
Spotlight, the tray submenu, and the screenshot portal handling.
"""

import io

import pytest
import qrcode
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QApplication, QMessageBox

from core.crypto import save_master_password
from core.security.totp import OtpAccount, code_for, format_code, to_otpauth
from core.security.vault import VaultRepository, VaultService, init_vault_db
from core.security.vault.authenticator import StoredOtp
from ui.vault.otp_card import OtpCard, avatar_colors, initials
from ui.vault.vault_controller import VaultController

GH = OtpAccount(b"0123456789", issuer="GitHub", account="kareem2099")
GOOGLE = OtpAccount(b"abcdefghij", issuer="Google", account="freerave")
HOT = OtpAccount(b"12345678901234567890", issuer="Bank", account="card", kind="hotp")


@pytest.fixture
def controller(tmp_path, monkeypatch, qapp):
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
    ctl = VaultController(vault_service=VaultService(VaultRepository(vault_db)))
    assert ctl.unlock("MasterPass123!")
    yield ctl
    ctl.lock(wipe_clipboard=False)


def clipboard_text() -> str:
    return QApplication.clipboard().text()


# ── Card ────────────────────────────────────────────────────────────────


def test_initials_and_colors_are_stable():
    assert initials("GitHub") == "G"
    assert initials("Bank of Egypt") == "BO"
    assert initials("(x)") == "X"
    assert initials("") == "2F"
    assert avatar_colors("GitHub") == avatar_colors("github")


def test_card_shows_code_ring_and_next_code_near_expiry(controller):
    item_id = controller.service.authenticator.add(GH)
    card = OtpCard(StoredOtp(item_id, GH), controller)
    card.tick(1_700_000_015)                 # 15 s left (1_700_000_010 % 30 == 0)
    assert card.code_btn.text() == format_code(code_for(GH, 1_700_000_015))
    assert card.next_label.text() == "" and card.code_btn.property("urgent") is False
    card.tick(1_700_000_037)                 # 3 s left
    assert card.next_label.text() == format_code(code_for(GH, 1_700_000_067))
    assert card.code_btn.property("urgent") is True
    assert card.ring.urgent and card.ring.toolTip() == "New code in 3 s"


def test_copy_code_skips_history_and_clears_when_code_expires(controller, monkeypatch):
    item_id = controller.service.authenticator.add(GH)
    starts, scheduled = [], []
    controller.secret_copy_starting.connect(lambda: starts.append(1))
    monkeypatch.setattr("ui.vault.vault_controller.seconds_left", lambda a: 12.2)
    monkeypatch.setattr(controller, "_schedule_clipboard_auto_clear",
                        lambda text, timeout_ms: scheduled.append(timeout_ms))
    assert controller.copy_otp_code(item_id)
    assert clipboard_text() == code_for(GH)
    assert starts == [1]                      # watcher told: don't capture this
    assert scheduled == [(13 + 30) * 1000]    # rest of this period + one more
    mime = QApplication.clipboard().mimeData()
    assert bytes(mime.data("x-kde-passwordManagerHint")) == b"secret"


def test_hotp_card_reveals_next_code_once(controller):
    item_id = controller.service.authenticator.add(HOT)
    card = OtpCard(StoredOtp(item_id, HOT), controller)
    assert "•" in card.code_btn.text() and not card.ring.isVisibleTo(card)
    card.copy_btn.click()
    assert card.code_btn.text() == "755 224" and clipboard_text() == "755224"
    card.code_btn.click()
    assert card.code_btn.text() == "287 082"
    assert controller.get_otp(item_id).counter == 2


def test_copy_when_locked_does_nothing(controller):
    item_id = controller.service.authenticator.add(GH)
    controller.lock(wipe_clipboard=False)
    QApplication.clipboard().setText("before")
    assert not controller.copy_otp_code(item_id)
    assert clipboard_text() == "before"
    assert controller.list_otp() == []


# ── Panel ───────────────────────────────────────────────────────────────


def test_panel_2fa_tab_cards_tip_and_empty_state(controller):
    from ui.vault.vault_panel import VaultPanel

    panel = VaultPanel(controller)
    panel.show_category("2fa")
    assert panel.add_btn.text() == "+ Add 2FA"
    assert panel._otp_cards() == []
    assert not panel._otp_timer.isActive()

    controller.service.authenticator.add(GOOGLE)
    controller.service.authenticator.add(GH)
    controller.service.add_secret("Email", "hunter2", category="password")
    panel.refresh_list()
    cards = panel._otp_cards()
    assert sorted(c.account.issuer for c in cards) == ["GitHub", "Google"]
    assert panel._otp_timer.isActive()
    panel.show_category("all")               # 2FA items still render as 2FA cards
    assert len(panel._otp_cards()) == 2 and panel.add_btn.text() == "+ Add Secret"
    controller.lock(wipe_clipboard=False)
    assert panel._otp_cards() == [] and not panel._otp_timer.isActive()


def test_panel_delete_asks_first(controller, monkeypatch):
    from ui.vault.vault_panel import VaultPanel

    item_id = controller.service.authenticator.add(GH)
    panel = VaultPanel(controller)
    answers = iter([QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes])
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: next(answers))
    panel._confirm_delete_otp(item_id)
    assert controller.get_otp(item_id) is not None
    panel._confirm_delete_otp(item_id)
    assert controller.get_otp(item_id) is None


def test_qr_dialog_shows_account_and_closes_itself(controller):
    from core.security import qr_scan
    from ui.vault.otp_add_dialog import OtpQrDialog

    dlg = OtpQrDialog(to_otpauth(GH), GH.title)
    image = dlg.qr_label.pixmap().toImage()
    assert qr_scan.decode_texts(image) == [to_otpauth(GH)]
    dlg._until = 0
    dlg._tick()
    assert dlg.result() == OtpQrDialog.DialogCode.Accepted
    assert dlg.qr_label.pixmap().isNull()


# ── Add dialog ──────────────────────────────────────────────────────────


def test_add_dialog_from_link_review_and_save(controller):
    from ui.vault.otp_add_dialog import PAGE_REVIEW, AddOtpDialog

    controller.service.authenticator.add(GH)
    migration = ("otpauth-migration://offline?data=CjEKCkhlbGxvId6tvu8SGEV4YW1wbGU"
                 "6YWxpY2VAZ29vZ2xlLmNvbRoHRXhhbXBsZTAC")
    dlg = AddOtpDialog(controller, prefill_text=migration)
    assert dlg.stack.currentIndex() == PAGE_REVIEW
    dlg.add_found([GH], "test")              # already saved: listed but not ticked
    assert dlg.review_list.count() == 2
    assert dlg.save_btn.text() == "Add 1 account"
    dlg._save()
    assert dlg.added_count == 1
    assert sorted(s.account.issuer for s in controller.list_otp()) == ["Example", "GitHub"]
    dlg.scrub()
    assert dlg.review_list.count() == 0


def test_add_dialog_manual_entry_validates(controller):
    from ui.vault.otp_add_dialog import PAGE_MANUAL, AddOtpDialog

    dlg = AddOtpDialog(controller)
    dlg.manual_btn.click()
    assert dlg.stack.currentIndex() == PAGE_MANUAL
    dlg.secret_edit.setText("not base32!")
    assert not dlg.save_btn.isEnabled() and "⚠" in dlg.preview_label.text()
    dlg.issuer_edit.setText("Discord")
    dlg.secret_edit.setText("jbsw y3dp ehpk 3pxp")
    assert dlg.save_btn.isEnabled() and "Current code" in dlg.preview_label.text()
    dlg.kind_combo.setCurrentIndex(1)
    assert dlg._adv_form.isRowVisible(dlg.counter_spin)
    assert not dlg._adv_form.isRowVisible(dlg.period_spin)
    dlg._save()
    (stored,) = controller.list_otp()
    assert (stored.account.issuer, stored.account.kind) == ("Discord", "hotp")


def test_add_dialog_paste_qr_image_and_bare_key(controller):
    from ui.vault.otp_add_dialog import PAGE_MANUAL, PAGE_REVIEW, AddOtpDialog

    buf = io.BytesIO()
    qrcode.make(to_otpauth(GOOGLE)).save(buf, format="PNG")
    QApplication.clipboard().setImage(QImage.fromData(buf.getvalue(), "PNG"))
    dlg = AddOtpDialog(controller)
    dlg._paste()
    assert dlg.stack.currentIndex() == PAGE_REVIEW and dlg._found == [GOOGLE]

    QApplication.clipboard().setText("JBSWY3DPEHPK3PXP")
    dlg2 = AddOtpDialog(controller)
    dlg2._paste()
    assert dlg2.stack.currentIndex() == PAGE_MANUAL
    assert dlg2.secret_edit.text() == "JBSWY3DPEHPK3PXP"

    QApplication.clipboard().setText("just words")
    dlg3 = AddOtpDialog(controller)
    dlg3._paste()
    assert "no QR image" in dlg3.status.text()


def test_add_dialog_imports_encrypted_export(controller, tmp_path, monkeypatch):
    from tests.test_otp_import import aegis_encrypted
    from ui.vault.otp_add_dialog import AddOtpDialog

    path = tmp_path / "aegis.json"
    path.write_bytes(aegis_encrypted("pw"))
    answers = iter([("wrong", True), ("pw", True)])
    monkeypatch.setattr("ui.vault.otp_add_dialog.QInputDialog.getText",
                        lambda *a, **k: next(answers))
    dlg = AddOtpDialog(controller)
    dlg.import_file(str(path))
    assert [a.issuer for a in dlg._found] == ["GitHub", "Bank", "Steam"]
    assert not dlg.wipe_file_btn.isVisibleTo(dlg)   # encrypted: no delete prompt


def test_add_dialog_offers_to_delete_plain_export(controller, tmp_path, monkeypatch):
    from ui.vault.otp_add_dialog import AddOtpDialog

    path = tmp_path / "export.txt"
    path.write_text(to_otpauth(GH) + "\n")
    dlg = AddOtpDialog(controller)
    dlg.import_file(str(path))
    assert dlg.wipe_file_btn.isVisibleTo(dlg)
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Yes)
    dlg._wipe_imported_file()
    assert not path.exists()


def test_add_dialog_scan_uses_captured_screens(controller):
    from tests.test_otp_import import qr_image
    from ui.vault.otp_add_dialog import AddOtpDialog

    dlg = AddOtpDialog(controller)
    pil = qr_image(to_otpauth(GH))
    buf = io.BytesIO()
    pil.save(buf, format="PNG")
    dlg._on_captured([QImage.fromData(buf.getvalue(), "PNG")])
    assert dlg._found == [GH]
    dlg._on_capture_failed("")
    assert "cancelled" in dlg.status.text()


# ── Screenshot portal ───────────────────────────────────────────────────


def test_portal_file_path():
    from ui.vault.screen_qr import portal_file_path

    assert portal_file_path("file:///home/u/Pictures/Screenshot%201.png") == \
        "/home/u/Pictures/Screenshot 1.png"
    for bad in ("", "https://x/y.png", "file://evil.host/x.png", "file:relative.png"):
        assert portal_file_path(bad) is None


def test_portal_result_reads_then_wipes_capture(tmp_path, qapp):
    from tests.test_otp_import import qr_image
    from ui.vault.screen_qr import ScreenQrCapture

    path = tmp_path / "Screenshot.png"
    qr_image(to_otpauth(GH)).save(path)
    cap = ScreenQrCapture()
    got, failed = [], []
    cap.captured.connect(got.append)
    cap.failed.connect(failed.append)
    cap.handle_portal_result(0, {"uri": path.as_uri()})
    assert len(got) == 1 and not got[0][0].isNull()
    assert not path.exists()                 # the capture held a 2FA secret
    cap.handle_portal_result(1, {})
    cap.handle_portal_result(2, {})
    cap.handle_portal_result(0, {"uri": "https://example.com/x.png"})
    assert failed == ["", "The desktop didn't share a screenshot.",
                      "The desktop didn't share a screenshot."]


# ── Spotlight and tray ──────────────────────────────────────────────────


def test_spotlight_lists_codes_and_copies(controller, monkeypatch):
    from ui.spotlight import SpotlightSearchDialog

    gh_id = controller.service.authenticator.add(GH)
    monkeypatch.setattr("core.storage.search_items", lambda q, limit: [])
    copied = []
    dlg = SpotlightSearchDialog()
    dlg.set_otp_source(controller.list_otp, copied.append)
    dlg._perform_search("git")
    row = dlg.results_list.item(0)
    assert row.text().startswith("🔐  GitHub (kareem2099)  ·  ")
    assert format_code(code_for(GH)) in row.text() or dlg._otp_timer.isActive()
    dlg._on_item_activated(row)
    assert copied == [gh_id]
    dlg._perform_search("")                  # no 2FA rows without a query
    assert all("🔐" not in dlg.results_list.item(i).text()
               for i in range(dlg.results_list.count()))


def test_tray_submenu_lists_accounts_and_opens_vault(controller):
    from ui.components.tray_manager import DashboardTrayManager

    gh_id = controller.service.authenticator.add(GH)
    tray = DashboardTrayManager()
    copied, opened = [], []
    tray.set_otp_source(lambda: controller.list_otp(), copied.append)
    tray.open_2fa_requested.connect(lambda: opened.append(1))
    from PyQt6.QtWidgets import QMenu

    tray._otp_menu = QMenu()
    tray._fill_otp_menu()
    actions = [a for a in tray._otp_menu.actions() if not a.isSeparator()]
    assert actions[0].text() == "📋  GitHub (kareem2099)"
    actions[0].trigger()
    actions[-1].trigger()
    assert copied == [gh_id] and opened == [1]
    controller.lock(wipe_clipboard=False)
    tray._fill_otp_menu()
    first = tray._otp_menu.actions()[0]
    assert not first.isEnabled() and "Unlock" in first.text()


def test_tray_menu_hides_2fa_while_app_locked(qapp):
    from ui.components.tray_manager import DashboardTrayManager

    tray = DashboardTrayManager()
    tray.set_otp_source(list, lambda i: None)
    tray.tray = type("T", (), {"setToolTip": lambda *a: None,
                               "setContextMenu": lambda *a: None})()
    tray.update_menu_and_tooltip(is_locked=True, is_monitoring_paused=False,
                                 has_password=True)
    assert tray._otp_menu is None
    tray.update_menu_and_tooltip(is_locked=False, is_monitoring_paused=False,
                                 has_password=True)
    assert tray._otp_menu is not None and tray._otp_menu.title() == "🔐 2FA codes"
    # filled right away (GNOME's AppIndicator never triggers aboutToShow)
    assert [a.text() for a in tray._otp_menu.actions() if not a.isSeparator()] == [
        "Unlock the Vault or add an account", "🔐  Open 2FA in the Vault"]


def test_tray_menu_follows_vault_changes(controller):
    from ui.components.tray_manager import DashboardTrayManager
    from ui.vault.authenticator_wiring import attach_authenticator

    tray = DashboardTrayManager()
    tray.tray = type("T", (), {"setToolTip": lambda *a: None,
                               "setContextMenu": lambda *a: None})()

    class FakeDashboard:
        vault_controller = controller
        vault_panel = object()
        tray_manager = tray
        spotlight_dialog = None

        def _is_locked(self):
            return False

        def _update_tray_menu_and_tooltip(self):
            tray.update_menu_and_tooltip(False, False, True)

    attach_authenticator(FakeDashboard())

    def names():
        return [a.text() for a in tray._otp_menu.actions() if a.text().startswith("📋")]

    assert names() == []
    controller.add_otp_accounts([GH])
    assert names() == ["📋  GitHub (kareem2099)"]
    controller.lock(wipe_clipboard=False)
    assert names() == []
    controller.unlock("MasterPass123!")
    assert names() == ["📋  GitHub (kareem2099)"]



# ── Keys saved as ordinary secrets ──────────────────────────────────────


def test_banner_and_review_dialog_convert(controller):
    from ui.vault.otp_add_dialog import ConvertKeysDialog
    from ui.vault.vault_panel import VaultPanel

    vercel = controller.service.add_secret("vercel 2fa", "JBSW Y3DP EHPK 3PXP")
    other = controller.service.add_secret("mastodon secret", "GEZDGNBVGY3TQOJQ")
    panel = VaultPanel(controller)
    panel.show_category("2fa")
    banner = panel.cards_layout.itemAt(0).widget()
    assert "2 saved secrets look like a 2FA key" in banner.findChild(
        type(panel.title_lbl)).text()

    dlg = ConvertKeysDialog(controller, controller.otp_candidates())
    (_c1, check1, name1, code1), (_c2, check2, _n2, _code2) = dlg._rows
    assert check1.isChecked() and not check2.isChecked()
    assert dlg.convert_btn.text() == "Convert 1" and "(" in code1.text()
    name1.setText("Vercel")
    dlg._convert()
    assert dlg.converted == 1 and controller.get_otp(vercel).issuer == "Vercel"
    assert [c.item_id for c in controller.otp_candidates()] == [other]
    assert len(panel._otp_cards()) == 1           # panel refreshed by the signal

    dlg2 = ConvertKeysDialog(controller, controller.otp_candidates())
    dlg2._rows[0][1].setChecked(True)
    dlg2._dismiss()
    assert controller.otp_candidates() == []
    assert controller.service.get_secret(other) == "GEZDGNBVGY3TQOJQ"  # untouched


def test_saving_a_key_offers_2fa(controller, monkeypatch):
    from ui.vault.vault_panel import VaultPanel

    panel = VaultPanel(controller)
    answers = iter([QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Cancel])
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: next(answers))
    item_id = panel._offer_otp_instead("vercel 2fa", "JBSWY3DPEHPK3PXP", "generic")
    assert controller.get_otp(item_id).issuer == "vercel"
    assert panel._offer_otp_instead("x 2fa", "GEZDGNBVGY3TQOJQ", "generic") is False
    assert panel._offer_otp_instead("y 2fa", "MFRGGZDFMZTWQ2LK", "token") is None
    # passwords and ordinary text are never asked about
    assert panel._offer_otp_instead("pw", "MFRGGZDFMZTWQ2LK", "password") is False
    assert panel._offer_otp_instead("note", "hello there", "note") is False


# ── Scan with webcam ──

def test_add_dialog_webcam_reads_link_and_finishes(controller):
    from ui.vault.otp_add_dialog import PAGE_REVIEW, AddOtpDialog

    dlg = AddOtpDialog(controller)
    message, finished = dlg.take_webcam_text(to_otpauth(GOOGLE))
    assert finished and message.startswith("✓")
    assert dlg.stack.currentIndex() == PAGE_REVIEW and dlg._found == [GOOGLE]


def test_add_dialog_webcam_waits_for_every_google_transfer_code(controller):
    from tests.test_totp import _migration
    from ui.vault.otp_add_dialog import AddOtpDialog

    first = _migration([{1: b"0123456789", 2: "GitHub:kareem2099", 3: "GitHub"}],
                       batch_size=2, batch_index=0)
    second = _migration([{1: b"abcdefghij", 2: "Google:freerave", 3: "Google"}],
                        batch_size=2, batch_index=1)
    dlg = AddOtpDialog(controller)
    message, finished = dlg.take_webcam_text(first)
    assert not finished and "1 of 2" in message
    message, finished = dlg.take_webcam_text(second)
    assert finished
    assert [a.issuer for a in dlg._found] == ["GitHub", "Google"]


def test_add_dialog_webcam_explains_wrong_codes(controller):
    from core.security import qr_bridge
    from ui.vault.otp_add_dialog import AddOtpDialog

    dlg = AddOtpDialog(controller)
    message, finished = dlg.take_webcam_text("https://example.com")
    assert not finished and "isn't a 2FA code" in message
    # A bare key is not accepted from the camera (no name to go with it).
    message, finished = dlg.take_webcam_text("JBSWY3DPEHPK3PXP")
    assert not finished and dlg._found == []
    message, finished = dlg.take_webcam_text(qr_bridge.PREFIX + ":1/3:abc")
    assert not finished and "Receive from phone" in message


def test_webcam_dialog_reads_each_qr_once_and_closes(controller, qapp):
    from PyQt6.QtTest import QTest
    from ui.vault.webcam_qr import CLOSE_DELAY_MS, WebcamQrDialog

    seen = []

    def on_text(text):
        seen.append(text)
        return "✓ Found it.", True

    buf = io.BytesIO()
    qrcode.make(to_otpauth(GH)).save(buf, format="PNG")
    image = QImage.fromData(buf.getvalue(), "PNG")
    dlg = WebcamQrDialog(on_text, use_camera=False)
    dlg.show()
    dlg.feed_image(image)
    dlg.feed_image(image)          # the same frame again is ignored
    assert seen == [to_otpauth(GH)] and dlg.status.text() == "✓ Found it."
    QTest.qWait(CLOSE_DELAY_MS + 200)
    assert not dlg.isVisible() and dlg.result() == dlg.DialogCode.Accepted
    assert dlg._seen == set()      # QR texts (secrets) are not kept


def test_webcam_dialog_keeps_scanning_until_finished(qapp):
    from ui.vault.webcam_qr import WebcamQrDialog

    replies = iter([("Show the next one.", False), ("✓ Done.", True)])
    dlg = WebcamQrDialog(lambda text: next(replies), use_camera=False)
    dlg.feed_text("otpauth-migration://offline?data=a")
    assert not dlg.finished_scan and dlg.status.text() == "Show the next one."
    dlg.feed_text("otpauth-migration://offline?data=b")
    assert dlg.finished_scan
    dlg.feed_text("otpauth-migration://offline?data=c")   # ignored after finishing
    assert dlg.status.text() == "✓ Done."


def test_add_dialog_webcam_button_opens_camera_dialog(controller):
    from ui.vault.otp_add_dialog import AddOtpDialog

    opened = []

    class FakeDialog:
        def __init__(self, on_text, parent):
            opened.append((on_text, parent))

        def exec(self):
            return 0

    dlg = AddOtpDialog(controller)
    dlg._start_webcam(dialog_cls=FakeDialog)
    assert opened and opened[0][1] is dlg
    assert opened[0][0] == dlg.take_webcam_text


def test_add_dialog_webcam_button_click_opens_dialog(controller, monkeypatch):
    import ui.vault.webcam_qr as webcam_qr
    from ui.vault.otp_add_dialog import AddOtpDialog

    opened = []

    class FakeDialog:
        def __init__(self, on_text, parent):
            opened.append(parent)

        def exec(self):
            return 0

    monkeypatch.setattr(webcam_qr, "WebcamQrDialog", FakeDialog)
    dlg = AddOtpDialog(controller)
    dlg.webcam_btn.click()          # the real signal, which passes checked=False
    assert opened == [dlg]


class _FakeCamera:
    def __init__(self):
        self.stopped = 0

    def stop(self):
        self.stopped += 1

    def deleteLater(self):
        pass


def test_webcam_dialog_never_stops_camera_inside_frame_callback(qapp):
    # Qt's V4L2 backend keeps using the frame buffer after the callback
    # returns; stopping the camera there crashed the app on the first QR.
    from ui.vault.webcam_qr import WebcamQrDialog

    dlg = WebcamQrDialog(lambda text: ("✓", True), use_camera=False)
    camera = dlg._camera = _FakeCamera()
    dlg.feed_text("otpauth://totp/A:b?secret=JBSWY3DPEHPK3PXP")
    assert dlg.finished_scan and camera.stopped == 0
    qapp.processEvents()
    assert camera.stopped == 1 and dlg._camera is None
