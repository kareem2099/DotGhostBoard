"""
tests/test_totp.py
──────────────────
Built-in authenticator: RFC 4226/6238 codes, otpauth:// links, Google
Authenticator transfer codes, and 2FA accounts stored in The Vault.
"""

import base64
import json
import os
import urllib.parse

import pytest

from core.crypto import save_master_password
from core.security.totp import (
    OtpAccount,
    OtpError,
    code_for,
    decode_secret,
    format_code,
    hotp,
    looks_like_otpauth,
    parse_any,
    parse_migration,
    parse_otpauth,
    seconds_left,
    to_otpauth,
    verify,
)
from core.security.vault import VaultRepository, VaultService, init_vault_db

VECTORS = os.path.join(os.path.dirname(__file__), "vectors", "totp_v1.json")
RFC_SHA1 = b"12345678901234567890"


# ── RFC test vectors ────────────────────────────────────────────────────


def test_rfc4226_hotp_vectors():
    expected = ["755224", "287082", "359152", "969429", "338314",
                "254676", "287922", "162583", "399871", "520489"]
    assert [hotp(RFC_SHA1, c) for c in range(10)] == expected


def test_shared_vectors_match_rfc6238_and_links():
    """tests/vectors/totp_v1.json is shared with the Android app."""
    with open(VECTORS, encoding="utf-8") as fh:
        data = json.load(fh)
    assert data["version"] == 1
    for case in data["totp"]:
        account = OtpAccount(bytes.fromhex(case["secret_hex"]),
                             algorithm=case["algorithm"], digits=case["digits"],
                             period=case["period"])
        assert code_for(account, case["time"]) == case["code"], case
    for case in data["links"]:
        account = parse_otpauth(case["uri"])
        assert account.issuer == case["issuer"]
        assert account.account == case["account"]
        assert account.secret.hex() == case["secret_hex"]
        assert to_otpauth(account) == case["canonical"]
        if "time" in case:
            assert code_for(account, case["time"]) == case["code"]
        else:
            assert account.kind == "hotp" and code_for(account) == case["counter_code"]
    for case in data["invalid_links"]:
        with pytest.raises(OtpError):
            parse_otpauth(case)
    for case in data["steam"]:
        account = OtpAccount(bytes.fromhex(case["secret_hex"]), digits=5,
                             encoder="steam")
        assert code_for(account, case["time"]) == case["code"], case
    for case in data["steam_links"]:
        account = parse_otpauth(case["uri"])
        assert to_otpauth(account) == case["canonical"]
        assert code_for(account, case["time"]) == case["code"]


def test_seconds_left_and_verify_window():
    account = OtpAccount(RFC_SHA1)
    assert seconds_left(account, 59) == pytest.approx(1)
    assert seconds_left(account, 60) == pytest.approx(30)
    code = code_for(account, 1_000_000)
    assert verify(account, code, 1_000_000)
    assert verify(account, code[:3] + " " + code[3:], 1_000_000 + 30)  # one step late
    assert not verify(account, code, 1_000_000 + 90)
    assert not verify(account, "000000" if code != "000000" else "111111", 1_000_000)


def test_hotp_account_uses_stored_counter():
    account = OtpAccount(RFC_SHA1, kind="hotp", counter=4)
    assert code_for(account) == "338314"
    assert seconds_left(account) == 0


@pytest.mark.parametrize("code,expected", [
    ("482913", "482 913"), ("12345678", "1234 5678"),
    ("123456789", "123 456 789"), ("1234567", "1234 567"),
])
def test_format_code(code, expected):
    assert format_code(code) == expected


# ── Secrets and links ───────────────────────────────────────────────────


def test_decode_secret_accepts_how_sites_print_it():
    assert decode_secret("jbsw y3dp-ehpk 3pxp") == decode_secret("JBSWY3DPEHPK3PXP")
    assert decode_secret("JBSWY3DPEHPK3PXP====") == b"Hello!\xde\xad\xbe\xef"
    for bad in ("", "   ", "JBSW1DPE", "ÄBCDEFGH"):
        with pytest.raises(OtpError):
            decode_secret(bad)


def test_parse_otpauth_defaults_and_options():
    a = parse_otpauth("otpauth://totp/alice@example.com?secret=JBSWY3DPEHPK3PXP")
    assert (a.issuer, a.account, a.algorithm, a.digits, a.period) == (
        "", "alice@example.com", "SHA1", 6, 30)
    b = parse_otpauth("OTPAUTH://TOTP/Example:bob?SECRET=JBSWY3DPEHPK3PXP"
                      "&algorithm=sha256&digits=8&period=60")
    assert (b.issuer, b.account, b.algorithm, b.digits, b.period) == (
        "Example", "bob", "SHA256", 8, 60)
    # issuer parameter wins over the label prefix
    c = parse_otpauth("otpauth://totp/Old:carol?secret=JBSWY3DPEHPK3PXP&issuer=New")
    assert c.issuer == "New" and c.title == "New (carol)"
    h = parse_otpauth("otpauth://hotp/X:y?secret=JBSWY3DPEHPK3PXP&counter=7")
    assert h.kind == "hotp" and h.counter == 7


@pytest.mark.parametrize("uri", [
    "https://example.com/?secret=JBSWY3DPEHPK3PXP",
    "otpauth://totp/x?secret=JBSWY3DPEHPK3PXP&encoder=yandex",
    "otpauth://totp/x",
    "otpauth://totp/x?secret=JBSWY3DPEHPK3PXP&digits=4",
    "otpauth://totp/x?secret=JBSWY3DPEHPK3PXP&digits=eight",
    "otpauth://totp/x?secret=JBSWY3DPEHPK3PXP&algorithm=MD5",
    "otpauth://totp/x?secret=JBSWY3DPEHPK3PXP&period=0",
    "otpauth://totp/x?secret=JBSWY3DPEHPK3PXP&secret=GEZDGNBV",
    "otpauth://totp/x?secret=MFRA",                       # 2 bytes
    "otpauth://hotp/x?secret=JBSWY3DPEHPK3PXP",            # no counter
    "otpauth://totp/a%0Ab?secret=JBSWY3DPEHPK3PXP",       # control char
])
def test_parse_otpauth_rejects(uri):
    with pytest.raises(OtpError):
        parse_otpauth(uri)


def test_canonical_link_round_trips_unicode_and_spaces():
    a = OtpAccount(b"0123456789", issuer="Bank of Ägypt", account="kareem@x y",
                   algorithm="SHA512", digits=8, period=60)
    link = to_otpauth(a)
    assert link.startswith("otpauth://totp/Bank%20of%20%C3%84gypt:kareem@x%20y?")
    assert parse_otpauth(link) == a
    assert parse_otpauth(to_otpauth(OtpAccount(b"0123456789", kind="hotp",
                                               counter=9))).counter == 9


def test_secret_not_in_repr():
    assert "secret" not in repr(OtpAccount(RFC_SHA1)).lower()


def test_looks_like_otpauth():
    assert looks_like_otpauth("  otpauth://totp/x?secret=A")
    assert looks_like_otpauth("otpauth-migration://offline?data=x")
    assert not looks_like_otpauth("https://otpauth.example")


# ── Google Authenticator transfer codes ─────────────────────────────────


def _pb_varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _pb_field(number, value):
    if isinstance(value, int):
        return _pb_varint(number << 3) + _pb_varint(value)
    if isinstance(value, str):
        value = value.encode()
    return _pb_varint(number << 3 | 2) + _pb_varint(len(value)) + value


def _migration(entries, batch_size=1, batch_index=0):
    payload = b"".join(_pb_field(1, b"".join(_pb_field(k, v) for k, v in e.items()))
                       for e in entries)
    payload += _pb_field(2, 1) + _pb_field(3, batch_size) + _pb_field(4, batch_index)
    data = base64.b64encode(payload).decode()
    return "otpauth-migration://offline?data=" + urllib.parse.quote(data)


def test_parse_public_google_transfer_example():
    uri = ("otpauth-migration://offline?data=CjEKCkhlbGxvId6tvu8SGEV4YW1wbGU6YWxp"
           "Y2VAZ29vZ2xlLmNvbRoHRXhhbXBsZTAC")
    batch = parse_migration(uri)
    (account,) = batch.accounts
    assert account.issuer == "Example" and account.account == "alice@google.com"
    assert account.secret == b"Hello!\xde\xad\xbe\xef"
    assert parse_any(uri) == [account]


def test_parse_transfer_mixed_kinds_and_skips_unsupported():
    uri = _migration([
        {1: b"0123456789", 2: "GitHub:kareem", 3: "GitHub", 4: 1, 5: 1, 6: 2},
        {1: b"abcdefghij", 2: "counter", 4: 2, 5: 2, 6: 1, 7: 5},
        {1: b"zzzzzzzzzz", 2: "old", 4: 4, 5: 1, 6: 2},       # MD5
    ], batch_size=2, batch_index=1)
    batch = parse_migration(uri)
    assert (batch.batch_index, batch.batch_size, batch.skipped) == (1, 2, 1)
    gh, hot = batch.accounts
    assert (gh.issuer, gh.account, gh.kind, gh.digits) == ("GitHub", "kareem", "totp", 6)
    assert (hot.kind, hot.algorithm, hot.digits, hot.counter) == ("hotp", "SHA256", 8, 5)


@pytest.mark.parametrize("uri", [
    "otpauth-migration://online?data=AA",
    "otpauth-migration://offline",
    "otpauth-migration://offline?data=CgU",            # truncated
    "otpauth-migration://offline?data=",               # empty
])
def test_parse_transfer_rejects_damaged(uri):
    with pytest.raises(OtpError):
        parse_migration(uri)


# ── Vault storage ───────────────────────────────────────────────────────


@pytest.fixture
def vault(tmp_path, monkeypatch):
    import core.security.vault.database as vdb
    from core import crypto, storage

    vault_db = str(tmp_path / "vault.db")
    monkeypatch.setattr(crypto, "_CFG_DIR", str(tmp_path))
    monkeypatch.setattr(crypto, "_SALT_FILE", str(tmp_path / "eclipse.salt"))
    monkeypatch.setattr(crypto, "_VERIFY_FILE", str(tmp_path / "eclipse.verify"))
    monkeypatch.setattr(vdb, "VAULT_DB_PATH", vault_db)
    monkeypatch.setattr(storage, "DB_PATH", str(tmp_path / "ghost.db"))
    storage.init_db()
    init_vault_db(vault_db)
    save_master_password("MasterPass123!")
    service = VaultService(VaultRepository(vault_db))
    assert service.unlock("MasterPass123!")
    yield service
    service.lock()


GH = OtpAccount(b"0123456789", issuer="GitHub", account="kareem2099")
PYPI = OtpAccount(b"abcdefghij", issuer="PyPI", account="freerave", digits=8)


def test_accounts_are_encrypted_vault_items(vault):
    item_id = vault.authenticator.add(GH)
    (summary,) = vault.list_secrets(category="2fa")
    assert summary.id == item_id and summary.title == "GitHub (kareem2099)"
    with open(vault._repo._db_path, "rb") as fh:
        raw = fh.read()
    assert b"GitHub" not in raw and GH.secret_base32.encode() not in raw
    assert vault.get_secret(item_id) == to_otpauth(GH)
    assert vault.authenticator.current_code(item_id, 59) == code_for(GH, 59)


def test_list_sorted_search_and_duplicates(vault):
    auth = vault.authenticator
    auth.add(PYPI)
    auth.add(GH)
    assert [s.account.issuer for s in auth.accounts()] == ["GitHub", "PyPI"]
    assert [s.account.issuer for s in auth.search("free")] == ["PyPI"]
    assert auth.find_duplicate(OtpAccount(b"0123456789", issuer="github",
                                          account="KAREEM2099"))
    assert not auth.find_duplicate(OtpAccount(b"0123456789", issuer="GitLab"))
    result = auth.add_many([GH, OtpAccount(b"klmnopqrst", issuer="Google")])
    assert result.duplicates == 1 and len(result.added) == 1
    assert len(auth.accounts()) == 3


def test_cache_follows_edits_lock_and_outside_changes(vault):
    auth = vault.authenticator
    item_id = auth.add(GH)
    assert auth.rename(item_id, "GitHub", "freerave")
    assert auth.get(item_id).account == "freerave"
    # a change made through the plain secret API is picked up too
    vault.update_secret(item_id, secret_text=to_otpauth(PYPI))
    assert auth.get(item_id).issuer == "PyPI"
    vault.lock()
    assert auth.accounts() == [] and auth.current_code(item_id) is None
    assert vault.unlock("MasterPass123!")
    assert auth.get(item_id).issuer == "PyPI"


def test_unusable_items_are_skipped(vault):
    vault.add_secret("broken", "not a link", category="2fa")
    good = vault.authenticator.add(GH)
    assert [s.item_id for s in vault.authenticator.accounts()] == [good]


def test_hotp_counter_moves_forward_and_is_saved(vault):
    auth = vault.authenticator
    item_id = auth.add(OtpAccount(RFC_SHA1, kind="hotp", counter=0))
    assert auth.current_code(item_id) is None
    assert [auth.next_hotp(item_id) for _ in range(3)] == ["755224", "287082", "359152"]
    assert parse_otpauth(vault.get_secret(item_id)).counter == 3
    assert vault.count_secret_history(item_id) == 0      # counters aren't history
    assert auth.next_hotp(auth.add(GH)) is None


def test_export_links(vault):
    vault.authenticator.add(GH)
    assert vault.authenticator.export_links() == [to_otpauth(GH)]


# ── Keys saved as ordinary secrets ──────────────────────────────────────


@pytest.mark.parametrize("text,title,issuer", [
    ("JBSW Y3DP EHPK 3PXP", "vercel 2fa", "vercel"),
    ("jbswy3dpehpk3pxp", "GitHub - TOTP secret", "GitHub"),
    ("JBSWY3DPEHPK3PXP====", "2FA", "2FA"),
    ("JBSWY3DPEHPK3PXP", "pypl_2facode", "pypl"),
    ("JBSWY3DPEHPK3PXP", "insta_dotfreerave_authKey", "insta dotfreerave"),
    ("JBSWY3DPEHPK3PXP", "facebook_2fa_kareem", "facebook kareem"),
    ("otpauth://totp/Acme:me?secret=JBSWY3DPEHPK3PXP", "whatever", "Acme"),
])
def test_key_from_secret_accepts_keys(text, title, issuer):
    from core.security.vault.authenticator import key_from_secret

    account = key_from_secret(text, title)
    assert account is not None and account.issuer == issuer


@pytest.mark.parametrize("text", [
    "", "hunter2", "ABCDEFGHIJKLMNO",                    # too short
    "abcd-efgh-ijkl-mnop",                               # backup code format
    "JBSWY3DPEHPK3PXP\nGEZDGNBVGY3TQOJQ",                 # a list
    "ghp_abcdefghijklmnopqrstuvwxyz0123456789",          # GitHub token
    "0123456789abcdef0123456789abcdef",                  # hex
    "otpauth://totp/x?secret=1",                         # broken link
])
def test_key_from_secret_rejects(text):
    from core.security.vault.authenticator import key_from_secret

    assert key_from_secret(text, "2fa") is None


@pytest.mark.parametrize("title,named", [
    ("pypl_2facode", True), ("insta_dotfreerave_authKey", True),
    ("bybit 2fa key", True), ("chatgpt_password", False), ("mastodon secret", False),
])
def test_named_candidates(title, named):
    from core.security.vault.authenticator import _OTP_WORDS

    assert bool(_OTP_WORDS.search(title)) is named


def test_candidates_convert_and_dismiss(vault):
    auth = vault.authenticator
    vercel = vault.add_secret("vercel 2fa", "JBSW Y3DP EHPK 3PXP")
    other = vault.add_secret("mastodon secret", "GEZDGNBVGY3TQOJQ", category="token")
    vault.add_secret("npm pass", "MFRGGZDFMZTWQ2LK", category="password")
    vault.add_secret("codes", "abcd-efgh\nijkl-mnop")
    auth.add(OtpAccount(b"klmnopqrst", issuer="Dup"))
    vault.add_secret("dup copy", OtpAccount(b"klmnopqrst").secret_base32)
    found = auth.candidates()
    assert [(c.item_id, c.named) for c in found] == [(vercel, True), (other, False)]

    assert auth.convert(vercel, found[0].account)
    assert vault.list_secrets(category="2fa")[0].title in ("vercel", "Dup")
    assert auth.get(vercel).issuer == "vercel"
    history = vault.get_secret_history(vercel)
    assert history[0]["plaintext"] == "JBSW Y3DP EHPK 3PXP"   # original kept
    assert [c.item_id for c in auth.candidates()] == [other]

    auth.dismiss([other])
    assert auth.candidates() == []
    vault.lock()
    assert auth.candidates() == []
    assert vault.unlock("MasterPass123!")
    assert auth.candidates() == []                           # dismissal persists
