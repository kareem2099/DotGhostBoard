"""
Updater: verified, resumable downloads and safe installs.

The network is a fake opener that serves a byte string and can stall,
drop the connection, ignore Range or answer with HTTP errors.
"""

import errno
import hashlib
import os
import shutil
import subprocess
import sys
import time
import urllib.error
from email.message import Message
from pathlib import Path

import pytest

from core import updater
from core.updater import (
    UpdateCancelled,
    UpdateDiskError,
    UpdateIntegrityError,
    UpdateNetworkError,
    UpdateSignatureError,
    clean_updates_dir,
    deb_install_command,
    download_update,
    fetch_verified_checksum,
    parse_sha256sums,
    plan_update,
    replace_appimage,
    schedule_restart,
    verify_release_signature,
)

FIXTURES = Path(__file__).parent / "fixtures" / "updater"
RELEASE = "https://github.com/kareem2099/DotGhostBoard/releases/download/v9.9.9/"
ASSET = RELEASE + "dotghostboard_9.9.9_amd64.deb"
PAYLOAD = os.urandom(300_000)
PAYLOAD_SHA = hashlib.sha256(PAYLOAD).hexdigest()


# ════════════════════════════════════════════
# A fake HTTP server
# ════════════════════════════════════════════


class _Response:
    def __init__(self, body: bytes, status: int, headers: dict, plan: dict):
        self._body = body
        self._pos = 0
        self.status = status
        self._headers = headers
        self._plan = plan

    def getheader(self, name, default=None):
        return self._headers.get(name, default)

    def read(self, n=-1):
        stall_at = self._plan.get("stall_at")
        if stall_at is not None and self._pos >= stall_at:
            self._plan["stall_at"] = None
            raise TimeoutError("The read operation timed out")
        close_at = self._plan.get("close_at")
        if close_at is not None and self._pos >= close_at:
            self._plan["close_at"] = None
            return b""
        end = len(self._body) if n < 0 else min(len(self._body), self._pos + n)
        if stall_at is not None:
            end = min(end, stall_at)
        if close_at is not None:
            end = min(end, close_at)
        chunk = self._body[self._pos:end]
        self._pos = end
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeServer:
    """Serves {url: bytes}. `plan` tweaks how the next responses behave."""

    def __init__(self, files: dict[str, bytes]):
        self.files = files
        self.requests: list[tuple[str, str | None]] = []
        self.ignore_range = False
        self.errors: list[BaseException] = []   # raised by the next opens
        self.plans: list[dict] = []             # per-response stall/close
        self.wrong_start = False

    def __call__(self, req, timeout=None):
        url = req.full_url
        rng = req.get_header("Range")
        self.requests.append((url, rng))
        if self.errors:
            raise self.errors.pop(0)
        body = self.files[url]
        plan = self.plans.pop(0) if self.plans else {}
        if rng and not self.ignore_range:
            start = int(rng.split("=")[1].rstrip("-"))
            if start >= len(body):
                headers = Message()
                headers["Content-Range"] = f"bytes */{len(body)}"
                raise urllib.error.HTTPError(url, 416, "Range Not Satisfiable",
                                             headers, None)
            shown = start + 1 if self.wrong_start else start
            return _Response(
                body[start:], 206,
                {"Content-Range": f"bytes {shown}-{len(body) - 1}/{len(body)}",
                 "Content-Length": str(len(body) - start)},
                {k: (v - start if v is not None else None) for k, v in plan.items()},
            )
        return _Response(body, 200, {"Content-Length": str(len(body))}, plan)


def _get(server, tmp_path, **kw):
    out = tmp_path / "updates" / "update.deb"
    kw.setdefault("expected_sha256", PAYLOAD_SHA)
    return out, download_update(
        ASSET, str(out), opener=server, sleep=lambda _s: None, **kw
    )


# ════════════════════════════════════════════
# Downloading
# ════════════════════════════════════════════


def test_download_verifies_and_renames(tmp_path):
    server = FakeServer({ASSET: PAYLOAD})
    seen = []
    out, path = _get(server, tmp_path,
                     progress_callback=lambda p, d, t: seen.append((p, d, t)))
    assert path == str(out)
    assert out.read_bytes() == PAYLOAD
    assert not Path(str(out) + ".part").exists()
    assert seen[-1] == (100, len(PAYLOAD), len(PAYLOAD))
    assert oct(out.stat().st_mode & 0o777) == "0o600"


def test_stalled_read_resumes_with_range(tmp_path):
    """The bug users hit: the read times out near the end of the file."""
    server = FakeServer({ASSET: PAYLOAD})
    server.plans = [{"stall_at": len(PAYLOAD) - 15_000}]
    statuses = []
    out, _ = _get(server, tmp_path, status_callback=statuses.append)
    assert out.read_bytes() == PAYLOAD
    assert server.requests[1] == (ASSET, f"bytes={len(PAYLOAD) - 15_000}-")
    assert any("Connection interrupted" in s for s in statuses)


def test_connection_closed_early_resumes(tmp_path):
    server = FakeServer({ASSET: PAYLOAD})
    server.plans = [{"close_at": 100_000}]
    out, _ = _get(server, tmp_path)
    assert out.read_bytes() == PAYLOAD
    assert server.requests[1][1] == "bytes=100000-"


def test_server_ignoring_range_restarts_cleanly(tmp_path):
    server = FakeServer({ASSET: PAYLOAD})
    server.plans = [{"stall_at": 50_000}]
    server.ignore_range = True
    out, _ = _get(server, tmp_path)
    assert out.read_bytes() == PAYLOAD  # not 50 KB of duplicated bytes


def test_wrong_resume_offset_is_rejected(tmp_path):
    server = FakeServer({ASSET: PAYLOAD})
    server.plans = [{"stall_at": 50_000}]
    server.wrong_start = True
    with pytest.raises(UpdateIntegrityError, match="wrong place"):
        _get(server, tmp_path)


def test_checksum_mismatch_deletes_the_file(tmp_path):
    server = FakeServer({ASSET: PAYLOAD})
    with pytest.raises(UpdateIntegrityError, match="signed SHA-256"):
        _get(server, tmp_path, expected_sha256="0" * 64)
    assert not list((tmp_path / "updates").iterdir())


def test_damaged_leftover_part_is_downloaded_again(tmp_path):
    out = tmp_path / "updates" / "update.deb"
    out.parent.mkdir()
    Path(str(out) + ".part").write_bytes(b"garbage" * 1000)
    server = FakeServer({ASSET: PAYLOAD})
    statuses = []
    _get(server, tmp_path, status_callback=statuses.append)
    assert out.read_bytes() == PAYLOAD
    assert any("damaged" in s for s in statuses)


def test_complete_leftover_part_is_not_downloaded_again(tmp_path):
    out = tmp_path / "updates" / "update.deb"
    out.parent.mkdir()
    Path(str(out) + ".part").write_bytes(PAYLOAD)
    server = FakeServer({ASSET: PAYLOAD})
    _get(server, tmp_path)
    assert out.read_bytes() == PAYLOAD
    assert len(server.requests) == 1  # one 416, no second transfer


def test_repeated_stalls_give_up_and_keep_the_part(tmp_path):
    server = FakeServer({ASSET: PAYLOAD})
    server.plans = [{"close_at": 80_000}]
    calls = {"n": 0}

    def opener(req, timeout=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return server(req, timeout)
        raise TimeoutError("The read operation timed out")

    out = tmp_path / "updates" / "update.deb"
    with pytest.raises(UpdateNetworkError, match="kept stopping") as exc:
        download_update(ASSET, str(out), opener=opener,
                        expected_sha256=PAYLOAD_SHA, sleep=lambda _s: None)
    assert "15 s" in str(exc.value)
    assert Path(str(out) + ".part").stat().st_size == 80_000
    assert calls["n"] == 1 + updater.MAX_STALLS


def test_client_error_fails_without_retries(tmp_path):
    server = FakeServer({ASSET: PAYLOAD})
    server.errors = [urllib.error.HTTPError(ASSET, 404, "Not Found", Message(), None)]
    with pytest.raises(UpdateNetworkError, match="404"):
        _get(server, tmp_path)
    assert len(server.requests) == 1


def test_server_errors_are_retried(tmp_path):
    server = FakeServer({ASSET: PAYLOAD})
    server.errors = [
        urllib.error.HTTPError(ASSET, 503, "Unavailable", Message(), None),
        urllib.error.URLError("temporary failure in name resolution"),
    ]
    out, _ = _get(server, tmp_path)
    assert out.read_bytes() == PAYLOAD


def test_disk_full_is_reported_as_disk_error(tmp_path, monkeypatch):
    server = FakeServer({ASSET: PAYLOAD})
    real_open = open

    def full_disk_open(path, mode="r", *a, **kw):
        if str(path).endswith(".part") and ("w" in mode or "a" in mode):
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_open(path, mode, *a, **kw)

    monkeypatch.setattr("builtins.open", full_disk_open)
    with pytest.raises(UpdateDiskError, match="Not enough disk space"):
        _get(server, tmp_path)


def test_cancel_stops_and_keeps_the_part(tmp_path):
    server = FakeServer({ASSET: PAYLOAD})

    class CancelAfterFirstChunk:
        calls = 0

        def is_set(self):
            self.calls += 1
            return self.calls > 3

    with pytest.raises(UpdateCancelled):
        _get(server, tmp_path, cancel_event=CancelAfterFirstChunk())
    part = tmp_path / "updates" / "update.deb.part"
    assert 0 < part.stat().st_size < len(PAYLOAD)


@pytest.mark.parametrize("url", [
    "http://github.com/kareem2099/DotGhostBoard/releases/download/v1/x.deb",
    "https://github.com/someone/else/releases/download/v1/x.deb",
    "https://evil.example/kareem2099/DotGhostBoard/releases/download/v1/x.deb",
])
def test_only_this_repositorys_release_urls(url, tmp_path):
    with pytest.raises(UpdateSignatureError):
        download_update(url, str(tmp_path / "x"), expected_sha256=PAYLOAD_SHA)


def test_a_digest_is_required(tmp_path):
    with pytest.raises(UpdateIntegrityError):
        download_update(ASSET, str(tmp_path / "x"), expected_sha256="")


def test_clean_updates_dir_keeps_the_current_part(tmp_path, monkeypatch):
    tmp_path = tmp_path / "updates"
    tmp_path.mkdir()
    monkeypatch.setattr(updater, "UPDATES_DIR", str(tmp_path))
    (tmp_path / "old.deb").write_bytes(b"x")
    (tmp_path / "new.deb.part").write_bytes(b"y")
    (tmp_path / "dotghostboard_install.sh").write_text("#!/bin/sh\n")
    clean_updates_dir(keep=(str(tmp_path / "new.deb.part"),))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["new.deb.part"]


# ════════════════════════════════════════════
# Signed checksums
# ════════════════════════════════════════════

needs_gpgv = pytest.mark.skipif(
    not (shutil.which("gpgv") or shutil.which("gpgv2")), reason="gpgv not installed"
)
SUMS = (FIXTURES / "SHA256SUMS").read_bytes()
SUMS_SIG = (FIXTURES / "SHA256SUMS.asc").read_bytes()


@needs_gpgv
def test_real_release_signature_verifies():
    verify_release_signature(SUMS, SUMS_SIG)


@needs_gpgv
def test_tampered_checksums_are_rejected():
    tampered = SUMS.replace(b"b87ecfe1", b"00000000")
    with pytest.raises(UpdateSignatureError, match="not signed"):
        verify_release_signature(tampered, SUMS_SIG)


@needs_gpgv
@pytest.mark.skipif(not shutil.which("gpg"), reason="gpg not installed")
def test_signature_from_another_key_is_rejected(tmp_path):
    home = tmp_path / "gnupg"
    home.mkdir(mode=0o700)
    env = {**os.environ, "GNUPGHOME": str(home)}
    subprocess.run(
        ["gpg", "--batch", "--passphrase", "", "--quick-gen-key",
         "Attacker <a@example.invalid>", "ed25519", "sign", "never"],
        check=True, env=env, capture_output=True,
    )
    data = tmp_path / "SHA256SUMS"
    data.write_bytes(SUMS)
    subprocess.run(["gpg", "--batch", "--armor", "--detach-sign", str(data)],
                   check=True, env=env, capture_output=True)
    sig = (tmp_path / "SHA256SUMS.asc").read_bytes()
    # Even with the attacker's key in the keyring, only the pinned fingerprint passes.
    keyring = tmp_path / "both.gpg"
    attacker = subprocess.run(["gpg", "--export"], check=True, env=env,
                              capture_output=True).stdout
    from core.paths import resource_path
    keyring.write_bytes(Path(resource_path(*updater.RELEASE_KEYRING)).read_bytes()
                        + attacker)
    with pytest.raises(UpdateSignatureError):
        verify_release_signature(SUMS, sig, keyring=str(keyring))


def test_missing_gpgv_fails_closed(monkeypatch):
    monkeypatch.setattr(updater.shutil, "which", lambda _name: None)
    with pytest.raises(UpdateSignatureError, match="gpgv is not installed"):
        verify_release_signature(SUMS, SUMS_SIG)


def test_parse_sha256sums():
    table = parse_sha256sums(SUMS.decode())
    assert table["dotghostboard_2.1.5_amd64.deb"].startswith("b87ecfe1")
    assert len(table) == 4
    with pytest.raises(UpdateIntegrityError):
        parse_sha256sums("nothex  file\n")
    line = "a" * 64 + "  f\n"
    with pytest.raises(UpdateIntegrityError, match="twice"):
        parse_sha256sums(line + line)
    with pytest.raises(UpdateIntegrityError):
        parse_sha256sums("a" * 64 + "  ../etc/passwd\n")


def _release_assets(base=RELEASE, names=("SHA256SUMS", "SHA256SUMS.asc")):
    assets = [{"name": "dotghostboard_9.9.9_amd64.deb", "browser_download_url": ASSET}]
    assets += [{"name": n, "browser_download_url": base + n} for n in names]
    return assets


def test_plan_requires_signed_checksums():
    plan = plan_update(_release_assets(), ASSET)
    assert plan.asset_name == "dotghostboard_9.9.9_amd64.deb"
    with pytest.raises(UpdateSignatureError, match="no signed SHA256SUMS"):
        plan_update(_release_assets(names=("SHA256SUMS",)), ASSET)
    other = "https://github.com/kareem2099/DotGhostBoard/releases/download/v1.0.0/"
    with pytest.raises(UpdateSignatureError, match="different release"):
        plan_update(_release_assets(base=other), ASSET)


@needs_gpgv
def test_fetch_verified_checksum_end_to_end():
    base = "https://github.com/kareem2099/DotGhostBoard/releases/download/v2.1.5/"
    deb = base + "dotghostboard_2.1.5_amd64.deb"
    server = FakeServer({base + "SHA256SUMS": SUMS, base + "SHA256SUMS.asc": SUMS_SIG})
    assets = [{"name": "dotghostboard_2.1.5_amd64.deb", "browser_download_url": deb},
              {"name": "SHA256SUMS", "browser_download_url": base + "SHA256SUMS"},
              {"name": "SHA256SUMS.asc", "browser_download_url": base + "SHA256SUMS.asc"}]
    digest = fetch_verified_checksum(plan_update(assets, deb), opener=server)
    assert digest == ("b87ecfe1e48da94774980e99c4be7b11"
                      "88464eade54dcb8ef50e7a4a6ee2d5da")

    unlisted = base + "dotghostboard_2.1.5_arm64.deb"
    assets[0] = {"name": "dotghostboard_2.1.5_arm64.deb", "browser_download_url": unlisted}
    with pytest.raises(UpdateIntegrityError, match="does not list"):
        fetch_verified_checksum(plan_update(assets, unlisted), opener=server)


# ════════════════════════════════════════════
# Installing
# ════════════════════════════════════════════


def _run_deb_script(tmp_path, deb: Path, sha: str, package="dotghostboard"):
    """Run the root install script as this user, with stub dpkg-deb/apt-get."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    log = tmp_path / "apt.log"
    (bin_dir / "dpkg-deb").write_text(f"#!/bin/sh\necho {package}\n")
    (bin_dir / "apt-get").write_text(f'#!/bin/sh\necho "$@" > {log}\n')
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    cmd = deb_install_command(str(deb), sha)
    assert cmd[:2] == ["pkexec", "/bin/sh"]
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    proc = subprocess.run(cmd[1:], env=env, capture_output=True, text=True, check=False)
    return proc, log


def test_deb_script_installs_a_verified_copy(tmp_path):
    deb = tmp_path / "u.deb"
    deb.write_bytes(PAYLOAD)
    proc, log = _run_deb_script(tmp_path, deb, PAYLOAD_SHA)
    assert proc.returncode == 0, proc.stderr
    args = log.read_text()
    assert "install" in args and "/var/tmp/dotghostboard-update." in args
    assert str(deb) not in args          # installs the root-owned copy
    assert not deb.exists()              # the download is removed afterwards


def test_deb_script_refuses_a_changed_file(tmp_path):
    deb = tmp_path / "u.deb"
    deb.write_bytes(PAYLOAD + b"tampered")
    proc, log = _run_deb_script(tmp_path, deb, PAYLOAD_SHA)
    assert proc.returncode == 65
    assert not log.exists()


def test_deb_script_refuses_another_package(tmp_path):
    deb = tmp_path / "u.deb"
    deb.write_bytes(PAYLOAD)
    proc, log = _run_deb_script(tmp_path, deb, PAYLOAD_SHA, package="evil")
    assert proc.returncode == 66
    assert not log.exists()


def test_replace_appimage_keeps_a_backup(tmp_path):
    current = tmp_path / "DotGhostBoard.AppImage"
    current.write_bytes(b"old version")
    current.chmod(0o755)
    new = tmp_path / "download.AppImage"
    new.write_bytes(PAYLOAD)
    backup = replace_appimage(str(new), str(current), PAYLOAD_SHA)
    assert current.read_bytes() == PAYLOAD
    assert os.access(current, os.X_OK)
    assert Path(backup).read_bytes() == b"old version"
    assert not new.exists()
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".dotghostboard-update-")]


def test_replace_appimage_refuses_a_changed_file(tmp_path):
    current = tmp_path / "DotGhostBoard.AppImage"
    current.write_bytes(b"old version")
    new = tmp_path / "download.AppImage"
    new.write_bytes(PAYLOAD + b"x")
    with pytest.raises(UpdateIntegrityError):
        replace_appimage(str(new), str(current), PAYLOAD_SHA)
    assert current.read_bytes() == b"old version"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_replace_appimage_in_a_read_only_folder(tmp_path):
    folder = tmp_path / "ro"
    folder.mkdir()
    current = folder / "DotGhostBoard.AppImage"
    current.write_bytes(b"old version")
    new = tmp_path / "download.AppImage"
    new.write_bytes(PAYLOAD)
    folder.chmod(0o555)
    try:
        with pytest.raises(UpdateDiskError, match="not writable"):
            replace_appimage(str(new), str(current), PAYLOAD_SHA)
    finally:
        folder.chmod(0o755)
    assert current.read_bytes() == b"old version"


def test_restart_waits_for_the_old_process(tmp_path):
    marker = tmp_path / "started"
    old = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1)"])
    schedule_restart(["/bin/sh", "-c", f'touch "{marker}"'], pid=old.pid)
    time.sleep(0.5)
    assert not marker.exists()          # the old instance still holds the lock
    old.wait()
    for _ in range(50):
        if marker.exists():
            break
        time.sleep(0.1)
    assert marker.exists()


# ════════════════════════════════════════════
# UI
# ════════════════════════════════════════════


def test_install_worker_refuses_a_mismatched_file(qapp, tmp_path, monkeypatch):
    from ui.update_log_screen import InstallWorker

    deb = tmp_path / "u.deb"
    deb.write_bytes(PAYLOAD)
    ran = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: ran.append(a))
    worker = InstallWorker(str(deb), ASSET, "0" * 64)
    results, lines = [], []
    worker.finished.connect(lambda ok, msg: results.append((ok, msg)))
    worker.log_line.connect(lines.append)
    worker.run()
    assert results and results[0][0] is False
    assert "MISMATCH" in "\n".join(lines)
    assert not ran


def test_install_worker_reports_a_dismissed_password_prompt(qapp, tmp_path, monkeypatch):
    from ui.update_log_screen import InstallWorker

    deb = tmp_path / "u.deb"
    deb.write_bytes(PAYLOAD)
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 126, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    worker = InstallWorker(str(deb), ASSET, PAYLOAD_SHA)
    results = []
    worker.finished.connect(lambda ok, msg: results.append((ok, msg)))
    worker.run()
    assert calls[0][:2] == ["pkexec", "/bin/sh"]
    assert calls[0][-1] == PAYLOAD_SHA
    assert results == [(False, "The authorisation dialog was dismissed.")]


def _dialog(qapp):
    from ui.updater_dialog import UpdaterDialog

    info = {"version": "v9.9.9", "body": "notes", "assets": _release_assets()}
    return UpdaterDialog(info, ASSET)


def test_dialog_offers_retry_after_a_network_error(qapp):
    dlg = _dialog(qapp)
    dlg._on_error("network", "The download kept stopping (no data for 15 s).")
    assert dlg.download_btn.text() == "Try Again"
    assert dlg.download_btn.isEnabled()
    assert not dlg.release_btn.isHidden()
    assert "interrupted" in dlg.status_label.text()
    dlg.deleteLater()


def test_dialog_blocks_install_after_a_signature_error(qapp):
    dlg = _dialog(qapp)
    dlg._on_error("signature", "not signed by the DotGhostBoard release key")
    assert not dlg.download_btn.isEnabled()
    assert not dlg.release_btn.isHidden()
    assert "couldn't be verified" in dlg.status_label.text()
    dlg.deleteLater()


def test_dialog_cancel_really_stops_the_worker(qapp, monkeypatch):
    from ui import updater_dialog

    dlg = _dialog(qapp)
    started = []
    monkeypatch.setattr(updater_dialog.DownloadWorker, "start",
                        lambda self: started.append(self))
    monkeypatch.setattr(updater_dialog.DownloadWorker, "isRunning", lambda self: True)
    dlg._start_download()
    worker = started[0]
    dlg.close()  # the X button while downloading
    assert worker._cancel.is_set()
    assert not dlg.cancel_btn.isEnabled()
    monkeypatch.setattr(updater_dialog.DownloadWorker, "isRunning", lambda self: False)
    monkeypatch.setattr(updater_dialog.DownloadWorker, "wait", lambda self, *a: True)
    rejected = []
    dlg.rejected.connect(lambda: rejected.append(True))
    dlg._on_error("cancelled", "Download cancelled.")
    assert rejected == [True]
    dlg.deleteLater()
