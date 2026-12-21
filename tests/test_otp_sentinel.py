"""
tests/test_otp_sentinel.py
──────────────────────────
v2.2.0 Sentinel 2FA: Steam Guard codes, favorites, the password check before
secrets leave the app, the encrypted Aegis export, and the coverage check.
"""

import base64
import json
import os
import stat

import pytest

from core.crypto import save_master_password
from core.security.otp_export import build_aegis_export, write_private_file
from core.security.otp_import import WrongPassword, parse_export
from core.security.totp import (
    OtpAccount,
    OtpError,
    code_for,
    format_code,
    parse_otpauth,
    steam_code,
    to_otpauth,
    verify,
)
from core.security.vault import VaultRepository, VaultService, init_vault_db
from core.security.vault.otp_coverage import is_backup_codes, same_site, site_key

GH = OtpAccount(b"0123456789", issuer="GitHub", account="kareem2099")
STEAM = OtpAccount(b"superdupersecret", issuer="Steam", account="gamer",
                   digits=5, encoder="steam")
BANK = OtpAccount(b"12345678901234567890", issuer="Bank", account="card",
                  kind="hotp", counter=7, digits=8, algorithm="SHA256")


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


@pytest.fixture
def controller(vault, qapp):
    from ui.vault.vault_controller import VaultController

    ctl = VaultController(vault_service=vault)
    yield ctl
    ctl.lock(wipe_clipboard=False)


# ── Steam Guard ─────────────────────────────────────────────────────────


def test_steam_codes_match_published_vectors():
    # ValvePython/steam tests: generate_twofactor_code_for_time
    assert steam_code(b"superdupersecret", 3000030 // 30) == "YRGQJ"
    assert steam_code(b"superdupersecret", 3000029 // 30) == "94R9D"
    assert code_for(STEAM, 3000030) == "YRGQJ"
    assert format_code("YRGQJ") == "YRGQJ"


def test_steam_link_round_trip_and_aegis_style_link():
    link = to_otpauth(STEAM)
    assert "encoder=steam" in link and "digits=5" in link
    assert parse_otpauth(link) == STEAM
    aegis = f"otpauth://steam/Steam:gamer?secret={STEAM.secret_base32}&issuer=Steam"
    assert parse_otpauth(aegis) == STEAM


def test_steam_verify_ignores_case_and_rejects_bad_settings():
    assert verify(STEAM, "yrgqj", now=3000030)
    assert not verify(STEAM, "AAAAA", now=3000030)
    with pytest.raises(OtpError):
        OtpAccount(b"superdupersecret", digits=6, encoder="steam")
    with pytest.raises(OtpError):
        OtpAccount(b"superdupersecret", digits=5)
    with pytest.raises(OtpError):
        parse_otpauth(f"otpauth://totp/x?secret={GH.secret_base32}&encoder=yandex")


def test_steam_imports_from_aegis_2fas_bitwarden_and_mafile():
    secret = STEAM.secret_base32
    aegis = {"header": {"slots": None, "params": None}, "db": {"entries": [
        {"type": "steam", "name": "gamer", "issuer": "Steam",
         "info": {"secret": secret, "algo": "SHA1", "digits": 5, "period": 30}}]}}
    assert parse_export(json.dumps(aegis).encode()).accounts == [STEAM]

    twofas = {"services": [{"name": "Steam", "secret": secret,
                            "otp": {"tokenType": "STEAM", "account": "gamer"}}]}
    assert parse_export(json.dumps(twofas).encode()).accounts == [STEAM]

    bitwarden = {"items": [{"name": "Steam", "login": {
        "username": "gamer", "totp": f"steam://{secret}"}}]}
    assert parse_export(json.dumps(bitwarden).encode()).accounts == [STEAM]

    mafile = {"account_name": "gamer", "identity_secret": "x",
              "shared_secret": base64.b64encode(b"superdupersecret").decode()}
    assert parse_export(json.dumps(mafile).encode()).accounts == [STEAM]


def test_encrypted_mafile_explains_what_to_do():
    with pytest.raises(OtpError, match="encrypted"):
        parse_export(json.dumps({"account_name": "gamer",
                                 "identity_secret": "x"}).encode())


# ── Favorites ───────────────────────────────────────────────────────────


def test_favorites_come_first_and_survive_relock(vault):
    auth = vault.authenticator
    gh, steam = auth.add(GH), auth.add(STEAM)
    assert [s.item_id for s in auth.accounts()] == [gh, steam]
    assert auth.set_favorite(steam, True)
    assert [(s.item_id, s.favorite) for s in auth.accounts()] == [
        (steam, True), (gh, False)]
    vault.lock()
    assert vault.unlock("MasterPass123!")
    assert vault.authenticator.accounts()[0].item_id == steam
    assert vault.authenticator.set_favorite(steam, False)
    assert not vault.authenticator.favorites()
    assert not vault.authenticator.set_favorite(9999, True)


def test_deleted_favorites_are_dropped(vault):
    auth = vault.authenticator
    gh, steam = auth.add(GH), auth.add(STEAM)
    auth.set_favorite(gh, True)
    vault.delete_secret(gh)
    auth.clear()
    auth.set_favorite(steam, True)
    assert auth.favorites() == {steam}


# ── Password check ──────────────────────────────────────────────────────


def test_confirm_password_checks_without_relocking(vault):
    assert vault.confirm_password("MasterPass123!")
    assert not vault.confirm_password("wrong")
    assert not vault.confirm_password("")
    assert vault.is_unlocked
    vault.lock()
    assert not vault.confirm_password("MasterPass123!")


def test_controller_grace_period_and_lock_after_three_wrong(controller):
    assert not controller.recently_confirmed()
    assert controller.confirm_password("MasterPass123!")
    assert controller.recently_confirmed()
    controller.lock(wipe_clipboard=False)
    assert not controller.recently_confirmed()
    assert controller.service.unlock("MasterPass123!")
    assert not controller.confirm_password("a")
    assert not controller.confirm_password("b")
    assert controller.is_unlocked and controller.confirm_tries_left == 1
    assert not controller.confirm_password("c")
    assert not controller.is_unlocked


def test_qr_needs_password(controller, monkeypatch):
    from ui.vault import confirm_password as cp

    asked = []

    class Refuse:
        def __init__(self, ctl, reason, parent):
            asked.append(reason)

        def exec(self):
            return 0

        def move(self, *_a):
            pass

        def pos(self):
            return None

        def deleteLater(self):
            pass

    assert not cp.require_password(controller, "why", dialog_cls=Refuse)
    assert asked == ["why"]
    controller.confirm_password("MasterPass123!")
    assert cp.require_password(controller, "again", dialog_cls=Refuse)
    assert asked == ["why"]          # inside the grace period: not asked again


# ── Export ──────────────────────────────────────────────────────────────


def test_export_round_trips_through_the_aegis_importer():
    data = build_aegis_export([GH, STEAM, BANK], "correct horse")
    doc = json.loads(data)
    assert doc["version"] == 1 and isinstance(doc["db"], str)
    assert GH.secret_base32 not in data.decode()
    assert parse_export(data, "correct horse").accounts == [GH, STEAM, BANK]
    with pytest.raises(WrongPassword):
        parse_export(data, "wrong horse")


def test_export_refuses_short_password_and_nothing_to_export():
    with pytest.raises(OtpError):
        build_aegis_export([GH], "short")
    with pytest.raises(OtpError):
        build_aegis_export([], "long enough")


def test_export_file_is_private(tmp_path):
    path = str(tmp_path / "out.json")
    write_private_file(path, b"{}")
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert not os.path.exists(path + ".part")


def test_controller_export_writes_every_account(controller, tmp_path):
    auth = controller.service.authenticator
    auth.add(GH)
    steam = auth.add(STEAM)
    auth.set_favorite(steam, True)
    path = str(tmp_path / "2fa.json")
    assert controller.export_otp_accounts(path, "correct horse") == 2
    with open(path, "rb") as handle:
        result = parse_export(handle.read(), "correct horse")
    assert result.accounts == [STEAM, GH]
    with open(path) as handle:
        assert json.load(handle)["header"]["slots"][0]["n"] == 2 ** 15


def test_export_flow_asks_vault_password_first(controller, qapp, monkeypatch):
    from ui.vault.otp_tools import export_otp_accounts

    controller.service.authenticator.add(GH)
    steps = []
    count = export_otp_accounts(
        None, controller,
        confirm=lambda: steps.append("confirm") or False,
        ask_password=lambda: steps.append("password") or "x" * 8,
        ask_path=lambda: steps.append("path") or "")
    assert count == 0 and steps == ["confirm"]


# ── Coverage ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("name,url,key", [
    ("GitHub (me@x.com)", "", "github"),
    ("github.com", "", "github"),
    ("Anything", "https://www.github.com/login", "github"),
    ("GitHub backup codes", "", "github"),
    ("accounts.google.com", "", "google"),
    ("Gmail", "", "google"),
    ("bbc.co.uk", "", "bbc"),
    ("npmjs.com", "", "npm"),
    ("Vercel 2FA", "", "vercel"),
])
def test_site_key(name, url, key):
    assert site_key(name, url) == key


def test_same_site_and_backup_titles():
    assert same_site("google", "googlecloud")
    assert not same_site("x", "xbox")
    assert not same_site("", "")
    assert is_backup_codes("GitHub recovery codes", "note")
    assert is_backup_codes("Discord backup-codes", "generic")
    assert not is_backup_codes("GitHub", "note")
    assert not is_backup_codes("Steam backup codes", "2fa")


def test_coverage_finds_gaps_links_cards_and_hides(vault):
    auth = vault.authenticator
    gh = auth.add(GH)
    steam = auth.add(STEAM)
    gh_pw = vault.add_secret("github.com", "hunter2", category="password")
    vault.add_secret("GitHub backup codes", "aaaa-bbbb\ncccc-dddd", category="note")
    vault.add_secret("Netflix", "pw\nusername: me\nurl: https://www.netflix.com/login",
                     category="password")
    vault.add_secret("npm token", "npm_xxx", category="token")
    cov = auth.coverage()
    assert [s.name for s in cov.missing_2fa] == ["Netflix"]
    assert [s.name for s in cov.missing_backup_codes] == ["Steam"]
    site = cov.for_otp(gh)
    assert site.passwords == [gh_pw] and site.backup_codes
    assert cov.for_otp(steam).passwords == []
    assert cov.attention_count == 2

    auth.hide_from_coverage([cov.missing_2fa[0].key])
    assert auth.coverage().missing_2fa == []
    vault.lock()
    assert auth.coverage().sites == ()
