"""Old copy running beside the installed package: detection, fix and notice."""

import os
from pathlib import Path

import pytest

from core.install_check import (
    StaleCopy,
    _exec_target,
    find_stale_copy,
    repoint_launchers,
)


def _exe(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return str(path)


def _desktop(path, exec_line, extra=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "[Desktop Entry]\nType=Application\nName=DotGhostBoard\n"
        f"Exec={exec_line}\nIcon=dotghostboard\n{extra}"
    )
    return str(path)


@pytest.fixture
def layout(tmp_path):
    package = _exe(tmp_path / "opt" / "dotghostboard" / "dotghostboard-app")
    old = _exe(tmp_path / "home" / ".local" / "opt" / "old build" / "dotghostboard-app")
    menu = _desktop(tmp_path / "home" / "applications" / "dotghostboard.desktop",
                    f'"{old}"')
    login = _desktop(tmp_path / "home" / "autostart" / "dotghostboard.desktop",
                     f'"{old}" --startup', "X-GNOME-Autostart-enabled=true\n")
    return {"package": package, "old": old, "menu": menu, "login": login,
            "tmp": tmp_path}


def _find(layout, **kw):
    args = {"executable": layout["old"], "frozen": True, "env": {},
            "package_binary": layout["package"],
            "launcher_files": [layout["menu"], layout["login"]],
            "version_lookup": lambda: "2.1.5"}
    args.update(kw)
    return find_stale_copy(**args)


def test_old_copy_beside_package_is_found_with_its_launchers(layout):
    stale = _find(layout)
    assert stale is not None
    assert stale.running == os.path.realpath(layout["old"])
    assert stale.installed == layout["package"]
    assert stale.installed_version == "2.1.5"
    assert stale.launchers == (layout["menu"], layout["login"])


@pytest.mark.parametrize("kw", [
    {"frozen": False},                         # running from source
    {"env": {"APPIMAGE": "/x.AppImage"}},      # AppImage updates itself
])
def test_source_and_appimage_runs_are_never_stale(layout, kw):
    assert _find(layout, **kw) is None


def test_the_package_itself_is_not_stale(layout):
    assert _find(layout, executable=layout["package"]) is None


def test_symlink_to_the_package_is_not_stale(layout):
    link = layout["tmp"] / "link-app"
    link.symlink_to(layout["package"])
    assert _find(layout, executable=str(link)) is None


def test_no_package_installed_means_nothing_to_compare(layout):
    assert _find(layout, package_binary=str(layout["tmp"] / "missing")) is None


def test_launchers_pointing_elsewhere_are_left_out(layout, tmp_path):
    _desktop(tmp_path / "home" / "applications" / "dotghostboard.desktop",
             "/usr/bin/dotghostboard")
    stale = _find(layout)
    assert stale.launchers == (layout["login"],)


def test_missing_or_broken_launcher_files_are_skipped(layout, tmp_path):
    broken = tmp_path / "broken.desktop"
    broken.write_bytes(b"\xff\xfe not utf-8")
    stale = _find(layout, launcher_files=[str(tmp_path / "nope"), str(broken)])
    assert stale is not None and stale.launchers == ()


def test_exec_target_reads_only_the_desktop_entry_group():
    text = ("[Desktop Action New]\nExec=/wrong\n"
            "[Desktop Entry]\nExec=\"/a b/app\" --startup 100%%\n")
    assert _exec_target(text) == ("/a b/app", ["--startup", "100%"])


def test_repoint_rewrites_exec_keeps_arguments_and_backs_up(layout, tmp_path):
    stale = _find(layout)
    backups = tmp_path / "backups"
    os.chmod(layout["login"], 0o640)
    changed = repoint_launchers(stale, launcher="/usr/bin/dotghostboard",
                                backup_root=str(backups))
    assert changed == [layout["menu"], layout["login"]]

    menu = Path(layout["menu"]).read_text()
    login = Path(layout["login"]).read_text()
    assert "Exec=/usr/bin/dotghostboard\n" in menu
    assert "Exec=/usr/bin/dotghostboard --startup\n" in login
    assert "X-GNOME-Autostart-enabled=true" in login     # rest kept
    assert oct(os.stat(layout["login"]).st_mode & 0o777) == "0o640"

    (backup_dir,) = list(backups.iterdir())
    saved = sorted(p.name for p in backup_dir.iterdir())
    assert saved == ["0-applications-dotghostboard.desktop",
                     "1-autostart-dotghostboard.desktop"]
    assert layout["old"] in (backup_dir / saved[1]).read_text()
    assert not list(tmp_path.glob("home/*/.dotghost-*"))   # no temp files left


def test_repoint_with_no_launchers_changes_nothing(tmp_path):
    stale = StaleCopy(running="/old", installed="/opt/x", installed_version=None)
    assert repoint_launchers(stale, backup_root=str(tmp_path / "b")) == []
    assert not (tmp_path / "b").exists()


# ── notice ────────────────────────────────────────────────────────────────


def test_message_names_the_copy_version_and_launchers():
    from ui.stale_copy_notice import build_message
    stale = StaleCopy(running="/home/u/.local/opt/old/dotghostboard-app",
                      installed="/opt/dotghostboard/dotghostboard-app",
                      installed_version="2.1.5",
                      launchers=("/h/.local/share/applications/dotghostboard.desktop",
                                 "/h/.config/autostart/dotghostboard.desktop"))
    title, text, button = build_message(stale)
    assert "older copy" in title
    assert "DotGhostBoard 2.1.5 is installed" in text
    assert stale.running in text
    assert "app menu and login" in text
    assert button == "Switch and restart"

    _, text, button = build_message(StaleCopy("/old", "/opt/x", None))
    assert "A newer DotGhostBoard is installed" in text
    assert button == "Open the installed version"


class _Dash:
    pass


def test_attach_records_result_and_survives_a_failing_check(qapp):
    from ui.stale_copy_notice import attach_stale_copy_check
    dash = _Dash()
    assert attach_stale_copy_check(dash, finder=lambda: None) is None
    assert dash._stale_copy is None

    def boom():
        raise RuntimeError("dpkg exploded")
    assert attach_stale_copy_check(dash, finder=boom) is None
    assert dash._stale_copy is None


def test_switch_repoints_and_restarts_not_now_does_nothing(qapp, layout, monkeypatch,
                                                           tmp_path):
    from PyQt6.QtWidgets import QMessageBox

    import ui.stale_copy_notice as notice

    stale = _find(layout)
    calls = []
    monkeypatch.setattr(notice, "repoint_launchers",
                        lambda s: calls.append(("repoint", s)) or [])

    def run(choice):
        def fake_exec(box):
            for b in box.buttons():
                if b.text() == choice:
                    box._chosen = b
            return 0
        monkeypatch.setattr(QMessageBox, "exec", fake_exec)
        monkeypatch.setattr(QMessageBox, "clickedButton", lambda box: box._chosen)
        return notice.show_notice(None, stale, restart=lambda: calls.append("restart"))

    assert run("Not now") is False and calls == []
    assert run("Switch and restart") is True
    assert calls == [("repoint", stale), "restart"]


def test_update_prompt_is_held_back_while_an_old_copy_runs():
    from ui.dashboard_compat import DashboardCompatibilityMixin

    class Topbar:
        shown = False

        def set_update_visible(self, value):
            self.shown = value

    class Dash(DashboardCompatibilityMixin):
        def __init__(self, stale):
            self._stale_copy = stale
            self.topbar = Topbar()
            self.tray_manager = None

        def isVisible(self):
            return True

    stale = StaleCopy("/old", "/opt/x", "2.1.5")
    held = Dash(stale)
    held._on_update_found({"tag_name": "v2.1.5"}, "https://x")
    assert held.topbar.shown is False

    normal = Dash(None)
    normal._on_update_found({"tag_name": "v2.1.6"}, "https://x")
    assert normal.topbar.shown is True
