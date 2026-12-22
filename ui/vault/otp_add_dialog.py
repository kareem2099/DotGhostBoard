"""
ui/vault/otp_add_dialog.py
──────────────────────────
Add 2FA accounts to The Vault, rename them, and show one as a QR code to
move it to a phone.

Ways in: scan a QR code on screen, paste (image or link) from the clipboard,
open an image or another app's export, or type the key. Every way ends on a
review list; nothing is saved until the user presses Add.
"""

from __future__ import annotations

import io
import os
import time
from dataclasses import replace

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QImage, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core.security import qr_scan
from core.security.otp_import import PasswordRequired, WrongPassword, parse_export
from core.security.totp import (
    STEAM,
    STEAM_DIGITS,
    OtpAccount,
    OtpError,
    code_for,
    decode_secret,
    format_code,
    looks_like_otpauth,
    parse_migration,
    parse_otpauth,
)

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")
SCAN_DELAY_S = 3
PAGE_START, PAGE_MANUAL, PAGE_REVIEW = 0, 1, 2


def describe(account: OtpAccount) -> str:
    if account.is_steam:
        return f"{account.title}  ·  Steam Guard, 5 characters"
    kind = (f"counter {account.counter}" if account.kind == "hotp"
            else f"every {account.period} s")
    extra = "" if account.algorithm == "SHA1" else f", {account.algorithm}"
    return f"{account.title}  ·  {account.digits} digits, {kind}{extra}"


class AddOtpDialog(QDialog):
    """Collect accounts from one or more sources, review, then save."""

    def __init__(self, controller, prefill_text: str = "", parent=None):
        super().__init__(parent)
        self._controller = controller
        self._found: list[OtpAccount] = []
        self._batches_seen: set[int] = set()
        self._batch_size = 1
        self._capture = None
        self._countdown = 0
        self._imported_file: str | None = None
        self.added_count = 0
        self.setWindowTitle("Add 2FA account")
        self.setMinimumWidth(480)
        self._build_ui()
        if prefill_text:
            self._take_text(prefill_text)

    # ── Layout ──

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(10)

        sources = QGridLayout()
        sources.setSpacing(8)
        self.scan_btn = QPushButton("📷  Scan QR on screen")
        self.scan_btn.setToolTip(
            "Switch to the window with the QR code; the capture starts in "
            f"{SCAN_DELAY_S} seconds")
        self.paste_btn = QPushButton("📋  Paste QR or link")
        self.paste_btn.setToolTip("Use a QR image or otpauth:// link from the clipboard")
        self.file_btn = QPushButton("📂  Open image or export")
        self.file_btn.setToolTip(
            "QR image, Google Authenticator transfer, Aegis, 2FAS, Bitwarden "
            "or a text file of otpauth:// links")
        self.webcam_btn = QPushButton("🎥  Scan with webcam")
        self.webcam_btn.setToolTip(
            "Hold a QR code up to the camera, such as Google Authenticator's "
            "Transfer accounts → Export screen on your phone")
        self.manual_btn = QPushButton("⌨️  Enter key manually")
        for i, btn in enumerate((self.scan_btn, self.webcam_btn, self.paste_btn,
                                 self.file_btn)):
            btn.setMinimumHeight(40)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            sources.addWidget(btn, i // 2, i % 2)
        self.manual_btn.setMinimumHeight(40)
        self.manual_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        sources.addWidget(self.manual_btn, 2, 0, 1, 2)
        self.scan_btn.clicked.connect(self._start_scan)
        self.webcam_btn.clicked.connect(lambda: self._start_webcam())
        self.paste_btn.clicked.connect(self._paste)
        self.file_btn.clicked.connect(self._open_file)
        self.manual_btn.clicked.connect(lambda: self.stack.setCurrentIndex(PAGE_MANUAL))
        if not qr_scan.available():
            for btn in (self.scan_btn, self.webcam_btn):
                btn.setToolTip("QR reading isn't available in this build.")
        root.addLayout(sources)

        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setObjectName("OtpDialogStatus")
        root.addWidget(self.status)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_start_page())
        self.stack.addWidget(self._build_manual_page())
        self.stack.addWidget(self._build_review_page())
        self.stack.currentChanged.connect(self._sync_buttons)
        root.addWidget(self.stack, 1)

        self.buttons = QDialogButtonBox()
        self.save_btn = self.buttons.addButton("Add", QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self._save)
        self.buttons.rejected.connect(self.reject)
        root.addWidget(self.buttons)
        self._sync_buttons()

        self._code_timer = QTimer(self)
        self._code_timer.setInterval(500)
        self._code_timer.timeout.connect(self._update_manual_preview)
        self._code_timer.start()

    def _build_start_page(self) -> QWidget:
        page = QLabel(
            "When a site shows a QR code for an “authenticator app”, choose "
            "<b>Scan QR on screen</b>.<br><br>"
            "Moving from Google Authenticator: open it, choose "
            "<b>Transfer accounts → Export</b>, then use <b>Scan with webcam</b> "
            "and hold each of its QR codes up to the camera.<br>"
            "Microsoft accounts: pick <b>“use a different authenticator app”</b> "
            "when you turn on two-step verification.")
        page.setWordWrap(True)
        page.setTextFormat(Qt.TextFormat.RichText)
        page.setAlignment(Qt.AlignmentFlag.AlignTop)
        page.setObjectName("VaultEmptyGuideItem")
        return page

    def _build_manual_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QFormLayout()
        self.issuer_edit = QLineEdit()
        self.issuer_edit.setPlaceholderText("GitHub")
        self.account_edit = QLineEdit()
        self.account_edit.setPlaceholderText("name@example.com")
        self.secret_edit = QLineEdit()
        self.secret_edit.setPlaceholderText("JBSW Y3DP EHPK 3PXP")
        self.secret_edit.setEchoMode(QLineEdit.EchoMode.Password)
        show = self.secret_edit.addAction(
            QApplication.style().standardIcon(
                QApplication.style().StandardPixmap.SP_FileDialogContentsView),
            QLineEdit.ActionPosition.TrailingPosition)
        show.setToolTip("Show or hide the key")
        show.triggered.connect(self._toggle_secret_echo)
        form.addRow("Service", self.issuer_edit)
        form.addRow("Account", self.account_edit)
        form.addRow("Secret key", self.secret_edit)
        layout.addLayout(form)

        heading = QLabel("Advanced — change only if the site says so")
        heading.setObjectName("OtpAccountLabel")
        layout.addWidget(heading)
        adv = QFormLayout()
        self._adv_form = adv
        self.kind_combo = QComboBox()
        self.kind_combo.addItem("Time-based (TOTP)", "totp")
        self.kind_combo.addItem("Counter-based (HOTP)", "hotp")
        self.kind_combo.addItem("Steam Guard", STEAM)
        self.algo_combo = QComboBox()
        self.algo_combo.addItems(["SHA1", "SHA256", "SHA512"])
        self.digits_spin = QSpinBox()
        self.digits_spin.setRange(6, 10)
        self.digits_spin.setValue(6)
        self.period_spin = QSpinBox()
        self.period_spin.setRange(1, 300)
        self.period_spin.setValue(30)
        self.period_spin.setSuffix(" s")
        self.counter_spin = QSpinBox()
        self.counter_spin.setRange(0, 2_000_000_000)
        adv.addRow("Type", self.kind_combo)
        adv.addRow("Algorithm", self.algo_combo)
        adv.addRow("Digits", self.digits_spin)
        adv.addRow("Period", self.period_spin)
        adv.addRow("Counter", self.counter_spin)
        self.kind_combo.currentIndexChanged.connect(self._sync_kind)
        layout.addLayout(adv)

        self.preview_label = QLabel()
        self.preview_label.setObjectName("OtpManualPreview")
        self.preview_label.setWordWrap(True)
        layout.addWidget(self.preview_label)
        layout.addStretch()
        for widget in (self.issuer_edit, self.account_edit, self.secret_edit):
            widget.textChanged.connect(self._update_manual_preview)
        for widget in (self.algo_combo, self.kind_combo):
            widget.currentIndexChanged.connect(self._update_manual_preview)
        for widget in (self.digits_spin, self.period_spin, self.counter_spin):
            widget.valueChanged.connect(self._update_manual_preview)
        self._sync_kind()
        return page

    def _build_review_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        self.review_list = QListWidget()
        self.review_list.itemChanged.connect(lambda _item: self._sync_buttons())
        layout.addWidget(self.review_list)
        self.wipe_file_btn = QPushButton("🗑️  Delete the export file")
        self.wipe_file_btn.setToolTip(
            "The file holds your 2FA secrets unencrypted; delete it once imported")
        self.wipe_file_btn.setVisible(False)
        self.wipe_file_btn.clicked.connect(self._wipe_imported_file)
        layout.addWidget(self.wipe_file_btn, 0, Qt.AlignmentFlag.AlignLeft)
        return page

    # ── Helpers ──

    def _say(self, text: str, error: bool = False) -> None:
        self.status.setText(text)
        self.status.setStyleSheet(
            "color: #ff6b6b;" if error else "color: #8c969d;")

    def _toggle_secret_echo(self) -> None:
        normal = self.secret_edit.echoMode() == QLineEdit.EchoMode.Normal
        self.secret_edit.setEchoMode(
            QLineEdit.EchoMode.Password if normal else QLineEdit.EchoMode.Normal)

    def _sync_kind(self) -> None:
        kind = self.kind_combo.currentData()
        hotp, steam = kind == "hotp", kind == STEAM
        self._adv_form.setRowVisible(self.period_spin, not hotp and not steam)
        self._adv_form.setRowVisible(self.counter_spin, hotp)
        self._adv_form.setRowVisible(self.algo_combo, not steam)
        self._adv_form.setRowVisible(self.digits_spin, not steam)

    def _manual_account(self) -> OtpAccount:
        if self.kind_combo.currentData() == STEAM:
            return OtpAccount(
                secret=decode_secret(self.secret_edit.text()),
                issuer=self.issuer_edit.text().strip() or "Steam",
                account=self.account_edit.text().strip(),
                digits=STEAM_DIGITS, encoder=STEAM)
        return OtpAccount(
            secret=decode_secret(self.secret_edit.text()),
            issuer=self.issuer_edit.text().strip(),
            account=self.account_edit.text().strip(),
            kind=self.kind_combo.currentData(),
            algorithm=self.algo_combo.currentText(),
            digits=self.digits_spin.value(),
            period=self.period_spin.value(),
            counter=self.counter_spin.value(),
        )

    def _update_manual_preview(self) -> None:
        if self.stack.currentIndex() != PAGE_MANUAL:
            return
        if not self.secret_edit.text().strip():
            self.preview_label.setText("")
            self._sync_buttons()
            return
        try:
            account = self._manual_account()
        except OtpError as exc:
            self.preview_label.setText(f"⚠ {exc}")
            self.preview_label.setStyleSheet("color: #ff6b6b;")
        else:
            if account.kind == "totp":
                self.preview_label.setText(
                    f"Current code: <b>{format_code(code_for(account))}</b> — "
                    "check it matches what the site expects.")
            else:
                self.preview_label.setText(
                    f"First code: <b>{format_code(code_for(account))}</b>")
            self.preview_label.setStyleSheet("color: #8c969d;")
        self._sync_buttons()

    def _sync_buttons(self, *_args) -> None:
        page = self.stack.currentIndex() if hasattr(self, "stack") else PAGE_START
        if page == PAGE_REVIEW:
            count = len(self._checked_accounts())
            self.save_btn.setText(f"Add {count} account{'s' if count != 1 else ''}")
            self.save_btn.setEnabled(count > 0)
        elif page == PAGE_MANUAL:
            self.save_btn.setText("Add account")
            try:
                self._manual_account()
                self.save_btn.setEnabled(True)
            except OtpError:
                self.save_btn.setEnabled(False)
        else:
            self.save_btn.setText("Add")
            self.save_btn.setEnabled(False)

    # ── Collecting accounts ──

    def add_found(self, accounts, source: str, problems=()) -> None:
        """Add accounts to the review list (skipping repeats)."""
        new = 0
        for account in accounts:
            if any(account.secret == f.secret and account.issuer == f.issuer
                   and account.account == f.account for f in self._found):
                continue
            self._found.append(account)
            new += 1
        self._rebuild_review()
        parts = []
        if new:
            parts.append(f"Found {new} account{'s' if new != 1 else ''} in {source}.")
        elif accounts:
            parts.append(f"Those accounts from {source} are already in the list.")
        parts.extend(problems)
        if self._batch_size > 1:
            missing = self._batch_size - len(self._batches_seen)
            if missing > 0:
                parts.append(
                    f"Google Authenticator showed {self._batch_size} QR codes; "
                    f"scan the other {missing} too.")
        self._say(" ".join(parts) or f"No 2FA accounts found in {source}.",
                  error=not new and not accounts)
        if self._found:
            self.stack.setCurrentIndex(PAGE_REVIEW)

    def _rebuild_review(self) -> None:
        self.review_list.blockSignals(True)
        self.review_list.clear()
        for account in self._found:
            item = QListWidgetItem(describe(account))
            dup = self._controller.service.authenticator.find_duplicate(account)
            if dup is not None:
                item.setText(describe(account) + "  ·  already in your Vault")
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEnabled)
                item.setCheckState(Qt.CheckState.Unchecked)
            else:
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked)
            self.review_list.addItem(item)
        self.review_list.blockSignals(False)
        self._sync_buttons()

    def _checked_accounts(self) -> list[OtpAccount]:
        return [self._found[i] for i in range(self.review_list.count())
                if self.review_list.item(i).checkState() == Qt.CheckState.Checked]

    def _take_text(self, text: str, source: str = "the clipboard") -> bool:
        text = text.strip()
        if looks_like_otpauth(text):
            try:
                if text.lower().startswith("otpauth-migration://"):
                    batch = parse_migration(text)
                    self._batch_size = batch.batch_size
                    self._batches_seen.add(batch.batch_index)
                    problems = (
                        [(f"{batch.skipped} account(s) use a type this app "
                          "can't make codes for.")]
                        if batch.skipped else [])
                    self.add_found(batch.accounts, source, problems)
                else:
                    self.add_found([parse_otpauth(text)], source)
            except OtpError as exc:
                self._say(str(exc), error=True)
            return True
        try:
            decode_secret(text)
        except OtpError:
            return False
        # A bare Base32 key: finish it on the manual page.
        self.secret_edit.setText(text)
        self.stack.setCurrentIndex(PAGE_MANUAL)
        self._say("That looks like a secret key. Add the service name and check the code.")
        return True

    def take_images(self, images, source: str) -> None:
        texts = []
        try:
            for image in images:
                for text in qr_scan.decode_texts(image):
                    if text not in texts:
                        texts.append(text)
        except (qr_scan.QrUnavailable, ValueError, OSError) as exc:
            self._say(str(exc), error=True)
            return
        if not texts:
            self._say(f"No QR code was found in {source}. Make sure the whole "
                      "code is visible and try again.", error=True)
            return
        migrations = [t for t in texts if t.lower().startswith("otpauth-migration://")]
        others = [t for t in texts if t not in migrations]
        for text in migrations:
            self._take_text(text, source)
        if others or not migrations:
            accounts, problems = qr_scan.accounts_from_texts(others)
            self.add_found(accounts, source, problems)

    # ── Sources ──

    def _start_scan(self) -> None:
        if not qr_scan.available():
            self._say("QR reading isn't available in this build. Use Enter key "
                      "manually instead.", error=True)
            return
        self.scan_btn.setEnabled(False)
        self._countdown = SCAN_DELAY_S
        self._tick_countdown()

    def _tick_countdown(self) -> None:
        if self._countdown > 0:
            self._say(f"Switch to the window with the QR code… capturing in "
                      f"{self._countdown}")
            self._countdown -= 1
            QTimer.singleShot(1000, self._tick_countdown)
            return
        from ui.vault.screen_qr import ScreenQrCapture

        self._say("Select the QR code on screen…")
        self._capture = ScreenQrCapture(self)
        self._capture.captured.connect(self._on_captured)
        self._capture.failed.connect(self._on_capture_failed)
        self._capture.start()

    def _on_captured(self, images) -> None:
        self.scan_btn.setEnabled(True)
        self._bring_back()
        self.take_images(images, "the screen")
        images.clear()

    def _on_capture_failed(self, reason: str) -> None:
        self.scan_btn.setEnabled(True)
        self._bring_back()
        self._say(reason or "Screen capture cancelled.", error=bool(reason))

    def _start_webcam(self, dialog_cls=None) -> None:
        # Called from the button through a lambda: clicked(bool) must not
        # land in dialog_cls.
        if not qr_scan.available():
            self._say("QR reading isn't available in this build. Use Enter key "
                      "manually instead.", error=True)
            return
        if dialog_cls is None:
            from ui.vault.webcam_qr import WebcamQrDialog as dialog_cls
        dialog_cls(self.take_webcam_text, self).exec()

    def take_webcam_text(self, text: str) -> tuple[str, bool]:
        """Handle one QR code read by the webcam: (message, all done?)."""
        from core.security import qr_bridge

        text = text.strip()
        if qr_bridge.looks_like_part(text):
            return ("That's a DotGhostBoard phone transfer. Close this and use "
                    "2FA → ⋯ → Receive from phone.", False)
        if not looks_like_otpauth(text):
            return "That QR code isn't a 2FA code. Show the authenticator's QR code.", False
        before = len(self._found)
        self._take_text(text, "the camera")
        message = self.status.text()
        missing = (self._batch_size - len(self._batches_seen)
                   if self._batch_size > 1 else 0)
        if missing > 0:
            return (f"✓ Read {len(self._batches_seen)} of {self._batch_size} "
                    "Google Authenticator QR codes. Show the next one.", False)
        if len(self._found) > before:
            return "✓ " + message, True
        return message, False

    def _bring_back(self) -> None:
        self.raise_()
        self.activateWindow()

    def _paste(self) -> None:
        clipboard = QApplication.clipboard()
        mime = clipboard.mimeData() if clipboard else None
        if mime is not None and mime.hasImage():
            image = clipboard.image()
            if not image.isNull():
                self.take_images([image], "the clipboard image")
                return
        text = clipboard.text() if clipboard else ""
        if text and self._take_text(text):
            return
        self._say("The clipboard has no QR image, otpauth:// link or secret key.",
                  error=True)

    def _open_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Open QR image or authenticator export", os.path.expanduser("~"),
            "QR images and exports (*.png *.jpg *.jpeg *.webp *.bmp *.gif *.json "
            "*.2fas *.maFile *.txt);;All files (*)")
        if path:
            self.import_file(path)

    def import_file(self, path: str) -> None:
        name = os.path.basename(path)
        if path.lower().endswith(IMAGE_EXTS):
            self.take_images([path], name)
            return
        try:
            with open(path, "rb") as fh:
                data = fh.read(20 * 1024 * 1024 + 1)
        except OSError as exc:
            self._say(f"Couldn't open {name}: {exc.strerror}", error=True)
            return
        password = None
        while True:
            try:
                result = parse_export(data, password)
                break
            except (PasswordRequired, WrongPassword) as exc:
                password, ok = QInputDialog.getText(
                    self, f"{exc.app} export password", str(exc),
                    QLineEdit.EchoMode.Password)
                if not ok:
                    self._say("Import cancelled.")
                    return
            except OtpError as exc:
                self._say(f"{name}: {exc}", error=True)
                return
        problems = result.skipped[:3]
        if len(result.skipped) > 3:
            problems.append(f"…and {len(result.skipped) - 3} more skipped.")
        self.add_found(result.accounts, name, problems)
        encrypted = password is not None
        self._imported_file = None if encrypted else path
        self.wipe_file_btn.setVisible(not encrypted and bool(result.accounts))

    def _wipe_imported_file(self) -> None:
        path = self._imported_file
        if not path:
            return
        reply = QMessageBox.question(
            self, "Delete the export file",
            f"Permanently delete {os.path.basename(path)}? It can't be recovered.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.Yes:
            qr_scan.wipe_file(path)
            self._imported_file = None
            self.wipe_file_btn.setVisible(False)
            self._say(f"{os.path.basename(path)} was deleted.")

    # ── Save ──

    def _save(self) -> None:
        if self.stack.currentIndex() == PAGE_MANUAL:
            try:
                accounts = [self._manual_account()]
            except OtpError as exc:
                self._say(str(exc), error=True)
                return
        else:
            accounts = self._checked_accounts()
        if not accounts:
            return
        try:
            result = self._controller.add_otp_accounts(accounts)
        except (ValueError, OSError) as exc:
            self._say(str(exc), error=True)
            return
        self.added_count = len(result.added)
        if result.added:
            self._controller.status_message.emit(
                f"🔐 Added {len(result.added)} 2FA account"
                f"{'s' if len(result.added) != 1 else ''} ✓")
        elif result.duplicates:
            self._controller.status_message.emit("🔐 Already in your Vault")
        self.accept()

    def scrub(self) -> None:
        """Forget collected secrets once the dialog is done."""
        self._found.clear()
        self.review_list.clear()
        self.secret_edit.clear()
        self._code_timer.stop()


class RenameOtpDialog(QDialog):
    def __init__(self, issuer: str, account: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Rename 2FA account")
        self.setMinimumWidth(360)
        form = QFormLayout(self)
        self.issuer_edit = QLineEdit(issuer)
        self.account_edit = QLineEdit(account)
        form.addRow("Service", self.issuer_edit)
        form.addRow("Account", self.account_edit)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._check)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _check(self) -> None:
        if self.issuer_edit.text().strip() or self.account_edit.text().strip():
            self.accept()

    def values(self) -> tuple[str, str]:
        return self.issuer_edit.text().strip(), self.account_edit.text().strip()


class OtpQrDialog(QDialog):
    """Show an account as a QR code for a phone; closes itself after a minute."""

    SHOW_SECONDS = 60

    def __init__(self, link: str, title: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Move to phone")
        layout = QVBoxLayout(self)
        head = QLabel(f"Scan with your phone's authenticator app to add “{title}”.")
        head.setWordWrap(True)
        head.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(head)
        self.qr_label = QLabel()
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_label.setStyleSheet("background: white; padding: 12px; border-radius: 8px;")
        self.qr_label.setPixmap(self._render(link))
        layout.addWidget(self.qr_label)
        self.timer_label = QLabel()
        self.timer_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.timer_label)
        row = QHBoxLayout()
        row.addStretch()
        done = QPushButton("Done")
        done.clicked.connect(self.accept)
        row.addWidget(done)
        layout.addLayout(row)
        self._until = time.monotonic() + self.SHOW_SECONDS
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(500)
        self._tick()
        self.finished.connect(self._clear)

    @staticmethod
    def _render(link: str) -> QPixmap:
        import qrcode

        buf = io.BytesIO()
        qrcode.make(link, box_size=6, border=2).save(buf, format="PNG")
        image = QImage.fromData(buf.getvalue(), "PNG")
        buf.seek(0)
        buf.truncate()
        return QPixmap.fromImage(image)

    def _tick(self) -> None:
        left = int(self._until - time.monotonic() + 0.999)
        if left <= 0:
            self.accept()
            return
        self.timer_label.setText(f"Closes in {left} s")

    def _clear(self, *_args) -> None:
        self._timer.stop()
        self.qr_label.clear()


class ConvertKeysDialog(QDialog):
    """Review secrets that look like 2FA keys and convert the right ones."""

    def __init__(self, controller, candidates, parent=None):
        super().__init__(parent)
        self._controller = controller
        self._rows = []
        self.converted = 0
        self.dismissed = 0
        self.setWindowTitle("2FA keys in your Vault")
        self.setMinimumWidth(560)
        root = QVBoxLayout(self)
        intro = QLabel(
            "These saved secrets look like authenticator keys. Check that each "
            "code matches the site or your phone, tick the right ones, then "
            "convert them. The original text stays in each item's History.")
        intro.setWordWrap(True)
        root.addWidget(intro)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        for col, text in enumerate(("", "Name in 2FA", "Saved as", "Code now")):
            head = QLabel(text)
            head.setObjectName("OtpAccountLabel")
            grid.addWidget(head, 0, col)
        for r, cand in enumerate(candidates, start=1):
            check = QCheckBox()
            check.setChecked(cand.named)
            check.toggled.connect(self._sync)
            name = QLineEdit(cand.account.issuer or cand.title)
            name.setMaxLength(200)
            saved = QLabel(f"{cand.title} · {cand.category.capitalize()}")
            saved.setTextFormat(Qt.TextFormat.PlainText)
            saved.setObjectName("OtpAccountLabel")
            code = QLabel()
            code.setObjectName("OtpNextCode")
            code.setStyleSheet("font-size: 15px; color: #e2e6e8;")
            for col, widget in enumerate((check, name, saved, code)):
                grid.addWidget(widget, r, col)
            self._rows.append((cand, check, name, code))
        holder = QWidget()
        holder.setLayout(grid)
        root.addWidget(holder)

        buttons = QDialogButtonBox()
        self.convert_btn = buttons.addButton(
            "Convert", QDialogButtonBox.ButtonRole.AcceptRole)
        self.dismiss_btn = buttons.addButton(
            "Not 2FA keys", QDialogButtonBox.ButtonRole.ActionRole)
        self.dismiss_btn.setToolTip("Stop suggesting the ticked secrets")
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        self.convert_btn.clicked.connect(self._convert)
        self.dismiss_btn.clicked.connect(self._dismiss)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(500)
        self._tick()
        self._sync()

    def _checked(self):
        return [(cand, name) for cand, check, name, _code in self._rows
                if check.isChecked()]

    def _sync(self, *_args) -> None:
        count = len(self._checked())
        self.convert_btn.setText(f"Convert {count}" if count else "Convert")
        self.convert_btn.setEnabled(count > 0)
        self.dismiss_btn.setEnabled(count > 0)

    def _tick(self) -> None:
        now = time.time()
        for cand, _check, _name, code in self._rows:
            left = int(cand.account.period - now % cand.account.period + 0.999)
            code.setText(f"{format_code(code_for(cand.account, now))}  ({left} s)")

    def _convert(self) -> None:
        pairs = []
        for cand, name in self._checked():
            issuer = name.text().strip() or cand.title
            try:
                pairs.append((cand.item_id, replace(cand.account, issuer=issuer)))
            except OtpError:
                pairs.append((cand.item_id, cand.account))
        self.converted = self._controller.convert_otp_candidates(pairs)
        if self.converted:
            self._controller.status_message.emit(
                f"🔐 Moved {self.converted} key{'s' if self.converted != 1 else ''} "
                "to 2FA ✓")
        self.accept()

    def _dismiss(self) -> None:
        ids = [cand.item_id for cand, _name in self._checked()]
        self._controller.dismiss_otp_candidates(ids)
        self.dismissed = len(ids)
        self.accept()

    def done(self, result) -> None:
        self._timer.stop()
        super().done(result)
