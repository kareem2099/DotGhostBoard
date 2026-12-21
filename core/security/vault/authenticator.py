"""
core/security/vault/authenticator.py
────────────────────────────────────
Two-factor accounts stored in The Vault.

Each account is an ordinary Vault item in the ``2fa`` category whose secret is
the canonical ``otpauth://`` link (see core.security.totp). It is therefore
encrypted, authenticated, backed up, exported and restored exactly like every
other secret, and locking the Vault hides it.

While the Vault is unlocked, the decoded accounts are cached here so the UI
can redraw codes every second without decrypting rows again. The cache is
emptied on lock.
"""

from __future__ import annotations

import hmac
import json
import re
import threading
from dataclasses import dataclass, replace

from core.security.totp import (
    VAULT_CATEGORY,
    OtpAccount,
    OtpError,
    code_for,
    decode_secret,
    parse_otpauth,
    to_otpauth,
    with_counter,
)

# Secrets saved before the 2FA tab existed that look like authenticator keys.
NOT_CANDIDATE_CATEGORIES = {VAULT_CATEGORY, "password"}
DISMISSED_KEY = "otp_candidates_dismissed"
FAVORITES_KEY = "otp_favorites"
_BASE32 = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")
# "2fa" may be glued to the next word ("2facode", "2fakey"); "authKey" is
# a common name for an authenticator key.
_OTP_WORDS = re.compile(
    r"(?i)(?<![a-z0-9])(?:2fa[a-z]*|mfa|otp|totp|hotp|authenticator|"
    r"auth[ _-]?key|two[- ]?factor|2[- ]?step)(?![a-z0-9])"
)
_TITLE_NOISE = re.compile(
    r"(?i)(?<![a-z0-9])(?:2fa[a-z]*|mfa|otp|totp|hotp|authenticator|auth[ _-]?key|"
    r"two[- ]?factor|2[- ]?step|key|secret|seed|codes?|token)(?![a-z0-9])"
)


def clean_title(title: str) -> str:
    """'vercel 2fa' → 'vercel'; 'GitHub - TOTP secret' → 'GitHub'."""
    cleaned = _TITLE_NOISE.sub(" ", title)
    cleaned = re.sub(r"[\s\-_:|/()\[\]]+", " ", cleaned).strip()
    return cleaned or title.strip()


def key_from_secret(text: str, title: str = "") -> OtpAccount | None:
    """The 2FA account a saved secret holds, if it clearly is one.

    Accepts an otpauth:// link, or one Base32 key of 16+ characters
    (spaces allowed). Anything with several lines (backup code lists) or
    dashes (backup code format) is not treated as a key.
    """
    text = (text or "").strip()
    if not text or "\n" in text or "\r" in text:
        return None
    if text.lower().startswith("otpauth://"):
        try:
            return parse_otpauth(text)
        except OtpError:
            return None
    if "-" in text:
        return None
    compact = "".join(text.split()).rstrip("=").upper()
    if not 16 <= len(compact) <= 128 or not set(compact) <= _BASE32:
        return None
    try:
        return OtpAccount(decode_secret(compact), issuer=clean_title(title)[:200])
    except OtpError:
        return None


@dataclass(frozen=True)
class OtpCandidate:
    item_id: int
    title: str
    category: str
    account: OtpAccount
    named: bool       # the title mentions 2FA/OTP/authenticator


@dataclass(frozen=True)
class StoredOtp:
    item_id: int
    account: OtpAccount
    favorite: bool = False

    @property
    def title(self) -> str:
        return self.account.title


@dataclass(frozen=True)
class ImportResult:
    added: tuple[int, ...] = ()
    duplicates: int = 0
    failed: int = 0


class Authenticator:
    """2FA accounts on top of a VaultService."""

    def __init__(self, service):
        self._service = service
        self._lock = threading.RLock()
        self._cache: dict[int, OtpAccount] | None = None
        self._stamp = None
        self._candidates: list[OtpCandidate] | None = None
        self._candidates_stamp = None
        self._coverage = None
        self._coverage_stamp = None

    # ── Cache ──

    def clear(self) -> None:
        with self._lock:
            self._cache = None
            self._stamp = None
            self._candidates = None
            self._candidates_stamp = None
            self._coverage = None
            self._coverage_stamp = None

    def _load(self) -> dict[int, OtpAccount]:
        with self._lock:
            if not self._service.is_unlocked:
                self.clear()
                return {}
            stamp = self._service._vault_db_stamp()
            if self._cache is not None and stamp is not None and stamp == self._stamp:
                return self._cache
            cache = {}
            for summary in self._service.list_secrets(category=VAULT_CATEGORY):
                link = self._service.get_secret(summary.id)
                try:
                    cache[summary.id] = parse_otpauth(link or "")
                except OtpError:
                    continue  # edited by hand into something unusable
            self._cache, self._stamp = cache, stamp
            return cache

    # ── Queries ──

    def accounts(self) -> list[StoredOtp]:
        """All 2FA accounts: favorites first, then by issuer and account name."""
        favorites = self.favorites()
        items = [StoredOtp(i, a, i in favorites) for i, a in self._load().items()]
        return sorted(items, key=lambda s: (not s.favorite,
                                            s.account.issuer.casefold(),
                                            s.account.account.casefold(), s.item_id))

    def get(self, item_id: int) -> OtpAccount | None:
        return self._load().get(item_id)

    def search(self, query: str) -> list[StoredOtp]:
        q = query.strip().casefold()
        if not q:
            return self.accounts()
        return [s for s in self.accounts()
                if q in s.account.issuer.casefold() or q in s.account.account.casefold()]

    def find_duplicate(self, account: OtpAccount) -> StoredOtp | None:
        """Same secret for the same issuer/account is the same 2FA entry."""
        for stored in self.accounts():
            other = stored.account
            if (hmac.compare_digest(other.secret, account.secret)
                    and other.issuer.casefold() == account.issuer.casefold()
                    and other.account.casefold() == account.account.casefold()):
                return stored
        return None

    def current_code(self, item_id: int, now: float | None = None) -> str | None:
        account = self.get(item_id)
        if account is None or account.kind != "totp":
            return None
        return code_for(account, now)

    # ── Changes ──

    def add(self, account: OtpAccount) -> int:
        item_id = self._service.add_secret(account.title, to_otpauth(account),
                                           category=VAULT_CATEGORY)
        self.clear()
        return item_id

    def add_many(self, accounts) -> ImportResult:
        added, duplicates, failed = [], 0, 0
        for account in accounts:
            if self.find_duplicate(account):
                duplicates += 1
                continue
            try:
                added.append(self.add(account))
            except (ValueError, OtpError):
                failed += 1
        return ImportResult(tuple(added), duplicates, failed)

    def rename(self, item_id: int, issuer: str, account_name: str) -> bool:
        account = self.get(item_id)
        if account is None:
            return False
        updated = replace(account, issuer=issuer.strip(), account=account_name.strip())
        ok = self._service.update_secret(item_id, title=updated.title,
                                         secret_text=to_otpauth(updated),
                                         save_history=False)
        self.clear()
        return ok

    def next_hotp(self, item_id: int) -> str | None:
        """HOTP: return the code for the next counter and save the counter.

        The counter moves forward before the code is shown, so a code is
        never handed out twice even if saving the new counter fails later.
        """
        account = self.get(item_id)
        if account is None or account.kind != "hotp":
            return None
        advanced = with_counter(account, account.counter + 1)
        if not self._service.update_secret(item_id, secret_text=to_otpauth(advanced),
                                           save_history=False):
            return None
        self.clear()
        return code_for(account)

    # ── Favorites ──

    def _id_set(self, key: str) -> set[int]:
        try:
            raw = self._service._repo.get_metadata(key)
            return {int(i) for i in json.loads(raw)} if raw else set()
        except (ValueError, TypeError):
            return set()

    def favorites(self) -> set[int]:
        """Item ids pinned to the top of the 2FA list, Spotlight and the tray."""
        return self._id_set(FAVORITES_KEY)

    def set_favorite(self, item_id: int, favorite: bool) -> bool:
        if self.get(item_id) is None:
            return False
        ids = self.favorites() & set(self._load())       # drop deleted accounts
        ids = ids | {item_id} if favorite else ids - {item_id}
        self._service._repo.set_metadata(FAVORITES_KEY, json.dumps(sorted(ids)))
        self.clear()
        return True

    # ── Keys saved as ordinary secrets ──

    def _dismissed(self) -> set[int]:
        return self._id_set(DISMISSED_KEY)

    def candidates(self) -> list[OtpCandidate]:
        """Secrets outside the 2FA tab that look like authenticator keys."""
        with self._lock:
            if not self._service.is_unlocked:
                return []
            stamp = self._service._vault_db_stamp()
            if (self._candidates is not None and stamp is not None
                    and stamp == self._candidates_stamp):
                return self._candidates
            dismissed = self._dismissed()
            existing = [s.account.secret for s in self.accounts()]
            found = []
            for summary in self._service.list_secrets():
                if (summary.category in NOT_CANDIDATE_CATEGORIES
                        or summary.id in dismissed):
                    continue
                account = key_from_secret(self._service.get_secret(summary.id) or "",
                                          summary.title)
                if account is None or any(
                        hmac.compare_digest(account.secret, secret) for secret in existing):
                    continue  # not a key, or that key is already a 2FA account
                found.append(OtpCandidate(summary.id, summary.title, summary.category,
                                          account, bool(_OTP_WORDS.search(summary.title))))
            found.sort(key=lambda c: (not c.named, c.title.casefold()))
            self._candidates, self._candidates_stamp = found, stamp
            return found

    def convert(self, item_id: int, account: OtpAccount) -> bool:
        """Turn a saved secret into a 2FA account, in place.

        The original text goes into the item's History, so it can be
        restored from there.
        """
        ok = self._service.update_secret(item_id, title=account.title,
                                         secret_text=to_otpauth(account),
                                         category=VAULT_CATEGORY, save_history=True)
        self.clear()
        return ok

    def dismiss(self, item_ids) -> None:
        """Stop suggesting these secrets as 2FA keys."""
        ids = sorted(self._dismissed() | {int(i) for i in item_ids})
        self._service._repo.set_metadata(DISMISSED_KEY, json.dumps(ids))
        self.clear()

    # ── Coverage: passwords without 2FA, 2FA without backup codes ──

    def coverage(self):
        from core.security.vault.otp_coverage import Coverage, build_coverage

        with self._lock:
            if not self._service.is_unlocked:
                return Coverage()
            stamp = self._service._vault_db_stamp()
            if (self._coverage is not None and stamp is not None
                    and stamp == self._coverage_stamp):
                return self._coverage
            self._coverage = build_coverage(self._service, self)
            self._coverage_stamp = stamp
            return self._coverage

    def hide_from_coverage(self, keys) -> None:
        from core.security.vault.otp_coverage import hide_sites

        hide_sites(self._service, keys)
        self.clear()

    def export_links(self) -> list[str]:
        """otpauth:// links for every account (for moving to another app)."""
        return [to_otpauth(s.account) for s in self.accounts()]
