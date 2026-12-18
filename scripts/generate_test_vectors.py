#!/usr/bin/env python3
"""Generate the cross-platform crypto vectors shared with DotGhostBoard for
Android.

All secrets here are synthetic. Salts and nonces are fixed only so the
output is
reproducible; production code must keep generating them randomly.

Usage: python scripts/generate_test_vectors.py
"""

from __future__ import annotations

import base64
import json
import unicodedata
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from core.crypto import derive_vault_key_from_session_key
from core.security.auto_tagger import detect_tags
from core.security.detector import SecretDetector
from core.security.vault.backup import MAGIC, _derive_backup_key

VECTOR_DIR = Path(__file__).resolve().parent.parent / "tests" / "vectors"
FORMAT = 1
SALT = bytes(range(16))
NONCE = bytes(range(100, 112))
PASSPHRASE = "correct-horse-battery-staple"
# U+0622 decomposes under NFD, so the same visible passphrase has two
# UTF-8 encodings.
ARABIC_NFC = unicodedata.normalize("NFC", "كلمة مرور آمنة جدا")
ARABIC_NFD = unicodedata.normalize("NFD", ARABIC_NFC)

ITEMS = [
    {
        "title": "Example API token",
        "category": "api_key",
        "secret": "example-not-a-real-secret",
        "history": ["example-old-1", "example-old-2"],
        "expires_at": "2030-01-02T03:04:05+00:00",
    },
    {
        "title": "حساب تجريبي",
        "category": "generic",
        "secret": "سر تجريبي 👻",
        "history": [],
        "expires_at": None,
    },
]


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _payload(version: int = 2, items=None) -> dict:
    return {
        "version": version,
        "app": "DotGhostBoard",
        "type": "vault_backup",
        "exported_at": "2026-01-01T00:00:00+00:00",
        "items": ITEMS if items is None else items,
    }


def _package(payload_bytes: bytes, passphrase: str, version: int = 2) -> bytes:
    key = _derive_backup_key(passphrase, SALT, version)
    prefix = MAGIC + bytes([version])
    header = prefix + SALT + NONCE
    aad = prefix if version == 1 else header
    return header + AESGCM(key).encrypt(NONCE, payload_bytes, aad)


def _encoded(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _flip(data: bytes, index: int) -> bytes:
    changed = bytearray(data)
    changed[index] ^= 0x01
    return bytes(changed)


def _token(key: bytes, plaintext: str, aad: bytes | None) -> str:
    ciphertext = AESGCM(key).encrypt(NONCE, plaintext.encode("utf-8"), aad)
    return base64.urlsafe_b64encode(NONCE + ciphertext).decode("ascii")


def build_crypto_vectors() -> dict:
    key = bytes(range(32))
    argon2id = []
    for name, password in (
        ("ascii", PASSPHRASE),
        ("arabic_nfc", ARABIC_NFC),
        ("arabic_nfd", ARABIC_NFD),
    ):
        argon2id.append(
            {
                "name": name,
                "password": password,
                "salt": _b64(SALT),
                "key": _derive_backup_key(password, SALT, 2).hex(),
            }
        )
    aes_gcm = []
    for name, plaintext, aad in (
        ("no_aad", "plain text", None),
        ("vault_item_aad", "سر 👻", b"dotghostboard:vault:item:v2:7"),
        (
            "vault_history_aad",
            "old value",
            b"dotghostboard:vault:history:v2:7:3",
        ),
    ):
        aes_gcm.append(
            {
                "name": name,
                "key": key.hex(),
                "aad": None if aad is None else aad.decode("ascii"),
                "plaintext": plaintext,
                "token": _token(key, plaintext, aad),
            }
        )
    return {
        "format": FORMAT,
        "argon2id_profile": {
            "memory_kib": 65536,
            "iterations": 3,
            "lanes": 1,
            "length": 32,
        },
        "argon2id": argon2id,
        "vault_key_hkdf": [
            {
                "base_key": key.hex(),
                "info": "dotghostboard:vault:v2",
                "key": derive_vault_key_from_session_key(key).hex(),
            }
        ],
        "aes_gcm": aes_gcm,
    }


def build_backup_vectors() -> dict:
    v2 = _package(_encoded(_payload()), PASSPHRASE)
    v1 = _package(_encoded(_payload(version=1)), PASSPHRASE, version=1)
    minimal = {"version": 2, "items": [{}]}
    valid = [
        {
            "name": "v2",
            "passphrase": PASSPHRASE,
            "package": _b64(v2),
            "items": ITEMS,
        },
        {
            "name": "v1_legacy_pbkdf2",
            "passphrase": PASSPHRASE,
            "package": _b64(v1),
            "items": ITEMS,
        },
        {
            "name": "v1_strips_passphrase",
            "passphrase": f"  {PASSPHRASE}\n",
            "package": _b64(v1),
            "items": ITEMS,
        },
        {
            "name": "v2_missing_fields_use_defaults",
            "passphrase": PASSPHRASE,
            "package": _b64(_package(_encoded(minimal), PASSPHRASE)),
            "items": [
                {
                    "title": "",
                    "category": "generic",
                    "secret": "",
                    "history": [],
                    "expires_at": None,
                }
            ],
        },
        {
            "name": "v2_passphrase_needs_nfd",
            "passphrase": ARABIC_NFC,
            "exact_passphrase": ARABIC_NFD,
            "package": _b64(_package(_encoded(_payload()), ARABIC_NFD)),
            "items": ITEMS,
        },
    ]
    bad_item = _payload(items=[{"title": 7}])
    invalid = [
        (
            "wrong_passphrase",
            _b64(v2),
            "auth_failed",
            "wrong-passphrase-value",
        ),
        (
            "v2_passphrase_is_not_stripped",
            _b64(v2),
            "auth_failed",
            f" {PASSPHRASE}",
        ),
        (
            "tampered_ciphertext",
            _b64(_flip(v2, len(v2) - 1)),
            "auth_failed",
            PASSPHRASE,
        ),
        ("tampered_salt", _b64(_flip(v2, 5)), "auth_failed", PASSPHRASE),
        ("tampered_nonce", _b64(_flip(v2, 21)), "auth_failed", PASSPHRASE),
        ("bad_magic", _b64(_flip(v2, 0)), "bad_magic", PASSPHRASE),
        (
            "unsupported_version",
            _b64(v2[:4] + bytes([3]) + v2[5:]),
            "unsupported_version",
            PASSPHRASE,
        ),
        ("truncated", _b64(v2[:48]), "truncated", PASSPHRASE),
        (
            "invalid_json",
            _b64(_package(b"not json", PASSPHRASE)),
            "invalid_payload",
            PASSPHRASE,
        ),
        (
            "payload_version_mismatch",
            _b64(_package(_encoded(_payload(version=1)), PASSPHRASE)),
            "invalid_payload",
            PASSPHRASE,
        ),
        (
            "invalid_item_type",
            _b64(_package(_encoded(bad_item), PASSPHRASE)),
            "invalid_payload",
            PASSPHRASE,
        ),
    ]
    return {
        "format": FORMAT,
        "valid": valid,
        "invalid": [
            {
                "name": name,
                "passphrase": passphrase,
                "package": package,
                "error": error,
            }
            for name, package, error, passphrase in invalid
        ],
    }


# Synthetic samples only. Each pins one detector or tagger rule, including
# exclusions.
CLIPBOARD_SAMPLES = [
    "",
    "hello world",
    "مرحبا بالعالم",
    "-----BEGIN RSA PRIVATE KEY-----",
    "-----BEGIN PRIVATE KEY-----\nabc",
    "ghp_" + "a1" * 18,
    "github_pat_" + "a_" * 41,
    "AKIA" + "ABCD1234" * 2,
    "aws_secret_access_key = '" + "aB3/" * 10 + "'",
    "xoxb-1234567890abcdef",
    "AIza" + "a1B2c" * 7,
    "sk-" + "abc123" * 5,
    "sk-ant-" + "abc123" * 5,
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.abcdefghijklmnop",
    "api_key = 'abcdefghijklmnopqrstuvwx'",
    "password=Hunter2Example",
    'PASSWORD: "s3cretValue!"',
    "password = changeme",
    "password: at least 8 characters",
    "password=/etc/passwd/file1",
    "password=${DB_PASSWORD}",
    "password=getPass123()",
    "MY_PASSWORD=ALL_CAPS_1",
    "Tr0ub4dor&3x!Example",
    "P@ssw0rd#Example9",
    "P@ssw0rd#Example9 another",
    "one two three P@ssw0rd#Example9",
    "justlowercaseletters",
    "NoSymbolsHere12345",
    "short!A1",
    "kebab-case-identifier",
    "snake_case_identifier_1",
    "2030-01-02T03:04:05!Aa",
    "AA:BB:CC:DD:EE:FF",
    "example.com!Aa1234",
    "https://example.com/path!Aa1",
    "/usr/local/bin!Aa1234",
    "550e8400-e29b-41d4-a716-446655440000",
    "d41d8cd98f00b204e9800998ecf8427e",
    "person@example.com",
    "main.py:42",
    "call(argument)!Aa12345",
    "see https://example.com/a and person@example.com",
    "server at 192.168.1.10 and 2001:0db8:85a3:0000:8a2e:0370:7334",
    "/home/user/project/file.txt",
    "C:\\Users\\Example\\file.txt",
    '{"key": "value", "list": [1, 2]}',
    "[1, 2, 3]",
    "{not json}",
    "def main():\n    return compute_the_value(1, 2, 3)\n",
    "function run() {\n  const value = compute();\n  return value;\n}",
    "aB3xY9qZ7mN2pL5kW8vR4tH6",
    "a" * 100,
    "x" * 1001 + "!A1",
]


def build_clipboard_vectors() -> dict:
    detector = SecretDetector()
    samples = []
    for text in CLIPBOARD_SAMPLES:
        match = detector.analyze(text)
        samples.append(
            {
                "text": text,
                "secret_type": match.secret_type if match else None,
                "tags": detect_tags(text),
            }
        )
    return {"format": FORMAT, "samples": samples}


def build_all() -> dict[str, str]:
    """Return each vector file name mapped to its exact text."""
    return {
        name: json.dumps(vectors, ensure_ascii=False, indent=2) + "\n"
        for name, vectors in (
            ("crypto.json", build_crypto_vectors()),
            ("vault_backup.json", build_backup_vectors()),
            ("clipboard.json", build_clipboard_vectors()),
        )
    }


def main() -> None:
    VECTOR_DIR.mkdir(parents=True, exist_ok=True)
    for name, text in build_all().items():
        (VECTOR_DIR / name).write_text(text, encoding="utf-8")
        print(f"Wrote {VECTOR_DIR / name}")


if __name__ == "__main__":
    main()
