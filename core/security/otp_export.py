"""
core/security/otp_export.py
───────────────────────────
Export 2FA accounts as an encrypted Aegis vault file.

The file is the format Aegis Authenticator (Android) imports, and the one
DotGhostBoard's own importer reads (core.security.otp_import.parse_aegis), so
accounts can move to a phone or be kept as an offline backup without being
locked into this app.

  password ──scrypt(N=2^15, r=8, p=1)──▶ slot key
  slot key ──AES-256-GCM──▶ wraps a random master key
  master key ──AES-256-GCM──▶ the JSON list of accounts

Nothing here writes to disk; callers decide where the bytes go.
"""

from __future__ import annotations

import base64
import json
import os
import uuid

from core.security.totp import OtpAccount, OtpError

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 15, 8, 1
MIN_EXPORT_PASSWORD = 8


def _entry(account: OtpAccount, favorite: bool = False) -> dict:
    info = {"secret": account.secret_base32, "algo": account.algorithm,
            "digits": account.digits}
    if account.kind == "hotp":
        info["counter"] = account.counter
    else:
        info["period"] = account.period
    return {
        "type": "steam" if account.is_steam else account.kind,
        "uuid": str(uuid.uuid4()),
        "name": account.account,
        "issuer": account.issuer,
        "note": "",
        "favorite": bool(favorite),
        "icon": None,
        "info": info,
        "group": None,
    }


def _seal(key: bytes, plain: bytes) -> tuple[bytes, dict]:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(12)
    sealed = AESGCM(key).encrypt(nonce, plain, None)
    return sealed[:-16], {"nonce": nonce.hex(), "tag": sealed[-16:].hex()}


def build_aegis_export(accounts, password: str) -> bytes:
    """Encrypted Aegis vault JSON for *accounts*.

    *accounts* holds OtpAccount objects, or objects with ``.account`` and
    ``.favorite`` (StoredOtp).
    """
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    if len(password or "") < MIN_EXPORT_PASSWORD:
        raise OtpError(
            f"Use an export password of at least {MIN_EXPORT_PASSWORD} characters.")
    entries = []
    for item in accounts:
        account = item if isinstance(item, OtpAccount) else getattr(item, "account", None)
        if not isinstance(account, OtpAccount):
            raise OtpError("Only 2FA accounts can be exported.")
        entries.append(_entry(account, getattr(item, "favorite", False)))
    if not entries:
        raise OtpError("There are no 2FA accounts to export.")

    master = os.urandom(32)
    salt = os.urandom(32)
    slot_key = Scrypt(salt=salt, length=32, n=SCRYPT_N, r=SCRYPT_R,
                      p=SCRYPT_P).derive(password.encode("utf-8"))
    wrapped, key_params = _seal(slot_key, master)
    db = json.dumps({"version": 2, "entries": entries}).encode("utf-8")
    sealed_db, db_params = _seal(master, db)
    doc = {
        "version": 1,
        "header": {
            "slots": [{
                "type": 1,
                "uuid": str(uuid.uuid4()),
                "key": wrapped.hex(),
                "key_params": key_params,
                "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P,
                "salt": salt.hex(),
                "repaired": True,
                "is_backup": False,
            }],
            "params": db_params,
        },
        "db": base64.b64encode(sealed_db).decode("ascii"),
    }
    return json.dumps(doc, indent=2).encode("utf-8")


def write_private_file(path: str, data: bytes) -> None:
    """Write *data* readable by this user only (0600), replacing *path*."""
    tmp = f"{path}.part"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
