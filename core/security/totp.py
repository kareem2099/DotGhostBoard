"""
core/security/totp.py
─────────────────────
One-time passwords for two-factor authentication.

  • HOTP (RFC 4226) and TOTP (RFC 6238) with SHA-1, SHA-256 and SHA-512,
    6 to 10 digits and any period.
  • Steam Guard: TOTP shown as 5 letters and digits (``encoder=steam``).
  • ``otpauth://`` links (the Key URI format every authenticator uses), parsed
    strictly and written back in one canonical form. That canonical link is
    what the Vault stores, encrypted, as the account's secret.
  • Google Authenticator's "Transfer accounts" QR codes
    (``otpauth-migration://offline?data=…``), decoded without dependencies.

Nothing here touches the disk, the network or the clipboard.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import struct
import time
import urllib.parse
from dataclasses import dataclass, field, replace

ALGORITHMS = {"SHA1": hashlib.sha1, "SHA256": hashlib.sha256,
              "SHA512": hashlib.sha512}
MIN_DIGITS, MAX_DIGITS = 6, 10
MIN_SECRET_BYTES = 5          # 40 bits; RFC 4226 asks for 128, some sites use 80
MAX_SECRET_BYTES = 128
MAX_LABEL = 200
VAULT_CATEGORY = "2fa"
STEAM = "steam"
STEAM_DIGITS = 5
STEAM_ALPHABET = "23456789BCDFGHJKMNPQRTVWXY"


class OtpError(ValueError):
    """A link, secret or setting that can't make valid codes."""


@dataclass(frozen=True)
class OtpAccount:
    secret: bytes = field(repr=False)
    issuer: str = ""
    account: str = ""
    kind: str = "totp"            # "totp" or "hotp"
    algorithm: str = "SHA1"
    digits: int = 6
    period: int = 30              # TOTP only
    counter: int = 0              # HOTP only
    encoder: str = ""             # "steam" for Steam Guard codes

    def __post_init__(self):
        if self.kind not in ("totp", "hotp"):
            raise OtpError(f"Unsupported OTP type: {self.kind}.")
        if self.algorithm not in ALGORITHMS:
            raise OtpError(f"Unsupported algorithm: {self.algorithm}.")
        if self.encoder not in ("", STEAM):
            raise OtpError(f"Unsupported code style: {self.encoder}.")
        if self.encoder == STEAM:
            if self.kind != "totp" or self.digits != STEAM_DIGITS:
                raise OtpError("Steam Guard codes are time-based with 5 characters.")
        elif not MIN_DIGITS <= self.digits <= MAX_DIGITS:
            raise OtpError(f"Codes must have {MIN_DIGITS} to {MAX_DIGITS} digits.")
        if self.kind == "totp" and not 1 <= self.period <= 300:
            raise OtpError("The period must be between 1 and 300 seconds.")
        if self.counter < 0:
            raise OtpError("The counter can't be negative.")
        if not MIN_SECRET_BYTES <= len(self.secret) <= MAX_SECRET_BYTES:
            raise OtpError("The secret is too short or too long.")
        for text in (self.issuer, self.account):
            if len(text) > MAX_LABEL or any(ord(c) < 32 for c in text):
                raise OtpError("The account name or issuer is invalid.")

    @property
    def title(self) -> str:
        """How the account is named in the Vault."""
        if self.issuer and self.account:
            return f"{self.issuer} ({self.account})"
        return self.issuer or self.account or "2FA account"

    @property
    def is_steam(self) -> bool:
        return self.encoder == STEAM

    @property
    def secret_base32(self) -> str:
        return base64.b32encode(self.secret).decode().rstrip("=")


# ── Codes ───────────────────────────────────────────────────────────────


def hotp(secret: bytes, counter: int, digits: int = 6,
         algorithm: str = "SHA1") -> str:
    """RFC 4226 HOTP value for *counter*."""
    mac = hmac.new(secret, struct.pack(">Q", counter), ALGORITHMS[algorithm]).digest()
    offset = mac[-1] & 0x0F
    binary = struct.unpack(">I", mac[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(binary % (10 ** digits)).zfill(digits)


def steam_code(secret: bytes, counter: int, algorithm: str = "SHA1") -> str:
    """Steam Guard: the same truncated HMAC, written in Steam's 26 characters."""
    mac = hmac.new(secret, struct.pack(">Q", counter), ALGORITHMS[algorithm]).digest()
    offset = mac[-1] & 0x0F
    value = struct.unpack(">I", mac[offset:offset + 4])[0] & 0x7FFFFFFF
    chars = []
    for _ in range(STEAM_DIGITS):
        value, index = divmod(value, len(STEAM_ALPHABET))
        chars.append(STEAM_ALPHABET[index])
    return "".join(chars)


def _code_at(account: OtpAccount, counter: int) -> str:
    if account.is_steam:
        return steam_code(account.secret, counter, account.algorithm)
    return hotp(account.secret, counter, account.digits, account.algorithm)


def totp_counter(period: int, now: float | None = None) -> int:
    return int((time.time() if now is None else now) // period)


def code_for(account: OtpAccount, now: float | None = None) -> str:
    """The code to type right now (TOTP) or for the stored counter (HOTP)."""
    counter = (account.counter if account.kind == "hotp"
               else totp_counter(account.period, now))
    return _code_at(account, counter)


def seconds_left(account: OtpAccount, now: float | None = None) -> float:
    """Seconds until the current TOTP code changes (0 for HOTP)."""
    if account.kind == "hotp":
        return 0.0
    now = time.time() if now is None else now
    return account.period - (now % account.period)


def format_code(code: str) -> str:
    """'482913' → '482 913'; '123456789' → '123 456 789'; '12345678' → '1234 5678'.

    Steam codes ('5 characters') stay in one piece.
    """
    if len(code) == STEAM_DIGITS:
        return code
    if len(code) % 3 == 0:
        return " ".join(code[i:i + 3] for i in range(0, len(code), 3))
    half = (len(code) + 1) // 2
    return f"{code[:half]} {code[half:]}"


def verify(account: OtpAccount, code: str, now: float | None = None,
           window: int = 1) -> bool:
    """Check a typed code, allowing *window* periods of clock drift."""
    code = "".join(code.split())
    if account.is_steam:
        code = code.upper()
    if account.kind == "hotp":
        return hmac.compare_digest(code, code_for(account))
    base = totp_counter(account.period, now)
    return any(hmac.compare_digest(code, _code_at(account, base + step))
               for step in range(-window, window + 1))


# ── Secrets and links ───────────────────────────────────────────────────


def decode_secret(text: str) -> bytes:
    """Base32 secret as sites show it: spaces, dashes and lowercase allowed."""
    cleaned = "".join(text.split()).replace("-", "").upper().rstrip("=")
    if not cleaned:
        raise OtpError("Enter the secret key.")
    if any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567" for c in cleaned):
        raise OtpError("The secret key has characters that aren't Base32 (A–Z, 2–7).")
    try:
        return base64.b32decode(cleaned + "=" * (-len(cleaned) % 8))
    except (ValueError, base64.binascii.Error) as exc:
        raise OtpError("The secret key isn't valid Base32.") from exc


def parse_otpauth(uri: str) -> OtpAccount:
    """Parse an ``otpauth://totp/…`` or ``otpauth://hotp/…`` link."""
    uri = uri.strip()
    parts = urllib.parse.urlsplit(uri)
    if parts.scheme.lower() != "otpauth":
        raise OtpError("Not an otpauth:// link.")
    kind = parts.netloc.lower()
    encoder = ""
    if kind == STEAM:                       # Aegis and some apps write otpauth://steam/
        kind, encoder = "totp", STEAM
    if kind not in ("totp", "hotp"):
        raise OtpError(f"Unsupported OTP type: {parts.netloc or 'missing'}.")
    try:
        params = urllib.parse.parse_qs(parts.query, keep_blank_values=True,
                                       strict_parsing=bool(parts.query))
    except ValueError as exc:
        raise OtpError("The link's parameters are malformed.") from exc
    for name, values in params.items():
        if len(values) > 1:
            raise OtpError(f"The link repeats the {name} parameter.")
    get = {k.lower(): v[0] for k, v in params.items()}
    if get.get("encoder", "").lower() == STEAM:
        encoder = STEAM
    elif get.get("encoder"):
        raise OtpError(f"Unsupported code style: {get['encoder']}.")

    label = urllib.parse.unquote(parts.path.lstrip("/"))
    label_issuer, sep, account = label.partition(":")
    if not sep:
        label_issuer, account = "", label
    issuer = get.get("issuer", "").strip() or label_issuer.strip()
    account = account.strip()

    try:
        digits = STEAM_DIGITS if encoder else int(get.get("digits", "6"))
        period = int(get.get("period", "30"))
        counter = int(get.get("counter", "0"))
    except ValueError as exc:
        raise OtpError("Digits, period and counter must be numbers.") from exc
    if kind == "hotp" and "counter" not in get:
        raise OtpError("HOTP links need a counter.")

    return OtpAccount(
        secret=decode_secret(get.get("secret", "")),
        issuer=issuer,
        account=account,
        kind=kind,
        algorithm=get.get("algorithm", "SHA1").upper().replace("-", ""),
        digits=digits,
        period=period,
        counter=counter,
        encoder=encoder,
    )


def to_otpauth(account: OtpAccount) -> str:
    """Canonical link: what the Vault stores and what other apps import."""
    label = urllib.parse.quote(
        f"{account.issuer}:{account.account}" if account.issuer else account.account,
        safe="@:")
    params = [("secret", account.secret_base32)]
    if account.issuer:
        params.append(("issuer", account.issuer))
    params += [("algorithm", account.algorithm), ("digits", str(account.digits))]
    params.append(("counter", str(account.counter)) if account.kind == "hotp"
                  else ("period", str(account.period)))
    if account.is_steam:
        params.append(("encoder", STEAM))
    query = urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
    return f"otpauth://{account.kind}/{label}?{query}"


def with_counter(account: OtpAccount, counter: int) -> OtpAccount:
    return replace(account, counter=counter)


def looks_like_otpauth(text: str) -> bool:
    head = text.strip()[:24].lower()
    return head.startswith(("otpauth://", "otpauth-migration://"))


# ── Google Authenticator transfer QR codes ──────────────────────────────
#
# otpauth-migration://offline?data=<base64 protobuf MigrationPayload>
#   MigrationPayload { repeated OtpParameters otp_parameters = 1; int32 version = 2;
#                      int32 batch_size = 3; int32 batch_index = 4; int32 batch_id = 5; }
#   OtpParameters    { bytes secret = 1; string name = 2; string issuer = 3;
#                      Algorithm algorithm = 4; DigitCount digits = 5;
#                      OtpType type = 6; int64 counter = 7; }

_MIGRATION_ALGORITHMS = {0: "SHA1", 1: "SHA1", 2: "SHA256", 3: "SHA512"}
_MIGRATION_DIGITS = {0: 6, 1: 6, 2: 8}
_MIGRATION_TYPES = {0: "totp", 1: "hotp", 2: "totp"}


def _varint(data: bytes, pos: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        if pos >= len(data) or shift > 63:
            raise OtpError("The transfer code is damaged.")
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7


def _fields(data: bytes):
    pos = 0
    while pos < len(data):
        tag, pos = _varint(data, pos)
        number, wire = tag >> 3, tag & 7
        if wire == 0:
            value, pos = _varint(data, pos)
        elif wire == 2:
            length, pos = _varint(data, pos)
            if pos + length > len(data):
                raise OtpError("The transfer code is damaged.")
            value, pos = data[pos:pos + length], pos + length
        elif wire == 1:
            value, pos = data[pos:pos + 8], pos + 8
        elif wire == 5:
            value, pos = data[pos:pos + 4], pos + 4
        else:
            raise OtpError("The transfer code is damaged.")
        if pos > len(data):
            raise OtpError("The transfer code is damaged.")
        yield number, value


@dataclass(frozen=True)
class MigrationBatch:
    accounts: tuple[OtpAccount, ...]
    batch_index: int = 0
    batch_size: int = 1
    skipped: int = 0              # entries we couldn't use (e.g. MD5)


def parse_migration(uri: str) -> MigrationBatch:
    """Decode one Google Authenticator "Transfer accounts" QR code."""
    parts = urllib.parse.urlsplit(uri.strip())
    if parts.scheme.lower() != "otpauth-migration" or parts.netloc.lower() != "offline":
        raise OtpError("Not a Google Authenticator transfer code.")
    data_values = urllib.parse.parse_qs(parts.query).get("data", [])
    if len(data_values) != 1:
        raise OtpError("The transfer code has no data.")
    raw = data_values[0].replace(" ", "+")
    try:
        payload = base64.b64decode(raw + "=" * (-len(raw) % 4), validate=False)
    except ValueError as exc:
        raise OtpError("The transfer code is damaged.") from exc

    accounts, skipped = [], 0
    batch_index, batch_size = 0, 1
    for number, value in _fields(payload):
        if number == 1 and isinstance(value, bytes):
            p: dict = {}
            for n, v in _fields(value):
                p[n] = v
            algorithm = _MIGRATION_ALGORITHMS.get(p.get(4, 0))
            digits = _MIGRATION_DIGITS.get(p.get(5, 0))
            kind = _MIGRATION_TYPES.get(p.get(6, 0))
            name = p.get(2, b"").decode("utf-8", "replace")
            issuer = p.get(3, b"").decode("utf-8", "replace")
            label_issuer, sep, account = name.partition(":")
            if not sep:
                label_issuer, account = "", name
            try:
                if not (algorithm and digits and kind):
                    raise OtpError("unsupported")
                accounts.append(OtpAccount(
                    secret=p.get(1, b""), issuer=(issuer or label_issuer).strip(),
                    account=account.strip(), kind=kind, algorithm=algorithm,
                    digits=digits, counter=int(p.get(7, 0))))
            except OtpError:
                skipped += 1
        elif number == 3 and isinstance(value, int):
            batch_size = max(1, value)
        elif number == 4 and isinstance(value, int):
            batch_index = value
    if not accounts and not skipped:
        raise OtpError("The transfer code has no accounts.")
    return MigrationBatch(tuple(accounts), batch_index, batch_size, skipped)


def parse_any(text: str) -> list[OtpAccount]:
    """Accounts from an otpauth:// link or a Google transfer code."""
    text = text.strip()
    if text.lower().startswith("otpauth-migration://"):
        return list(parse_migration(text).accounts)
    return [parse_otpauth(text)]
