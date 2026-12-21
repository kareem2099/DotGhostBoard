"""
core/security/otp_import.py
───────────────────────────
Read 2FA accounts from other authenticator apps' export files.

Supported:
  • Aegis      — plain JSON export, or the encrypted one (password slot,
                 scrypt + AES-256-GCM)
  • 2FAS       — .2fas backup, plain or encrypted (PBKDF2-SHA256 + AES-GCM)
  • Bitwarden  — unencrypted JSON export (login.totp, steam:// included)
  • Steam      — Steam Desktop Authenticator .maFile (unencrypted)
  • Text       — any file with otpauth:// or otpauth-migration:// lines
                 (andOTP/Ente/Raivo plain exports, Google transfer links…)

Nothing is written anywhere; callers decide what to save.
"""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass, field

from core.security.totp import (
    STEAM,
    STEAM_DIGITS,
    OtpAccount,
    OtpError,
    decode_secret,
    looks_like_otpauth,
    parse_any,
    parse_otpauth,
)

MAX_EXPORT_BYTES = 20 * 1024 * 1024


class PasswordRequired(OtpError):
    """The export is encrypted; ask for its password and try again."""

    def __init__(self, app: str):
        super().__init__(f"This {app} export is encrypted. Enter its password.")
        self.app = app


class WrongPassword(OtpError):
    def __init__(self, app: str):
        super().__init__(f"That password doesn't open this {app} export.")
        self.app = app


@dataclass
class ExportResult:
    app: str
    accounts: list[OtpAccount] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def _algo(value, default="SHA1") -> str:
    return str(value or default).upper().replace("-", "")


def _account(result: ExportResult, label: str, **kwargs) -> None:
    try:
        result.accounts.append(OtpAccount(**kwargs))
    except (OtpError, TypeError, ValueError) as exc:
        result.skipped.append(f"{label or 'An entry'}: {exc}")


# ── Aegis ───────────────────────────────────────────────────────────────


def _aegis_decrypt(doc: dict, password: str | None) -> dict:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    if password is None:
        raise PasswordRequired("Aegis")
    header = doc.get("header") or {}
    master = None
    for slot in header.get("slots") or []:
        if slot.get("type") != 1:          # 1 = password slot
            continue
        try:
            n, r, p = int(slot["n"]), int(slot["r"]), int(slot["p"])
            if n > 2 ** 20 or r > 32 or p > 16:
                continue                   # refuse absurd work factors
            key = Scrypt(salt=bytes.fromhex(slot["salt"]), length=32, n=n, r=r,
                         p=p).derive(password.encode("utf-8"))
            params = slot["key_params"]
            master = AESGCM(key).decrypt(
                bytes.fromhex(params["nonce"]),
                bytes.fromhex(slot["key"]) + bytes.fromhex(params["tag"]), None)
            break
        except (InvalidTag, KeyError, ValueError):
            continue
    if master is None:
        raise WrongPassword("Aegis")
    params = header.get("params") or {}
    try:
        plain = AESGCM(master).decrypt(
            bytes.fromhex(params["nonce"]),
            base64.b64decode(doc["db"]) + bytes.fromhex(params["tag"]), None)
    except (InvalidTag, KeyError, ValueError, binascii.Error) as exc:
        raise OtpError("The Aegis export is damaged.") from exc
    return json.loads(plain)


def parse_aegis(doc: dict, password: str | None = None) -> ExportResult:
    db = doc.get("db")
    if isinstance(db, str):
        db = _aegis_decrypt(doc, password)
    if not isinstance(db, dict):
        raise OtpError("This isn't an Aegis export.")
    result = ExportResult("Aegis")
    for entry in db.get("entries") or []:
        kind = str(entry.get("type", "")).lower()
        info = entry.get("info") or {}
        label = entry.get("issuer") or entry.get("name") or ""
        encoder = ""
        if kind == STEAM:
            kind, encoder = "totp", STEAM
        if kind not in ("totp", "hotp"):
            result.skipped.append(f"{label or 'An entry'}: {kind or 'unknown'} codes aren't supported.")
            continue
        try:
            secret = decode_secret(str(info.get("secret", "")))
        except OtpError as exc:
            result.skipped.append(f"{label or 'An entry'}: {exc}")
            continue
        _account(result, label, secret=secret,
                 issuer=str(entry.get("issuer") or "").strip(),
                 account=str(entry.get("name") or "").strip(), kind=kind,
                 algorithm=_algo(info.get("algo")),
                 digits=STEAM_DIGITS if encoder else int(info.get("digits", 6)),
                 period=int(info.get("period", 30)), counter=int(info.get("counter", 0)),
                 encoder=encoder)
    return result


# ── 2FAS ────────────────────────────────────────────────────────────────


def _twofas_decrypt(blob: str, password: str | None) -> list:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    if password is None:
        raise PasswordRequired("2FAS")
    try:
        data, salt, iv = (base64.b64decode(part) for part in blob.split(":"))
    except (ValueError, binascii.Error) as exc:
        raise OtpError("The 2FAS backup is damaged.") from exc
    key = PBKDF2HMAC(hashes.SHA256(), 32, salt, 10_000).derive(password.encode("utf-8"))
    try:
        return json.loads(AESGCM(key).decrypt(iv, data, None))
    except InvalidTag as exc:
        raise WrongPassword("2FAS") from exc


def parse_twofas(doc: dict, password: str | None = None) -> ExportResult:
    services = doc.get("services") or []
    if not services and doc.get("servicesEncrypted"):
        services = _twofas_decrypt(doc["servicesEncrypted"], password)
    result = ExportResult("2FAS")
    for service in services:
        otp = service.get("otp") or {}
        name = str(service.get("name") or "").strip()
        kind = str(otp.get("tokenType") or "TOTP").lower()
        encoder = ""
        if kind == STEAM:
            kind, encoder = "totp", STEAM
        if kind not in ("totp", "hotp"):
            result.skipped.append(f"{name or 'An entry'}: {kind.upper()} codes aren't supported.")
            continue
        try:
            secret = decode_secret(str(service.get("secret", "")))
        except OtpError as exc:
            result.skipped.append(f"{name or 'An entry'}: {exc}")
            continue
        _account(result, name, secret=secret,
                 issuer=(name or str(otp.get("issuer") or "")).strip(),
                 account=str(otp.get("account") or otp.get("label") or "").strip(),
                 kind=kind, algorithm=_algo(otp.get("algorithm")),
                 digits=STEAM_DIGITS if encoder else int(otp.get("digits") or 6),
                 period=int(otp.get("period") or 30),
                 counter=int(otp.get("counter") or 0), encoder=encoder)
    return result


# ── Bitwarden ───────────────────────────────────────────────────────────


def parse_bitwarden(doc: dict) -> ExportResult:
    if doc.get("encrypted"):
        raise OtpError("Encrypted Bitwarden exports aren't supported. "
                       "Export as unencrypted .json, import it, then delete the file.")
    result = ExportResult("Bitwarden")
    for item in doc.get("items") or []:
        login = item.get("login") or {}
        totp = str(login.get("totp") or "").strip()
        if not totp:
            continue
        name = str(item.get("name") or "").strip()
        if totp.lower().startswith("otpauth://"):
            try:
                result.accounts.append(parse_otpauth(totp))
            except OtpError as exc:
                result.skipped.append(f"{name or 'An entry'}: {exc}")
            continue
        if totp.lower().startswith("steam://"):
            try:
                secret = decode_secret(totp[len("steam://"):])
            except OtpError as exc:
                result.skipped.append(f"{name or 'An entry'}: {exc}")
                continue
            _account(result, name, secret=secret, issuer=name or "Steam",
                     account=str(login.get("username") or "").strip(),
                     digits=STEAM_DIGITS, encoder=STEAM)
            continue
        try:
            secret = decode_secret(totp)
        except OtpError as exc:
            result.skipped.append(f"{name or 'An entry'}: {exc}")
            continue
        _account(result, name, secret=secret, issuer=name,
                 account=str(login.get("username") or "").strip())
    return result


# ── Steam Desktop Authenticator (.maFile) ───────────────────────────────


def parse_steam_mafile(doc: dict) -> ExportResult:
    result = ExportResult("Steam Desktop Authenticator")
    name = str(doc.get("account_name") or "").strip()
    raw = doc.get("shared_secret")
    if not raw:
        raise OtpError("This .maFile is encrypted. In Steam Desktop Authenticator, "
                       "remove the encryption, import the file, then delete it.")
    try:
        secret = base64.b64decode(str(raw), validate=True)
    except (ValueError, binascii.Error) as exc:
        raise OtpError("The .maFile's shared secret is damaged.") from exc
    _account(result, name, secret=secret, issuer="Steam", account=name,
             digits=STEAM_DIGITS, encoder=STEAM)
    return result


# ── Plain text ──────────────────────────────────────────────────────────


def parse_text(text: str) -> ExportResult:
    result = ExportResult("text")
    for line in text.splitlines():
        line = line.strip().rstrip(",").strip("\"'")
        if not looks_like_otpauth(line):
            continue
        try:
            result.accounts.extend(parse_any(line))
        except OtpError as exc:
            result.skipped.append(str(exc))
    return result


# ── Entry point ─────────────────────────────────────────────────────────


def parse_export(data: bytes, password: str | None = None) -> ExportResult:
    """Detect the export format and read its accounts.

    Raises PasswordRequired when the file is encrypted and no password was
    given, WrongPassword when the password is wrong, OtpError otherwise.
    """
    if len(data) > MAX_EXPORT_BYTES:
        raise OtpError("The file is too large to be an authenticator export.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise OtpError("This file isn't a text or JSON export.") from exc
    try:
        doc = json.loads(text)
    except json.JSONDecodeError:
        doc = None
    if isinstance(doc, dict):
        if "header" in doc and "db" in doc:
            result = parse_aegis(doc, password)
        elif "services" in doc or "servicesEncrypted" in doc:
            result = parse_twofas(doc, password)
        elif "items" in doc or "encrypted" in doc:
            result = parse_bitwarden(doc)
        elif "shared_secret" in doc or ("account_name" in doc and "identity_secret" in doc):
            result = parse_steam_mafile(doc)
        else:
            result = parse_text(text)
    else:
        result = parse_text(text)
    if not result.accounts and not result.skipped:
        raise OtpError("No 2FA accounts were found in this file.")
    return result
