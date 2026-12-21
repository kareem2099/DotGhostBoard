"""
tests/test_otp_import.py
────────────────────────
2FA imports: other apps' export files, QR images, and the clipboard
detector for otpauth links.
"""

import base64
import io
import json
import os

import pytest
import qrcode
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from PIL import Image

from core.security import qr_scan
from core.security.detector import SecretDetector
from core.security.otp_import import (
    PasswordRequired,
    WrongPassword,
    parse_export,
)
from core.security.totp import OtpError

AEGIS_ENTRIES = {
    "version": 3,
    "entries": [
        {"type": "totp", "uuid": "1", "name": "kareem2099", "issuer": "GitHub",
         "info": {"secret": "JBSWY3DPEHPK3PXP", "algo": "SHA1", "digits": 6,
                  "period": 30}},
        {"type": "hotp", "uuid": "2", "name": "bank", "issuer": "Bank",
         "info": {"secret": "GEZDGNBVGY3TQOJQ", "algo": "SHA256", "digits": 8,
                  "counter": 4}},
        {"type": "steam", "uuid": "3", "name": "gamer", "issuer": "Steam",
         "info": {"secret": "GEZDGNBVGY3TQOJQ", "algo": "SHA1", "digits": 5,
                  "period": 30}},
    ],
    "groups": [],
}


def aegis_encrypted(password: str) -> bytes:
    """An encrypted Aegis vault built the way docs/vault.md describes."""
    master = os.urandom(32)
    salt = os.urandom(32)
    derived = Scrypt(salt=salt, length=32, n=2 ** 14, r=8, p=1).derive(password.encode())
    slot_nonce = os.urandom(12)
    sealed_key = AESGCM(derived).encrypt(slot_nonce, master, None)
    db_nonce = os.urandom(12)
    sealed_db = AESGCM(master).encrypt(db_nonce, json.dumps(AEGIS_ENTRIES).encode(), None)
    doc = {
        "version": 1,
        "header": {
            "slots": [
                {"type": 2, "uuid": "bio", "key": "00" * 32,
                 "key_params": {"nonce": "00" * 12, "tag": "00" * 16}},
                {"type": 1, "uuid": "pw", "key": sealed_key[:-16].hex(),
                 "key_params": {"nonce": slot_nonce.hex(), "tag": sealed_key[-16:].hex()},
                 "n": 2 ** 14, "r": 8, "p": 1, "salt": salt.hex(), "repaired": True},
            ],
            "params": {"nonce": db_nonce.hex(), "tag": sealed_db[-16:].hex()},
        },
        "db": base64.b64encode(sealed_db[:-16]).decode(),
    }
    return json.dumps(doc).encode()


TWOFAS_SERVICES = [
    {"name": "Discord", "secret": "JBSWY3DPEHPK3PXP",
     "otp": {"account": "freerave", "digits": 6, "period": 30,
             "algorithm": "SHA1", "tokenType": "TOTP"}},
    {"name": "Old", "secret": "GEZDGNBVGY3TQOJQ",
     "otp": {"account": "x", "tokenType": "HOTP", "counter": 2, "digits": 6}},
    {"name": "Steam", "secret": "GEZDGNBVGY3TQOJQ", "otp": {"tokenType": "STEAM"}},
    {"name": "Yandex", "secret": "GEZDGNBVGY3TQOJQ", "otp": {"tokenType": "YAOTP"}},
]


def twofas_encrypted(password: str) -> bytes:
    salt, iv = os.urandom(256), os.urandom(12)
    key = PBKDF2HMAC(hashes.SHA256(), 32, salt, 10_000).derive(password.encode())
    data = AESGCM(key).encrypt(iv, json.dumps(TWOFAS_SERVICES).encode(), None)
    blob = ":".join(base64.b64encode(p).decode() for p in (data, salt, iv))
    return json.dumps({"services": [], "servicesEncrypted": blob,
                       "schemaVersion": 4}).encode()


# ── Export files ────────────────────────────────────────────────────────


def test_aegis_plain_export():
    doc = {"version": 1, "header": {"slots": None, "params": None}, "db": AEGIS_ENTRIES}
    result = parse_export(json.dumps(doc).encode())
    assert result.app == "Aegis"
    gh, bank, steam = result.accounts
    assert (gh.issuer, gh.account, gh.kind) == ("GitHub", "kareem2099", "totp")
    assert (bank.kind, bank.algorithm, bank.digits, bank.counter) == ("hotp", "SHA256", 8, 4)
    assert (steam.issuer, steam.is_steam, steam.digits) == ("Steam", True, 5)
    assert result.skipped == []


def test_aegis_encrypted_export_needs_the_right_password():
    data = aegis_encrypted("correct horse")
    with pytest.raises(PasswordRequired):
        parse_export(data)
    with pytest.raises(WrongPassword):
        parse_export(data, "wrong")
    result = parse_export(data, "correct horse")
    assert [a.issuer for a in result.accounts] == ["GitHub", "Bank", "Steam"]


def test_aegis_refuses_absurd_scrypt_cost():
    doc = json.loads(aegis_encrypted("pw"))
    doc["header"]["slots"][1]["n"] = 2 ** 30
    with pytest.raises(WrongPassword):
        parse_export(json.dumps(doc).encode(), "pw")


def test_twofas_plain_and_encrypted():
    plain = parse_export(json.dumps({"services": TWOFAS_SERVICES,
                                     "schemaVersion": 4}).encode())
    discord, old, steam = plain.accounts
    assert (discord.issuer, discord.account) == ("Discord", "freerave")
    assert (old.kind, old.counter) == ("hotp", 2)
    assert steam.is_steam
    assert len(plain.skipped) == 1 and "YAOTP" in plain.skipped[0]
    data = twofas_encrypted("pw123")
    with pytest.raises(PasswordRequired):
        parse_export(data)
    with pytest.raises(WrongPassword):
        parse_export(data, "nope")
    assert len(parse_export(data, "pw123").accounts) == 3


def test_bitwarden_export():
    doc = {"encrypted": False, "items": [
        {"name": "GitHub", "login": {"username": "kareem",
                                     "totp": "otpauth://totp/GitHub:kareem?secret=JBSWY3DPEHPK3PXP"}},
        {"name": "PyPI", "login": {"username": "freerave", "totp": "GEZD GNBV GY3T QOJQ"}},
        {"name": "Steam", "login": {"totp": "steam://ABCDEFGH"}},
        {"name": "No 2FA", "login": {"username": "a", "password": "b"}},
    ]}
    result = parse_export(json.dumps(doc).encode())
    assert [(a.issuer, a.account) for a in result.accounts] == [
        ("GitHub", "kareem"), ("PyPI", "freerave"), ("Steam", "")]
    assert result.accounts[2].is_steam and result.skipped == []
    with pytest.raises(OtpError):
        parse_export(json.dumps({"encrypted": True, "data": "x"}).encode())


def test_text_export_and_junk():
    text = ("# andOTP plain export\n"
            "otpauth://totp/A:one?secret=JBSWY3DPEHPK3PXP\n"
            "  'otpauth://totp/B:two?secret=GEZDGNBVGY3TQOJQ',\n"
            "otpauth://totp/bad?secret=1\n")
    result = parse_export(text.encode())
    assert [a.issuer for a in result.accounts] == ["A", "B"] and len(result.skipped) == 1
    for junk in (b"hello", b"\xff\xfe\x00binary", b'{"foo": 1}'):
        with pytest.raises(OtpError):
            parse_export(junk)


# ── QR images ───────────────────────────────────────────────────────────


LINK = "otpauth://totp/GitHub:kareem2099?secret=JBSWY3DPEHPK3PXP&issuer=GitHub"


def qr_image(text: str, size: int = 300) -> Image.Image:
    canvas = Image.new("RGB", (size * 2, size), "white")
    canvas.paste(qrcode.make(text).get_image().convert("RGB").resize((size, size)),
                 (size // 2, 0))
    return canvas


def test_decode_qr_from_pil_qimage_and_file(tmp_path, qapp):
    from PyQt6.QtGui import QImage

    image = qr_image(LINK)
    assert qr_scan.decode_texts(image) == [LINK]
    path = tmp_path / "qr.png"
    image.save(path)
    assert qr_scan.decode_texts(str(path)) == [LINK]
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    assert qr_scan.decode_texts(QImage.fromData(buf.getvalue(), "PNG")) == [LINK]
    assert qr_scan.decode_texts(Image.new("L", (200, 200), 255)) == []


def test_accounts_from_texts_explains_skips():
    accounts, problems = qr_scan.accounts_from_texts(
        [LINK, "https://example.com", "otpauth://totp/x?secret=1"])
    assert [a.issuer for a in accounts] == ["GitHub"]
    assert len(problems) == 2 and "isn't a 2FA code" in problems[0]


def test_qr_unavailable(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "zxingcpp":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    assert not qr_scan.available()
    with pytest.raises(qr_scan.QrUnavailable):
        qr_scan.decode_texts(qr_image(LINK))


def test_wipe_file(tmp_path):
    path = tmp_path / "capture.png"
    path.write_bytes(b"secret qr")
    qr_scan.wipe_file(str(path))
    assert not path.exists()
    qr_scan.wipe_file(str(path))          # already gone: no error


# ── Clipboard detector ──────────────────────────────────────────────────


@pytest.mark.parametrize("text,secret", [
    (LINK, True),
    ("otpauth-migration://offline?data=CjEKCkhlbGxv", True),
    ("Setup link: otpauth://totp/x?issuer=A&secret=JBSW", True),
    ("otpauth://totp/x?issuer=A", False),
    ("read about otpauth:// links", False),
])
def test_detector_flags_otp_setup_links(text, secret):
    match = SecretDetector().analyze(text)
    assert (match is not None and match.secret_type == "otp_secret_uri") is secret
