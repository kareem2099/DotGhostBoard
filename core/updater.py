import errno
import hashlib
import http.client
import json
import os
import platform
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Literal

from packaging.version import InvalidVersion, Version

from core.config import GITHUB_API_RELEASES, GITHUB_REPO

# ─────────────────────────────────────────────
#  Channel type
# ─────────────────────────────────────────────

Channel = Literal["stable", "beta", "alpha"]

# ─────────────────────────────────────────────
#  Helpers
# ─────────────────────────────────────────────


def _parse_version(tag: str) -> Version | None:
    """
    Strip leading 'v', normalize dash-style pre-release suffixes to PEP 440,
    and return a packaging.Version, or None on failure.

    Examples
    --------
    v2.0.0-beta.2  → 2.0.0b2
    v2.0.0-rc.1    → 2.0.0rc1
    v2.0.0-alpha.1 → 2.0.0a1
    v2.0.0         → 2.0.0
    """
    import re

    normalized = tag.lstrip("v")
    # Normalize  -alpha.N / -beta.N / -rc.N  → aN / bN / rcN
    normalized = re.sub(
        r"-alpha\.(\d+)$", r"a\1", normalized, flags=re.IGNORECASE
    )
    normalized = re.sub(
        r"-beta\.(\d+)$", r"b\1", normalized, flags=re.IGNORECASE
    )
    normalized = re.sub(
        r"-rc\.(\d+)$", r"rc\1", normalized, flags=re.IGNORECASE
    )
    try:
        return Version(normalized)
    except InvalidVersion:
        return None


def _classify_release(version: Version) -> str:
    """
    Classify a release version into one of four buckets:
      'stable' — no pre-release segment
      'rc'     — release candidate  (e.g. 2.0.0rc1, 2.0.0-rc.1)
      'beta'   — beta release       (e.g. 2.0.0b1,  2.0.0-beta.1)
      'alpha'  — alpha release      (e.g. 2.0.0a1,  2.0.0-alpha.1)
    """
    if not version.is_prerelease:
        return "stable"
    pre_type = version.pre[0] if version.pre else ""
    if pre_type == "rc":
        return "rc"
    if pre_type == "b":
        return "beta"
    if pre_type == "a":
        return "alpha"
    return "stable"  # fallback — treat unknown pre-release as stable


def _release_matches_channel(release_type: str, channel: Channel) -> bool:
    """
    Return True when a release of *release_type* should be visible
    to a user on the given *channel*.

      Stable → stable only
      Beta   → stable, beta, rc
      Alpha  → stable, beta, rc, alpha
    """
    if channel == "stable":
        return release_type == "stable"
    if channel == "beta":
        return release_type in ("stable", "beta", "rc")
    if channel == "alpha":
        return True  # accepts all
    return release_type == "stable"


def _current_arch_tokens() -> list[str]:
    """
    Returns a list of architecture tokens commonly used in filenames for the
    current machine.
    """
    machine = platform.machine().lower()
    if machine in ("amd64", "x86_64"):
        return ["x86_64", "amd64"]
    if machine in ("arm64", "aarch64"):
        return ["arm64", "aarch64", "arm64-v8a"]
    return [machine]


# ─────────────────────────────────────────────
#  Public API
# ─────────────────────────────────────────────


def check_for_updates(
    current_version: str,
    channel: Channel = "stable",
) -> dict | None:
    """
    Checks GitHub API for the best available release for *channel*.

    Algorithm (unified across all channels):
      1. Fetch /releases list
      2. Parse each tag — silently skip invalid ones
      3. Filter by channel (stable/beta/alpha visibility rules)
      4. Discard candidates ≤ current_version  (no downgrade)
      5. Return the newest candidate's info dict, or None

    Returns a dict with 'version', 'body', 'assets' only when a
    strictly-newer, channel-appropriate release exists.
    """
    current = _parse_version(current_version)
    if current is None:
        print(
            "[Updater] Cannot parse current version '"
            f"{current_version}"
            "' — skipping update check."
        )
        return None

    try:
        req = urllib.request.Request(
            GITHUB_API_RELEASES,
            headers={"User-Agent": "DotGhostBoard-Updater"},
        )
        with urllib.request.urlopen(req, timeout=10) as response:
            if response.status != 200:
                return None
            releases = json.loads(response.read().decode())
    except Exception as e:
        print(f"[Updater] Failed to fetch releases: {e}")
        return None

    best_version: Version | None = None
    best_release: dict | None = None

    for release in releases:
        if release.get("draft"):
            continue

        tag = release.get("tag_name", "").strip()
        v = _parse_version(tag)
        if v is None:
            continue  # silently ignore unparseable tags

        release_type = _classify_release(v)
        if release.get("prerelease") and release_type == "stable":
            release_type = "beta"
        if not _release_matches_channel(release_type, channel):
            continue  # not visible on this channel

        if v <= current:
            continue  # no downgrade, and no same-version noise

        if best_version is None or v > best_version:
            best_version = v
            best_release = (release, release_type)

    if best_release is None:
        return None

    release_data, release_type = best_release
    return {
        "version": release_data.get("tag_name", ""),
        "channel": release_type,
        "body": release_data.get("body", "No release notes provided."),
        "assets": release_data.get("assets", []),
    }


def identify_platform_asset(
    assets: list[dict],
    *,
    strict_arch: bool = False,
) -> str | None:
    """
    Returns the best download URL for this platform/architecture.

    Parameters
    ----------
    assets : list[dict]
        Asset list from the GitHub release payload.
    strict_arch : bool
        If True,  only return a URL whose filename contains the current
        architecture token (e.g. 'x86_64').  If False (default), fall back
        to the first type-matching asset when no arch-specific one is found.
    """
    is_appimage = bool(os.environ.get("APPIMAGE"))
    arch_tokens = _current_arch_tokens()

    def _arch_match(name: str) -> bool:
        """True when the asset name contains any of the running machine's arch
        tokens."""
        name_lower = name.lower()
        return any(t in name_lower for t in arch_tokens)

    def _pick(candidates: list[str]) -> str | None:
        """Prefer arch-matching URL; fall back if strict_arch is False."""
        arch_hits = [u for u in candidates if _arch_match(os.path.basename(u))]
        if arch_hits:
            return arch_hits[0]
        if not strict_arch:
            return candidates[0] if candidates else None
        return None

    candidates: list[str] = []

    for asset in assets:
        name = asset.get("name", "").lower()
        url = asset.get("browser_download_url")
        if not url:
            continue

        if sys.platform == "linux":
            if is_appimage and name.endswith(".appimage") or not is_appimage and name.endswith(".deb"):
                candidates.append(url)

        elif sys.platform == "win32":
            if name.endswith(".exe") or name.endswith(".msi"):
                candidates.append(url)

        elif sys.platform == "darwin":
            if name.endswith(".dmg"):
                candidates.append(url)

    return _pick(candidates)


# ─────────────────────────────────────────────
#  Verified, resumable download
# ─────────────────────────────────────────────
#
# An update is installed only when all of these hold:
#   1. it comes from this repository's GitHub release downloads (HTTPS);
#   2. the release's SHA256SUMS is signed by the release key bundled with the
#      app (checked with gpgv against RELEASE_SIGNING_FINGERPRINT);
#   3. the downloaded file has exactly the size and SHA-256 listed there.
# Anything else stops the update with a clear reason, and nothing is installed.

RELEASE_DOWNLOAD_PREFIX = f"https://github.com/{GITHUB_REPO}/releases/download/"
RELEASE_SIGNING_FINGERPRINT = "0F0467813146DE68272EDC82145D345956DE18D2"
RELEASE_KEYRING = ("data", "keys", "dotghostboard-release.gpg")
UPDATES_DIR = os.path.expanduser("~/.local/share/dotghostboard/updates")

CHUNK_SIZE = 64 * 1024
READ_TIMEOUT = 15          # seconds without a byte before resuming
MAX_STALLS = 5             # retries in a row that make no progress
_SMALL_FILE_LIMIT = 64 * 1024   # SHA256SUMS and its signature


class UpdateError(RuntimeError):
    """Base class: every update failure carries a user-facing message."""

    kind = "error"


class UpdateNetworkError(UpdateError):
    kind = "network"


class UpdateDiskError(UpdateError):
    kind = "disk"


class UpdateIntegrityError(UpdateError):
    kind = "integrity"


class UpdateSignatureError(UpdateError):
    kind = "signature"


class UpdateCancelled(UpdateError):
    kind = "cancelled"


@dataclass(frozen=True)
class UpdatePlan:
    """The files one update needs, all from the same GitHub release."""

    asset_name: str
    asset_url: str
    sums_url: str
    signature_url: str


def _is_release_url(url: str) -> bool:
    return isinstance(url, str) and url.startswith(RELEASE_DOWNLOAD_PREFIX)


def plan_update(assets: list[dict], asset_url: str) -> UpdatePlan:
    """Find SHA256SUMS and its signature next to *asset_url* in a release.

    Raises UpdateSignatureError when the release does not publish them: such a
    release cannot be verified, so it is never installed automatically.
    """
    if not _is_release_url(asset_url):
        raise UpdateSignatureError(
            "The update does not come from DotGhostBoard's GitHub releases."
        )
    release_dir = asset_url.rsplit("/", 1)[0] + "/"
    by_name = {
        a.get("name"): a.get("browser_download_url")
        for a in assets
        if isinstance(a, dict)
    }
    sums = by_name.get("SHA256SUMS")
    sig = by_name.get("SHA256SUMS.asc")
    if not sums or not sig:
        raise UpdateSignatureError(
            "This release has no signed SHA256SUMS, so it can't be verified. "
            "Download it from the release page and check it yourself."
        )
    for url in (sums, sig):
        if not url.startswith(release_dir):
            raise UpdateSignatureError(
                "The release's checksum files belong to a different release."
            )
    return UpdatePlan(
        asset_name=asset_url.rsplit("/", 1)[1],
        asset_url=asset_url,
        sums_url=sums,
        signature_url=sig,
    )


def _open(url: str, *, offset: int = 0, timeout: float = READ_TIMEOUT,
          opener=None):
    headers = {"User-Agent": "DotGhostBoard-Updater"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    req = urllib.request.Request(url, headers=headers)
    return (opener or urllib.request.urlopen)(req, timeout=timeout)


def _fetch_small(url: str, *, opener=None) -> bytes:
    """Download a small release file (SHA256SUMS, its signature) into memory."""
    if not _is_release_url(url):
        raise UpdateSignatureError("Checksum files must come from the release.")
    last: Exception | None = None
    for attempt in range(3):
        try:
            with _open(url, opener=opener) as response:
                data = response.read(_SMALL_FILE_LIMIT + 1)
            if len(data) > _SMALL_FILE_LIMIT:
                raise UpdateIntegrityError(f"{url.rsplit('/', 1)[1]} is too large.")
            return data
        except UpdateError:
            raise
        except urllib.error.HTTPError as exc:
            if exc.code < 500 and exc.code not in (408, 429):
                raise UpdateNetworkError(
                    f"GitHub answered {exc.code} for {url.rsplit('/', 1)[1]}."
                ) from exc
            last = exc
        except _NETWORK_ERRORS as exc:
            last = exc
        time.sleep(1 + attempt)
    raise UpdateNetworkError(
        f"Couldn't download {url.rsplit('/', 1)[1]}: {_describe(last)}"
    ) from last


def verify_release_signature(data: bytes, signature: bytes,
                             keyring: str | None = None) -> None:
    """Check *signature* over *data* with gpgv and the bundled release key.

    Raises UpdateSignatureError unless gpgv reports a valid signature made by
    RELEASE_SIGNING_FINGERPRINT (as the signing key or its primary key).
    """
    from core.paths import resource_path

    keyring = keyring or resource_path(*RELEASE_KEYRING)
    if not os.path.isfile(keyring):
        raise UpdateSignatureError("The release signing key is missing from this install.")
    gpgv = shutil.which("gpgv") or shutil.which("gpgv2")
    if not gpgv:
        raise UpdateSignatureError(
            "gpgv is not installed, so the update's signature can't be checked. "
            "Install gpgv (or gnupg) and try again."
        )
    with tempfile.TemporaryDirectory(prefix="dotghostboard-verify-") as tmp:
        data_path = os.path.join(tmp, "SHA256SUMS")
        sig_path = data_path + ".asc"
        with open(data_path, "wb") as f:
            f.write(data)
        with open(sig_path, "wb") as f:
            f.write(signature)
        try:
            proc = subprocess.run(
                [gpgv, "--status-fd", "1", "--keyring", os.path.abspath(keyring),
                 sig_path, data_path],
                check=False, capture_output=True, text=True, timeout=30,
                env={**os.environ, "LC_ALL": "C"},
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise UpdateSignatureError(f"gpgv could not run: {exc}") from exc

    for line in proc.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[:2] == ["[GNUPG:]", "VALIDSIG"]:
            signer, primary = parts[2].upper(), parts[-1].upper()
            if proc.returncode == 0 and RELEASE_SIGNING_FINGERPRINT in (signer, primary):
                return
    raise UpdateSignatureError(
        "The release's SHA256SUMS is not signed by the DotGhostBoard release key. "
        "The update was not installed."
    )


def parse_sha256sums(text: str) -> dict[str, str]:
    """Parse `sha256sum` output into {file name: lowercase hex digest}."""
    sums: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        digest, sep, name = line.partition(" ")
        name = name.strip().lstrip("*")
        if (not sep or len(digest) != 64 or not name or "/" in name
                or any(c not in "0123456789abcdefABCDEF" for c in digest)):
            raise UpdateIntegrityError("SHA256SUMS is malformed.")
        if name in sums:
            raise UpdateIntegrityError(f"SHA256SUMS lists {name} twice.")
        sums[name] = digest.lower()
    return sums


def fetch_verified_checksum(plan: UpdatePlan, *, opener=None,
                            keyring: str | None = None) -> str:
    """Download SHA256SUMS + signature, verify them, return the asset's digest."""
    sums = _fetch_small(plan.sums_url, opener=opener)
    signature = _fetch_small(plan.signature_url, opener=opener)
    verify_release_signature(sums, signature, keyring)
    try:
        table = parse_sha256sums(sums.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise UpdateIntegrityError("SHA256SUMS is not text.") from exc
    digest = table.get(plan.asset_name)
    if not digest:
        raise UpdateIntegrityError(f"SHA256SUMS does not list {plan.asset_name}.")
    return digest


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


_NETWORK_ERRORS = (
    socket.timeout, TimeoutError, ConnectionError, http.client.HTTPException,
    urllib.error.URLError, ssl.SSLError,
)


def _describe(exc: BaseException | None) -> str:
    if exc is None:
        return "unknown error"
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return f"no data for {READ_TIMEOUT} s"
    if isinstance(exc, urllib.error.URLError) and not isinstance(
            exc, urllib.error.HTTPError):
        return str(exc.reason)
    return str(exc) or type(exc).__name__


def _disk_error(path: str, exc: OSError) -> UpdateDiskError:
    if exc.errno == errno.ENOSPC:
        msg = f"Not enough disk space to save the update in {os.path.dirname(path)}."
    elif exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        msg = f"Can't write the update to {os.path.dirname(path)} (no permission)."
    else:
        msg = f"Can't save the update to {path}: {exc.strerror or exc}"
    return UpdateDiskError(msg)


def download_update(
    url: str,
    output_path: str,
    progress_callback=None,
    *,
    expected_sha256: str,
    cancel_event=None,
    status_callback=None,
    opener=None,
    sleep=time.sleep,
    max_stalls: int = MAX_STALLS,
) -> str:
    """Download *url* to *output_path*, resuming after interruptions.

    The file is written to ``output_path + ".part"`` and renamed only after its
    SHA-256 matches *expected_sha256*. After a network failure the ``.part``
    file stays, so the next attempt continues where this one stopped. A
    leftover ``.part`` that turns out damaged is discarded and downloaded again.

    ``progress_callback(percent, downloaded_bytes, total_bytes)`` reports
    progress; ``status_callback(text)`` reports retries and checks.
    ``cancel_event`` is any object with ``is_set()``.

    Raises an UpdateError subclass: UpdateNetworkError, UpdateDiskError,
    UpdateIntegrityError, UpdateSignatureError or UpdateCancelled.
    """
    if not _is_release_url(url):
        raise UpdateSignatureError(
            "The update does not come from DotGhostBoard's GitHub releases."
        )
    expected_sha256 = (expected_sha256 or "").lower()
    if len(expected_sha256) != 64 or any(c not in "0123456789abcdef" for c in expected_sha256):
        raise UpdateIntegrityError("No valid SHA-256 to check the update against.")

    part = output_path + ".part"
    try:
        os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    except OSError as exc:
        raise _disk_error(output_path, exc) from exc

    resumed = os.path.isfile(part) and os.path.getsize(part) > 0
    while True:
        _transfer(url, part, progress_callback, cancel_event, status_callback,
                  opener, sleep, max_stalls)
        if status_callback:
            status_callback("Checking the download against the signed SHA-256…")
        try:
            actual = sha256_file(part)
        except OSError as exc:
            raise _disk_error(part, exc) from exc
        if actual == expected_sha256:
            break
        _remove(part)
        if not resumed:
            raise UpdateIntegrityError(
                "The downloaded file does not match the release's signed SHA-256. "
                "It was deleted and nothing was installed."
            )
        # The partial file from an earlier attempt was bad: start clean once.
        resumed = False
        if status_callback:
            status_callback("The saved partial download was damaged. Downloading it again…")

    try:
        os.chmod(part, 0o600)
        os.replace(part, output_path)
    except OSError as exc:
        raise _disk_error(output_path, exc) from exc
    return output_path


def _transfer(url, part, progress_callback, cancel_event, status_callback,
              opener, sleep, max_stalls) -> None:
    """Fill *part* with the whole file, resuming and retrying as needed."""

    def cancelled() -> bool:
        return bool(cancel_event is not None and cancel_event.is_set())

    def report(done: int, total: int) -> None:
        if progress_callback and total > 0:
            progress_callback(min(100, int(done * 100 / total)), done, total)

    stalls = 0
    last_error: BaseException | None = None

    while True:
        if cancelled():
            raise UpdateCancelled("Download cancelled.")
        offset = os.path.getsize(part) if os.path.isfile(part) else 0
        progress_made = False
        try:
            with _open(url, offset=offset, opener=opener) as response:
                status = getattr(response, "status", 200)
                if status == 206 and offset:
                    start, total = _parse_content_range(
                        response.getheader("Content-Range", ""))
                    if start != offset:
                        raise UpdateIntegrityError(
                            "The server resumed the download at the wrong place."
                        )
                    mode = "ab"
                else:
                    # A full response: start over (the server ignored Range).
                    offset = 0
                    length = response.getheader("Content-Length")
                    total = int(length) if length and length.isdigit() else None
                    mode = "wb"
                if total is not None and total > 2 * 1024 ** 3:
                    raise UpdateIntegrityError("The update is unexpectedly large.")

                try:
                    f = open(part, mode)  # noqa: SIM115 — closed by the with below
                except OSError as exc:
                    raise _disk_error(part, exc) from exc
                with f:
                    done = offset
                    report(done, total or 0)
                    while True:
                        if cancelled():
                            raise UpdateCancelled("Download cancelled.")
                        chunk = response.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        try:
                            f.write(chunk)
                        except OSError as exc:
                            raise _disk_error(part, exc) from exc
                        done += len(chunk)
                        progress_made = True
                        if total is not None and done > total:
                            raise UpdateIntegrityError(
                                "The download is larger than the server said."
                            )
                        report(done, total or 0)
                    try:
                        f.flush()
                        os.fsync(f.fileno())
                    except OSError as exc:
                        raise _disk_error(part, exc) from exc

            if total is None or done == total:
                return
            # The connection closed early: resume from what we have.
            last_error = ConnectionError(
                f"connection closed after {done} of {total} bytes")
        except UpdateError:
            raise
        except urllib.error.HTTPError as exc:
            if exc.code == 416 and offset:
                # Range past the end: the saved part is either already the
                # whole file or doesn't belong to it.
                _, size = _parse_content_range(
                    (exc.headers or {}).get("Content-Range", "bytes */0")
                    .replace("*/", "0-0/"))
                if size == offset:
                    return
                _remove(part)
                continue
            if exc.code < 500 and exc.code not in (408, 429):
                raise UpdateNetworkError(
                    f"GitHub answered {exc.code} ({exc.reason}) for the update."
                ) from exc
            last_error = exc
        except _NETWORK_ERRORS as exc:
            last_error = exc
        except OSError as exc:  # anything else from the socket layer
            last_error = exc

        stalls = 0 if progress_made else stalls + 1
        if stalls >= max_stalls:
            raise UpdateNetworkError(
                f"The download kept stopping ({_describe(last_error)}). Check your "
                "connection and try again; it will continue where it stopped."
            ) from last_error
        delay = min(2 ** max(stalls, 1) // 2, 15) or 1
        if status_callback:
            status_callback(
                f"Connection interrupted ({_describe(last_error)}). "
                f"Continuing in {delay} s…"
            )
        for _ in range(int(delay * 10)):
            if cancelled():
                raise UpdateCancelled("Download cancelled.")
            sleep(0.1)


def _parse_content_range(value: str) -> tuple[int, int | None]:
    """'bytes 100-199/200' → (100, 200); total is None for '*'."""
    try:
        unit, rng = value.split(" ", 1)
        span, size = rng.split("/", 1)
        start = int(span.split("-", 1)[0])
        if unit.lower() != "bytes":
            raise ValueError(unit)
        return start, (None if size.strip() == "*" else int(size))
    except ValueError as exc:
        raise UpdateIntegrityError(f"Bad Content-Range from server: {value!r}") from exc


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError:
        pass


def update_file_path(asset_name: str) -> str:
    """Where the download for *asset_name* is stored."""
    safe = "".join(c for c in asset_name if c.isalnum() or c in "._-") or "update"
    return os.path.join(UPDATES_DIR, safe)


def clean_updates_dir(keep: tuple[str, ...] = ()) -> None:
    """Remove old downloads and leftovers, except the paths in *keep*."""
    keep_set = {os.path.abspath(p) for p in keep}
    try:
        names = os.listdir(UPDATES_DIR)
    except OSError:
        return
    for name in names:
        path = os.path.abspath(os.path.join(UPDATES_DIR, name))
        if path not in keep_set and os.path.isfile(path):
            _remove(path)


# ─────────────────────────────────────────────
#  Installing
# ─────────────────────────────────────────────

# Runs as root through pkexec, passed inline (never a file the user can edit).
# It copies the package to a root-owned directory first and checks the digest
# there, so the file can't be swapped between the check and the install.
_DEB_INSTALL_SCRIPT = r"""
set -eu
src=$1
want=$2
work=$(mktemp -d /var/tmp/dotghostboard-update.XXXXXX)
trap 'rm -rf "$work"' EXIT
cp -- "$src" "$work/update.deb"
got=$(sha256sum "$work/update.deb" | cut -d' ' -f1)
if [ "$got" != "$want" ]; then
    echo "SHA-256 mismatch after copying the package; not installing." >&2
    exit 65
fi
pkg=$(dpkg-deb --field "$work/update.deb" Package)
if [ "$pkg" != "dotghostboard" ]; then
    echo "Not a DotGhostBoard package ($pkg); not installing." >&2
    exit 66
fi
if command -v apt-get >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "$work/update.deb"
else
    dpkg -i "$work/update.deb"
fi
rm -f -- "$src"
"""

DEB_EXIT_MESSAGES = {
    126: "The authorisation dialog was dismissed.",
    127: "Authorisation failed or pkexec is not available.",
    65: "The package changed after it was checked, so it was not installed.",
    66: "The file is not a DotGhostBoard package, so it was not installed.",
}


def deb_install_command(deb_path: str, sha256: str) -> list[str]:
    """pkexec command that verifies and installs *deb_path* as root."""
    return ["pkexec", "/bin/sh", "-c", _DEB_INSTALL_SCRIPT,
            "dotghostboard-update", os.path.abspath(deb_path), sha256.lower()]


def replace_appimage(new_path: str, current_path: str, sha256: str) -> str:
    """Swap the running AppImage for *new_path* atomically.

    Verifies the digest again, copies the new file next to the current one,
    keeps the current one as ``<name>.old`` and renames the new one into place
    (the running process keeps its open copy). Returns the backup path.
    """
    if sha256_file(new_path) != sha256.lower():
        raise UpdateIntegrityError("The AppImage changed after it was checked.")
    target_dir = os.path.dirname(os.path.abspath(current_path))
    if not os.access(target_dir, os.W_OK):
        raise UpdateDiskError(
            f"Can't replace the AppImage: {target_dir} is not writable. "
            "Move the AppImage to a folder you own, or download it manually."
        )
    backup = current_path + ".old"
    fd, tmp = tempfile.mkstemp(prefix=".dotghostboard-update-", dir=target_dir)
    try:
        with os.fdopen(fd, "wb") as out, open(new_path, "rb") as src:
            shutil.copyfileobj(src, out, 1024 * 1024)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(tmp, 0o755)
        if sha256_file(tmp) != sha256.lower():
            raise UpdateIntegrityError("The copied AppImage does not match its SHA-256.")
        _remove(backup)
        try:
            os.link(current_path, backup)
        except OSError:
            shutil.copy2(current_path, backup)
        os.replace(tmp, current_path)
    except OSError as exc:
        _remove(tmp)
        raise _disk_error(current_path, exc) from exc
    except Exception:
        _remove(tmp)
        raise
    _remove(new_path)
    return backup


def schedule_restart(command: list[str], pid: int | None = None) -> None:
    """Start *command* once process *pid* (default: this one) has exited.

    Starting it right away would lose the race for the single-instance lock:
    the new process would hand off to this one and exit just before this one
    quits, leaving nothing running.
    """
    pid = pid or os.getpid()
    waiter = (
        'while kill -0 "$1" 2>/dev/null; do sleep 0.2; done; '
        'shift; exec "$@"'
    )
    subprocess.Popen(
        ["/bin/sh", "-c", waiter, "dotghostboard-restart", str(pid), *command],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True,
    )
