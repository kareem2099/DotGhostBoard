"""
core/security/qr_bridge.py
──────────────────────────
QR bridge (DGBQ1): Vault items between DotGhostBoard for Linux and Android
with no network. See docs/mobile/qr-bridge.md for the format.

Nothing here touches the disk, the network or the clipboard.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import secrets
import time
import zlib
from dataclasses import dataclass, field

PREFIX = "DGBQ1"
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 10
CHUNK_BYTES = 600
MAX_PARTS = 64
MAX_AGE_S = 10 * 60
MAX_SKEW_S = 2 * 60
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 15, 8, 1
SALT_LEN, NONCE_LEN = 16, 12
MAX_PLAIN = 256 * 1024

_PART = re.compile(r"^DGBQ1:([0-9a-f]{8}):([0-9]{1,2})/([0-9]{1,2}):([A-Za-z0-9_-]+)$")


class BridgeError(ValueError):
    """A part, code or transfer that can't be used."""


class WrongCode(BridgeError):
    """The transfer code doesn't open this transfer."""


@dataclass(frozen=True)
class BridgeItem:
    title: str
    category: str
    secret: str = field(repr=False)
    history: tuple[str, ...] = field(default=(), repr=False)
    expires_at: str | None = None

    def to_json(self) -> dict:
        return {"title": self.title, "category": self.category, "secret": self.secret,
                "history": list(self.history), "expires_at": self.expires_at}

    @classmethod
    def from_json(cls, data) -> BridgeItem:
        if not isinstance(data, dict):
            raise BridgeError("The transfer holds an unreadable item.")
        title, category, secret = (data.get(k) for k in ("title", "category", "secret"))
        if not all(isinstance(v, str) for v in (title, category, secret)):
            raise BridgeError("The transfer holds an unreadable item.")
        history = data.get("history") or []
        expires = data.get("expires_at")
        if (not isinstance(history, list) or not all(isinstance(h, str) for h in history)
                or (expires is not None and not isinstance(expires, str))):
            raise BridgeError("The transfer holds an unreadable item.")
        return cls(title, category, secret, tuple(history[:3]), expires)


# ── Transfer code ───────────────────────────────────────────────────────


def new_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def format_code(code: str) -> str:
    code = normalize_code(code)
    return f"{code[:5]}-{code[5:]}"


def normalize_code(text: str) -> str:
    code = re.sub(r"[\s-]+", "", text or "").upper()
    if len(code) != CODE_LENGTH or any(c not in CODE_ALPHABET for c in code):
        raise WrongCode("Type the 10-character transfer code shown on the other device.")
    return code


def _key(code: str, salt: bytes) -> bytes:
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    return Scrypt(salt=salt, length=32, n=SCRYPT_N, r=SCRYPT_R,
                  p=SCRYPT_P).derive(normalize_code(code).encode("ascii"))


# ── Sending ─────────────────────────────────────────────────────────────


def pack_plain(items, sender: str = "linux", now: float | None = None) -> bytes:
    doc = {"v": 1, "created": int(time.time() if now is None else now), "from": sender,
           "items": [item.to_json() for item in items]}
    return zlib.compress(json.dumps(doc, ensure_ascii=False,
                                    separators=(",", ":")).encode("utf-8"), 9)


def seal(compressed: bytes, code: str, transfer_id: str,
         salt: bytes | None = None, nonce: bytes | None = None) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    salt = os.urandom(SALT_LEN) if salt is None else salt
    nonce = os.urandom(NONCE_LEN) if nonce is None else nonce
    sealed = AESGCM(_key(code, salt)).encrypt(nonce, compressed,
                                              f"{PREFIX}:{transfer_id}".encode())
    return salt + nonce + sealed


def split(blob: bytes, transfer_id: str, chunk_bytes: int = CHUNK_BYTES) -> list[str]:
    if not 1 <= chunk_bytes <= CHUNK_BYTES:
        raise ValueError("chunk_bytes must be between 1 and 600")
    chunks = [blob[i:i + chunk_bytes] for i in range(0, len(blob), chunk_bytes)]
    if len(chunks) > MAX_PARTS:
        raise BridgeError("Too much to send at once. Send fewer items.")
    total = len(chunks)
    return [f"{PREFIX}:{transfer_id}:{i}/{total}:"
            + base64.urlsafe_b64encode(chunk).decode().rstrip("=")
            for i, chunk in enumerate(chunks, 1)]


@dataclass(frozen=True)
class Outgoing:
    code: str
    parts: tuple[str, ...] = field(repr=False)
    count: int = 0


def build_transfer(items, sender: str = "linux", now: float | None = None) -> Outgoing:
    items = list(items)
    if not items:
        raise BridgeError("There is nothing to send.")
    code = new_code()
    transfer_id = secrets.token_hex(4)
    blob = seal(pack_plain(items, sender, now), code, transfer_id)
    return Outgoing(code, tuple(split(blob, transfer_id)), len(items))


# ── Receiving ───────────────────────────────────────────────────────────


def looks_like_part(text: str) -> bool:
    return (text or "").startswith(PREFIX + ":")


class Receiver:
    """Collects the parts of one transfer, in any order."""

    def __init__(self):
        self.transfer_id: str | None = None
        self.total = 0
        self._parts: dict[int, bytes] = {}

    @property
    def received(self) -> int:
        return len(self._parts)

    @property
    def complete(self) -> bool:
        return self.total > 0 and len(self._parts) == self.total

    def add(self, text: str) -> bool:
        """Add one scanned part. Returns True if it was new."""
        match = _PART.match((text or "").strip())
        if not match:
            raise BridgeError("This isn't a DotGhostBoard transfer code.")
        transfer_id, index, total, data = match.groups()
        index, total = int(index), int(total)
        if not 1 <= index <= total <= MAX_PARTS:
            raise BridgeError("This transfer part is damaged.")
        if self.transfer_id is None:
            self.transfer_id, self.total = transfer_id, total
        elif transfer_id != self.transfer_id or total != self.total:
            raise BridgeError("This part belongs to another transfer. Start again.")
        if index in self._parts:
            return False
        try:
            self._parts[index] = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
        except (ValueError, binascii.Error) as exc:
            raise BridgeError("This transfer part is damaged.") from exc
        return True

    def missing(self) -> list[int]:
        return [i for i in range(1, self.total + 1) if i not in self._parts]

    def open(self, code: str, now: float | None = None) -> list[BridgeItem]:
        if not self.complete:
            raise BridgeError("Scan every part first.")
        blob = b"".join(self._parts[i] for i in range(1, self.total + 1))
        return open_blob(blob, code, self.transfer_id, now)

    def clear(self) -> None:
        self._parts.clear()
        self.transfer_id, self.total = None, 0


def open_blob(blob: bytes, code: str, transfer_id: str,
              now: float | None = None) -> list[BridgeItem]:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if len(blob) < SALT_LEN + NONCE_LEN + 16:
        raise BridgeError("The transfer is damaged.")
    salt, nonce = blob[:SALT_LEN], blob[SALT_LEN:SALT_LEN + NONCE_LEN]
    try:
        compressed = AESGCM(_key(code, salt)).decrypt(
            nonce, blob[SALT_LEN + NONCE_LEN:], f"{PREFIX}:{transfer_id}".encode())
    except InvalidTag as exc:
        raise WrongCode("Wrong transfer code.") from exc
    try:
        inflater = zlib.decompressobj()
        plain = inflater.decompress(compressed, MAX_PLAIN)
        if inflater.unconsumed_tail:
            raise BridgeError("The transfer is too large.")
        doc = json.loads(plain.decode("utf-8"))
    except (zlib.error, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BridgeError("The transfer is damaged.") from exc
    if not isinstance(doc, dict) or doc.get("v") != 1:
        raise BridgeError("This transfer was made by a newer version. Update DotGhostBoard.")
    created = doc.get("created")
    now = time.time() if now is None else now
    if not isinstance(created, int) or not -MAX_SKEW_S <= now - created <= MAX_AGE_S:
        raise BridgeError("This transfer has expired. Send it again.")
    items = doc.get("items")
    if not isinstance(items, list):
        raise BridgeError("The transfer is damaged.")
    return [BridgeItem.from_json(item) for item in items]
