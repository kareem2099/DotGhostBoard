"""
core/install_check.py — Notice when an old copy runs beside the installed package.

A copy of the app outside the package (an old build in ~/.local/opt, a copied
folder) keeps working after the package is updated. If the user's app menu or
login entry still points at that copy, every launch opens the old version and
the updater keeps offering an update that is already installed.

This module only reads the filesystem and the user's own launcher files. It
never touches the package's files or the system launcher.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field

from core.autostart import format_exec_line, get_user_autostart_file

PACKAGE_BINARY = "/opt/dotghostboard/dotghostboard-app"
PACKAGE_LAUNCHER = "/usr/bin/dotghostboard"
_BACKUP_ROOT = os.path.expanduser("~/.local/share/dotghostboard")


def _user_menu_file() -> str:
    data_home = os.environ.get("XDG_DATA_HOME", "").strip() or os.path.expanduser(
        "~/.local/share"
    )
    return os.path.join(data_home, "applications", "dotghostboard.desktop")


@dataclass(frozen=True)
class StaleCopy:
    running: str                 # real path of the executable in use
    installed: str               # the package's executable
    installed_version: str | None
    launchers: tuple[str, ...] = field(default=())  # user files that open `running`


def _same_file(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.realpath(a) == os.path.realpath(b)


def _exec_target(desktop_text: str) -> tuple[str, list[str]] | None:
    """The program and arguments of a desktop file's [Desktop Entry] Exec line."""
    in_entry = False
    for raw in desktop_text.splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            in_entry = line == "[Desktop Entry]"
            continue
        if in_entry and line.startswith("Exec="):
            value = line[len("Exec="):].replace("%%", "\0")
            try:
                parts = shlex.split(value)
            except ValueError:
                return None
            parts = [p.replace("\0", "%") for p in parts]
            return (parts[0], parts[1:]) if parts else None
    return None


def _launchers_opening(executable: str, candidates: list[str]) -> tuple[str, ...]:
    found = []
    for path in candidates:
        try:
            with open(path, encoding="utf-8") as fh:
                target = _exec_target(fh.read())
        except (OSError, UnicodeDecodeError):
            continue
        if target and os.path.isabs(target[0]) and _same_file(target[0], executable):
            found.append(path)
    return tuple(found)


def installed_package_version() -> str | None:
    """Version of the installed dotghostboard package, if a package manager knows it."""
    queries = (
        ["dpkg-query", "-W", "-f=${Version}", "dotghostboard"],
        ["pacman", "-Q", "dotghostboard"],
        ["rpm", "-q", "--qf", "%{VERSION}", "dotghostboard"],
    )
    for cmd in queries:
        if not shutil.which(cmd[0]):
            continue
        try:
            out = subprocess.run(
                cmd, capture_output=True, text=True, timeout=3, check=False
            )
        except (OSError, subprocess.SubprocessError):
            continue
        text = out.stdout.strip()
        if out.returncode == 0 and text:
            return text.split()[-1]   # pacman prints "name version"
    return None


def find_stale_copy(
    *,
    executable: str | None = None,
    frozen: bool | None = None,
    env: dict | None = None,
    package_binary: str = PACKAGE_BINARY,
    launcher_files: list[str] | None = None,
    version_lookup=installed_package_version,
) -> StaleCopy | None:
    """Describe the old copy in use, or None when this is the installed one.

    Only a packaged (frozen) build can be stale: running from source is a
    developer's choice, and an AppImage replaces itself on update.
    """
    env = os.environ if env is None else env
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    if not frozen or env.get("APPIMAGE"):
        return None
    executable = executable or sys.executable
    if not os.path.isfile(package_binary) or _same_file(executable, package_binary):
        return None
    if launcher_files is None:
        launcher_files = [_user_menu_file(), get_user_autostart_file()]
    return StaleCopy(
        running=os.path.realpath(executable),
        installed=package_binary,
        installed_version=version_lookup(),
        launchers=_launchers_opening(executable, launcher_files),
    )


def _rewrite_exec(desktop_text: str, launcher: str) -> str:
    out, in_entry = [], False
    for raw in desktop_text.splitlines(keepends=True):
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            in_entry = line == "[Desktop Entry]"
        elif in_entry and line.startswith("Exec="):
            target = _exec_target(f"[Desktop Entry]\n{line}")
            if target:
                ending = "\n" if raw.endswith("\n") else ""
                raw = f"Exec={format_exec_line(launcher, target[1])}{ending}"
        out.append(raw)
    return "".join(out)


def repoint_launchers(
    stale: StaleCopy,
    *,
    launcher: str = PACKAGE_LAUNCHER,
    backup_root: str = _BACKUP_ROOT,
) -> list[str]:
    """Point the user's launchers that open the old copy at the package.

    Each file is copied to a dated backup folder first, then replaced
    atomically. Returns the files changed. The old copy itself is left alone.
    """
    if not stale.launchers:
        return []
    backup_dir = os.path.join(
        backup_root, time.strftime("launcher-backup-%Y%m%d-%H%M%S")
    )
    os.makedirs(backup_dir, mode=0o700, exist_ok=True)
    changed = []
    for index, path in enumerate(stale.launchers):
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        new_text = _rewrite_exec(text, launcher)
        if new_text == text:
            continue
        name = f"{index}-{os.path.basename(os.path.dirname(path))}-{os.path.basename(path)}"
        shutil.copy2(path, os.path.join(backup_dir, name))
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".dotghost-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(new_text)
            shutil.copymode(path, tmp)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        changed.append(path)
    if not changed:
        try:
            os.rmdir(backup_dir)
        except OSError:
            pass
    return changed
