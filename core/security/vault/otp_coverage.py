"""
core/security/vault/otp_coverage.py
───────────────────────────────────
Which sites in The Vault are protected by two-factor sign-in.

Saved passwords, 2FA accounts and backup-code notes are grouped by site, so
the 2FA tab can show:

  • sites with a saved password but no 2FA account yet,
  • 2FA accounts with no backup codes saved (losing the phone or the Vault
    would lock you out),
  • and, on each 2FA card, the password and backup codes that belong to it.

Sites are matched by name only (title, issuer, or the host of a saved URL),
never by sending anything anywhere. Nothing here writes to the Vault except
the list of sites the user chose to hide.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from dataclasses import dataclass, field

from core.security.totp import VAULT_CATEGORY

HIDDEN_KEY = "otp_coverage_hidden"
PASSWORD_CATEGORY = "password"
MIN_PREFIX = 4

_BACKUP_TITLE = re.compile(
    r"(?i)(?<![a-z])(?:backup|recovery|emergency|scratch)[\s_-]*(?:codes?|keys?)")
_EMAIL = re.compile(r"\S+@\S+")
_PARENS = re.compile(r"\([^)]*\)|\[[^\]]*\]")
_NOISE = re.compile(
    r"(?i)(?<![a-z0-9])(?:2fa|mfa|otp|totp|authenticator|backup|recovery|emergency|"
    r"scratch|codes?|keys?|password|passwd|pass|login|log in|sign[ -]?in|account|"
    r"personal|work|old|new|the)(?![a-z0-9])")
_URL_LINE = re.compile(r"(?m)^url: (\S+)\s*$")
_TWO_PART_SUFFIXES = {"co", "com", "net", "org", "gov", "edu", "ac"}
# Same account, different names.
ALIASES = {
    "npmjs": "npm", "gmail": "google", "youtube": "google",
    "twitter": "x", "hotmail": "microsoft", "outlook": "microsoft",
    "live": "microsoft", "githubcom": "github",
}


def _host_label(text: str) -> str:
    """'https://www.github.com/login' → 'github'; 'mail.google.co.uk' → 'google'."""
    text = text.strip()
    if "://" not in text:
        text = "//" + text
    host = (urllib.parse.urlsplit(text).hostname or "").lower()
    labels = [p for p in host.split(".") if p and p != "www"]
    if len(labels) < 2:
        return ""
    if len(labels) >= 3 and labels[-2] in _TWO_PART_SUFFIXES and len(labels[-1]) == 2:
        return labels[-3]
    return labels[-2]


def _looks_like_host(text: str) -> bool:
    text = text.strip().lower()
    return bool(re.fullmatch(r"(?:[a-z]+://)?[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:[/:?#]\S*)?",
                             text))


def site_key(name: str, url: str = "") -> str:
    """A comparable site name: 'GitHub (me@x.com)' and 'github.com' → 'github'."""
    key = _raw_site_key(name, url)
    return ALIASES.get(key, key)


def _raw_site_key(name: str, url: str = "") -> str:
    if url:
        label = _host_label(url)
        if label:
            return label
    name = name or ""
    if _looks_like_host(name):
        label = _host_label(name)
        if label:
            return label
    cleaned = _NOISE.sub(" ", _PARENS.sub(" ", _EMAIL.sub(" ", name)))
    return re.sub(r"[^0-9a-z]+", "", cleaned.casefold())


def same_site(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    return len(short) >= MIN_PREFIX and long_.startswith(short)


def is_backup_codes(title: str, category: str) -> bool:
    return category != VAULT_CATEGORY and bool(_BACKUP_TITLE.search(title or ""))


@dataclass
class Site:
    key: str
    name: str
    passwords: list[int] = field(default_factory=list)
    otp: list[int] = field(default_factory=list)
    backup_codes: list[int] = field(default_factory=list)

    @property
    def needs_2fa(self) -> bool:
        return bool(self.passwords) and not self.otp

    @property
    def needs_backup_codes(self) -> bool:
        return bool(self.otp) and not self.backup_codes


@dataclass(frozen=True)
class Coverage:
    sites: tuple[Site, ...] = ()
    hidden: frozenset[str] = frozenset()

    @property
    def missing_2fa(self) -> list[Site]:
        return [s for s in self.sites if s.needs_2fa and s.key not in self.hidden]

    @property
    def missing_backup_codes(self) -> list[Site]:
        return [s for s in self.sites
                if s.needs_backup_codes and s.key not in self.hidden]

    def for_otp(self, item_id: int) -> Site | None:
        return next((s for s in self.sites if item_id in s.otp), None)

    @property
    def attention_count(self) -> int:
        return len(self.missing_2fa) + len(self.missing_backup_codes)


def _password_url(plaintext: str | None) -> str:
    match = _URL_LINE.search(plaintext or "")
    return match.group(1) if match else ""


def build_coverage(service, authenticator) -> Coverage:
    """Group the unlocked Vault's passwords, 2FA accounts and backup codes."""
    if not service.is_unlocked:
        return Coverage()
    sites: list[Site] = []

    def site_for(key: str, name: str) -> Site | None:
        if not key:
            return None
        for site in sites:
            if same_site(site.key, key):
                if len(key) < len(site.key):          # keep the shorter, common name
                    site.key, site.name = key, name
                return site
        site = Site(key, name)
        sites.append(site)
        return site

    # 2FA accounts first, so their issuer names label the sites.
    for stored in authenticator.accounts():
        a = stored.account
        site = site_for(site_key(a.issuer or a.account), a.issuer or a.account)
        if site is not None:
            site.otp.append(stored.item_id)

    for summary in service.list_secrets():
        if summary.category == VAULT_CATEGORY:
            continue
        if is_backup_codes(summary.title, summary.category):
            site = site_for(site_key(summary.title), summary.title)
            if site is not None:
                site.backup_codes.append(summary.id)
        elif summary.category == PASSWORD_CATEGORY:
            url = _password_url(service.get_secret(summary.id))
            site = site_for(site_key(summary.title, url), summary.title)
            if site is not None:
                site.passwords.append(summary.id)

    sites.sort(key=lambda s: s.name.casefold())
    return Coverage(tuple(sites), frozenset(hidden_sites(service)))


def hidden_sites(service) -> set[str]:
    try:
        raw = service._repo.get_metadata(HIDDEN_KEY)
        return {str(k) for k in json.loads(raw)} if raw else set()
    except (ValueError, TypeError):
        return set()


def hide_sites(service, keys) -> None:
    """Stop listing these sites in the coverage check."""
    keys = sorted(hidden_sites(service) | {str(k) for k in keys if k})
    service._repo.set_metadata(HIDDEN_KEY, json.dumps(keys))
