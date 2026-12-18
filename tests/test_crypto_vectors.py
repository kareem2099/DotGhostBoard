"""The shared vectors must describe what the desktop's production code does."""

import base64
import json
from pathlib import Path

import pytest

from core.crypto import decrypt, derive_vault_key_from_session_key
from core.security.passwords import derive_password_key
from core.security.vault.backup import decrypt_vault_package
from scripts.generate_test_vectors import build_all

VECTOR_DIR = Path(__file__).parent / "vectors"
CRYPTO = json.loads((VECTOR_DIR / "crypto.json").read_text(encoding="utf-8"))
BACKUP = json.loads(
    (VECTOR_DIR / "vault_backup.json").read_text(encoding="utf-8")
)

ERROR_MESSAGES = {
    "truncated": "truncated",
    "bad_magic": "not a DotGhostBoard",
    "unsupported_version": "Unsupported",
    "auth_failed": "Incorrect passphrase",
    "invalid_payload": "(?i)invalid",
}


def _by_name(vectors):
    return pytest.mark.parametrize(
        "vector", vectors, ids=[v["name"] for v in vectors]
    )


def _normalized(item):
    return {
        "title": item.get("title", ""),
        "category": item.get("category", "generic"),
        "secret": item.get("secret", ""),
        "history": item.get("history", []),
        "expires_at": item.get("expires_at"),
    }


def test_committed_vectors_match_generator():
    for name, text in build_all().items():
        assert (VECTOR_DIR / name).read_text(encoding="utf-8") == text


@_by_name(CRYPTO["argon2id"])
def test_argon2id(vector):
    config = {
        "algorithm": "argon2id",
        "memory_kib": CRYPTO["argon2id_profile"]["memory_kib"],
        "iterations": CRYPTO["argon2id_profile"]["iterations"],
        "lanes": CRYPTO["argon2id_profile"]["lanes"],
        "salt": vector["salt"],
    }
    assert (
        derive_password_key(vector["password"], config).hex() == vector["key"]
    )


def test_vault_key_hkdf():
    for vector in CRYPTO["vault_key_hkdf"]:
        derived = derive_vault_key_from_session_key(
            bytes.fromhex(vector["base_key"])
        )
        assert derived.hex() == vector["key"]


@_by_name(CRYPTO["aes_gcm"])
def test_aes_gcm(vector):
    aad = None if vector["aad"] is None else vector["aad"].encode("ascii")
    assert (
        decrypt(vector["token"], bytes.fromhex(vector["key"]), aad)
        == vector["plaintext"]
    )


@_by_name(BACKUP["valid"])
def test_valid_backup(vector):
    passphrase = vector.get("exact_passphrase", vector["passphrase"])
    payload = decrypt_vault_package(
        base64.b64decode(vector["package"]), passphrase
    )
    assert [_normalized(item) for item in payload["items"]] == vector["items"]


def test_desktop_requires_exact_passphrase_encoding():
    vector = next(
        v for v in BACKUP["valid"] if v["name"] == "v2_passphrase_needs_nfd"
    )
    with pytest.raises(ValueError, match=ERROR_MESSAGES["auth_failed"]):
        decrypt_vault_package(
            base64.b64decode(vector["package"]), vector["passphrase"]
        )


@_by_name(BACKUP["invalid"])
def test_invalid_backup(vector):
    with pytest.raises(ValueError, match=ERROR_MESSAGES[vector["error"]]):
        decrypt_vault_package(
            base64.b64decode(vector["package"]), vector["passphrase"]
        )
