"""
ui/vault/otp_card.py
────────────────────
A 2FA account in The Vault: live code, countdown ring, one-click copy.

The card keeps the decoded account only while it exists; the Vault panel
rebuilds (and so drops) every card when the Vault locks.
"""

from __future__ import annotations

import hashlib
import time

from PyQt6.QtCore import QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.security.totp import code_for, format_code, seconds_left
from core.security.vault.authenticator import StoredOtp

AVATAR_COLORS = (
    ("#2a2350", "#b9b3f5"), ("#123a30", "#7fdcbc"), ("#3d2417", "#f0a882"),
    ("#3a1a28", "#f09ab8"), ("#14304d", "#8cbcef"), ("#2c3a14", "#b4d77a"),
    ("#3d2e10", "#f3c06a"),
)
WARN_SECONDS = 5
HOTP_SHOW_SECONDS = 30


def stored_favorite(stored) -> bool:
    return bool(getattr(stored, "favorite", False))


def initials(text: str) -> str:
    words = [w for w in text.replace("(", " ").split() if w[:1].isalnum()]
    if not words:
        return "2F"
    if len(words) == 1:
        return words[0][0].upper()
    return (words[0][0] + words[1][0]).upper()


def avatar_colors(key: str) -> tuple[str, str]:
    digest = hashlib.sha256(key.casefold().encode("utf-8")).digest()
    return AVATAR_COLORS[digest[0] % len(AVATAR_COLORS)]


class CountdownRing(QWidget):
    """Seconds left for the current code, as a shrinking ring."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setFixedSize(30, 30)
        self._fraction = 1.0
        self._seconds = 0
        self._left = 0.0

    def set_remaining(self, seconds: float, period: int) -> None:
        self._fraction = max(0.0, min(1.0, seconds / period))
        self._left = seconds
        whole = int(seconds + 0.999)
        if whole != self._seconds:
            self._seconds = whole
            self.setToolTip(f"New code in {whole} s")
        self.update()

    @property
    def urgent(self) -> bool:
        return self._left <= WARN_SECONDS

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(3, 3, self.width() - 6, self.height() - 6)
        painter.setPen(QPen(QColor("#2a2f33"), 3))
        painter.drawEllipse(rect)
        color = QColor("#ff6b6b" if self.urgent else "#34d070")
        pen = QPen(color, 3)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawArc(rect, 90 * 16, int(self._fraction * 360 * 16))
        painter.setPen(QColor("#8b949a"))
        font = QFont(painter.font())
        font.setPixelSize(10)
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, str(self._seconds))
        painter.end()


class OtpCard(QFrame):
    """Card for one 2FA account."""

    delete_requested = pyqtSignal(int)
    rename_requested = pyqtSignal(int)
    qr_requested = pyqtSignal(int)

    def __init__(self, stored: StoredOtp, controller, parent: QWidget | None = None,
                 site=None):
        super().__init__(parent)
        self._site = site            # otp_coverage.Site: linked password / codes
        self._stored = stored
        self._account = stored.account
        self._controller = controller
        self._hotp_code: str | None = None
        self._hotp_until = 0.0
        self.setObjectName("SecretCard")
        self.setProperty("otp", "true")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self._build_ui()
        self.tick()

    @property
    def item_id(self) -> int:
        return self._stored.item_id

    @property
    def account(self):
        return self._account

    def _build_ui(self) -> None:
        a = self._account
        root = QHBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(10)

        bg, fg = avatar_colors(a.issuer or a.account)
        self.avatar = QLabel(initials(a.issuer or a.account))
        self.avatar.setObjectName("OtpAvatar")
        self.avatar.setFixedSize(34, 34)
        self.avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.avatar.setStyleSheet(
            f"background: {bg}; color: {fg}; border-radius: 17px; "
            "font-size: 12px; font-weight: 600;")
        root.addWidget(self.avatar, 0, Qt.AlignmentFlag.AlignTop)

        middle = QVBoxLayout()
        middle.setSpacing(1)
        name = a.issuer or a.account or "2FA account"
        self.title_label = QLabel(f"⭐ {name}" if stored_favorite(self._stored) else name)
        self.title_label.setObjectName("SecretTitle")
        self.title_label.setTextFormat(Qt.TextFormat.PlainText)
        self.title_label.setSizePolicy(QSizePolicy.Policy.Ignored,
                                       QSizePolicy.Policy.Preferred)
        self.title_label.setToolTip(a.title)
        middle.addWidget(self.title_label)
        if a.issuer and a.account:
            self.account_label = QLabel(a.account)
            self.account_label.setObjectName("OtpAccountLabel")
            self.account_label.setTextFormat(Qt.TextFormat.PlainText)
            self.account_label.setSizePolicy(QSizePolicy.Policy.Ignored,
                                             QSizePolicy.Policy.Preferred)
            middle.addWidget(self.account_label)
        self.links_label = None
        if self._site is not None:
            self.links_label = QLabel(self._links_text())
            self.links_label.setObjectName("OtpLinks")
            self.links_label.setProperty("warn", self._site.needs_backup_codes)
            self.links_label.setToolTip(
                "No backup codes are saved for this site. If you lose this "
                "account's key, they are the way back in."
                if self._site.needs_backup_codes
                else "Saved in the Vault for this site")
            middle.addWidget(self.links_label)

        code_row = QHBoxLayout()
        code_row.setSpacing(8)
        self.code_btn = QPushButton()
        self.code_btn.setObjectName("OtpCode")
        self.code_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.code_btn.setFlat(True)
        self.code_btn.clicked.connect(self._on_code_clicked)
        code_row.addWidget(self.code_btn)
        self.next_label = QLabel()
        self.next_label.setObjectName("OtpNextCode")
        self.next_label.setToolTip("The code after this one")
        code_row.addWidget(self.next_label)
        code_row.addStretch()
        middle.addLayout(code_row)
        root.addLayout(middle, 1)

        side = QVBoxLayout()
        side.setSpacing(4)
        self.ring = CountdownRing()
        self.ring.setVisible(a.kind == "totp")
        side.addWidget(self.ring, 0, Qt.AlignmentFlag.AlignHCenter)
        buttons = QHBoxLayout()
        buttons.setSpacing(4)
        self.copy_btn = QPushButton("📋")
        self.copy_btn.setObjectName("SecretCardActionBtn")
        self.copy_btn.setFixedSize(30, 26)
        self.copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_btn.setToolTip("Copy code (not saved to history)")
        self.copy_btn.clicked.connect(self._on_code_clicked)
        self.more_btn = QPushButton("⋯")
        self.more_btn.setObjectName("SecretCardActionBtn")
        self.more_btn.setFixedSize(30, 26)
        self.more_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.more_btn.setToolTip("More")
        self.more_btn.clicked.connect(self._show_menu)
        buttons.addWidget(self.copy_btn)
        buttons.addWidget(self.more_btn)
        side.addLayout(buttons)
        root.addLayout(side)

        if a.kind == "hotp":
            self.code_btn.setToolTip("Show the next code")
            self.copy_btn.setToolTip("Show and copy the next code")
        else:
            self.code_btn.setToolTip("Click to copy")

    def _links_text(self) -> str:
        site = self._site
        parts = []
        if site.passwords:
            parts.append("🔑 Password")
        parts.append("📄 Backup codes" if site.backup_codes else "⚠ No backup codes")
        return "  ·  ".join(parts)

    def tick(self, now: float | None = None) -> None:
        """Redraw the code for *now* (called by the panel every 250 ms)."""
        now = time.time() if now is None else now
        a = self._account
        if a.kind == "hotp":
            if self._hotp_code and now < self._hotp_until:
                self.code_btn.setText(format_code(self._hotp_code))
            else:
                self._hotp_code = None
                self.code_btn.setText("•" * 3 + " " + "•" * 3)
            self.next_label.setText("")
            return
        left = seconds_left(a, now)
        self.code_btn.setText(format_code(code_for(a, now)))
        self.ring.set_remaining(left, a.period)
        urgent = left <= WARN_SECONDS
        self.next_label.setText(format_code(code_for(a, now + a.period)) if urgent else "")
        if self.code_btn.property("urgent") != urgent:
            self.code_btn.setProperty("urgent", urgent)
            self.code_btn.style().unpolish(self.code_btn)
            self.code_btn.style().polish(self.code_btn)

    def _on_code_clicked(self) -> None:
        if self._account.kind == "hotp":
            code = self._controller.next_hotp_code(self.item_id)
            if code:
                self._hotp_code = code
                self._hotp_until = time.time() + HOTP_SHOW_SECONDS
                self._controller.copy_code_text(code, self._account.title,
                                                HOTP_SHOW_SECONDS)
                self.tick()
            return
        self._controller.copy_otp_code(self.item_id)

    def _show_menu(self) -> None:
        menu = QMenu(self)
        if self._stored.favorite:
            menu.addAction("☆ Unpin from top",
                           lambda: self._controller.set_otp_favorite(self.item_id, False))
        else:
            menu.addAction("⭐ Pin to top",
                           lambda: self._controller.set_otp_favorite(self.item_id, True))
        if self._site is not None and self._site.passwords:
            password_id = self._site.passwords[0]
            menu.addAction("🔑 Copy password",
                           lambda: self._controller.copy_secret(password_id))
        menu.addAction("✏️ Rename…", lambda: self.rename_requested.emit(self.item_id))
        menu.addAction("📱 Move to phone (QR)…", lambda: self.qr_requested.emit(self.item_id))
        menu.addSeparator()
        menu.addAction("🗑️ Delete…", lambda: self.delete_requested.emit(self.item_id))
        menu.exec(self.more_btn.mapToGlobal(self.more_btn.rect().bottomLeft()))
