"""
ui/stale_copy_notice.py — Warn when an old copy runs instead of the installed app.

Without this, an old build that the app menu or login entry still opens keeps
offering an update the user already installed, forever.
"""

from __future__ import annotations

import os
import sys

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QMessageBox

from core.install_check import (
    PACKAGE_LAUNCHER,
    StaleCopy,
    find_stale_copy,
    repoint_launchers,
)

_LAUNCHER_NAMES = {
    "applications": "the app menu",
    "autostart": "login",
}


def _describe_launchers(paths: tuple[str, ...]) -> str:
    names = []
    for path in paths:
        name = _LAUNCHER_NAMES.get(os.path.basename(os.path.dirname(path)), path)
        if name not in names:
            names.append(name)
    return " and ".join(names)


def build_message(stale: StaleCopy) -> tuple[str, str, str]:
    """Title, text and the main button's label for *stale*."""
    version = f"DotGhostBoard {stale.installed_version}" if stale.installed_version \
        else "A newer DotGhostBoard"
    text = (
        f"{version} is installed, but this window was opened from an older "
        f"copy:\n\n{stale.running}\n\n"
        "That is why it keeps offering an update you already installed."
    )
    if stale.launchers:
        text += (
            f"\n\nYour {_describe_launchers(stale.launchers)} still open that "
            "copy. Switch to the installed version? Your history and Vault "
            "stay as they are."
        )
        button = "Switch and restart"
    else:
        text += (
            "\n\nOpen the installed version instead? Your history and Vault "
            "stay as they are."
        )
        button = "Open the installed version"
    return "An older copy of DotGhostBoard is open", text, button


def _restart_into_package() -> None:
    from core.updater import schedule_restart
    try:
        schedule_restart([PACKAGE_LAUNCHER])
    except OSError as exc:
        print(f"[InstallCheck] Could not start the installed version: {exc}")
        return
    app = QApplication.instance()
    if app:
        app.closeAllWindows()
        app.quit()
    sys.exit(0)


def show_notice(dashboard, stale: StaleCopy, *, restart=_restart_into_package) -> bool:
    """Ask the user; returns True when they chose to switch."""
    title, text, button_label = build_message(stale)
    box = QMessageBox(dashboard)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle(title)
    box.setText(text)
    switch = box.addButton(button_label, QMessageBox.ButtonRole.AcceptRole)
    box.addButton("Not now", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(switch)
    try:
        from ui.window_utils import prepare_dialog_for_current_workspace
        prepare_dialog_for_current_workspace(box)
    except Exception as exc:  # noqa: BLE001 - placement is cosmetic
        print(f"[InstallCheck] Could not place the notice: {exc}")
    box.exec()
    if box.clickedButton() is not switch:
        return False
    try:
        repoint_launchers(stale)
    except OSError as exc:
        QMessageBox.warning(
            dashboard, "Could not update your launchers",
            f"{exc}\n\nOpen DotGhostBoard from {PACKAGE_LAUNCHER} instead.",
        )
        return False
    restart()
    return True


def attach_stale_copy_check(dashboard, *, finder=find_stale_copy) -> StaleCopy | None:
    """Detect an old copy now, so update prompts can be held back, and ask soon."""
    try:
        stale = finder()
    except Exception as exc:  # noqa: BLE001 - never block startup on this check
        print(f"[InstallCheck] Skipped: {exc}")
        stale = None
    dashboard._stale_copy = stale
    if stale is not None:
        QTimer.singleShot(1500, lambda: show_notice(dashboard, stale))
    return stale
