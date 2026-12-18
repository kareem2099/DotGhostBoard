import sys
import os
import signal
import tempfile
import hashlib
import logging
import stat


def _global_exception_handler(exc_type, exc_value, exc_traceback):
    """
    Catch unhandled exceptions to prevent hard Qt aborts / qFatal crashes.
    """
    logging.getLogger("DotGhostBoard").critical(
        "Unhandled exception in Qt event loop / application:",
        exc_info=(exc_type, exc_value, exc_traceback),
    )


sys.excepthook = _global_exception_handler

# Suppress D-Bus and AT-SPI accessibility spam before any Qt import
os.environ.setdefault("NO_AT_BRIDGE", "1")
os.environ["QT_LOGGING_RULES"] = "*.debug=false;qt.dbus.*=false"
if os.getenv("DOTGHOST_FORCE_WAYLAND") == "1":
    pass
elif (
    os.getenv("DOTGHOST_FORCE_X11") == "1"
    or os.environ.get("XDG_SESSION_TYPE") == "wayland"
):
    os.environ["QT_QPA_PLATFORM"] = "xcb"

from PyQt6.QtWidgets import QApplication  # noqa: E402
from PyQt6.QtCore import Qt, QLockFile, QTimer  # noqa: E402
from PyQt6.QtNetwork import QLocalServer, QLocalSocket  # noqa: E402


def _cleanup_old_appimage():
    """If running as AppImage, check if this specific executable has a leftover
    .old file and remove it."""
    appimage_path = os.environ.get("APPIMAGE")
    if not appimage_path:
        return

    old_file = os.path.abspath(appimage_path) + ".old"
    if os.path.isfile(old_file):
        try:
            os.remove(old_file)
            print(f"[Updater] Cleaned up old update file: {old_file}")
        except OSError as exc:
            print(f"[Updater] Failed to remove old update file: {exc}")


# Secure, per-user, profile-isolated runtime paths
_uid = os.getuid() if hasattr(os, "getuid") else "shared"


def _get_runtime_dir() -> str:
    xdg_runtime = os.environ.get("XDG_RUNTIME_DIR")
    if xdg_runtime:
        path = os.path.abspath(xdg_runtime)

        try:
            st = os.lstat(path)
        except OSError as exc:
            raise RuntimeError(
                f"Invalid XDG_RUNTIME_DIR: {path}: {exc}"
            ) from exc

        if not stat.S_ISDIR(st.st_mode):
            raise RuntimeError(
                f"Invalid XDG_RUNTIME_DIR: {path} is not a directory"
            )

        if hasattr(os, "getuid") and st.st_uid != os.getuid():
            raise RuntimeError(
                f"Invalid XDG_RUNTIME_DIR: {path} is owned by another user"
            )

        return path

    path = os.path.join(
        tempfile.gettempdir(),
        f"dotghostboard-run-{_uid}",
    )

    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        # lstat intentionally does NOT follow symlinks.
        st = os.lstat(path)

        if not stat.S_ISDIR(st.st_mode):
            raise RuntimeError(
                f"Insecure runtime path: {path} is not a directory"
            )

        if hasattr(os, "getuid") and st.st_uid != os.getuid():
            raise RuntimeError(
                f"Insecure runtime path: {path} is owned by another user"
            )

        # Safe now: verified real directory + correct owner.
        os.chmod(path, 0o700)
    except OSError as exc:
        raise RuntimeError(
            f"Unable to create secure runtime directory: {path}: {exc}"
        ) from exc

    return path


_runtime_dir = _get_runtime_dir()

_profile = os.path.realpath(
    os.getenv("DOTGHOST_HOME")
    or os.path.join(os.path.expanduser("~"), ".config", "dotghostboard")
)
_profile_hash = hashlib.sha256(_profile.encode("utf-8")).hexdigest()[:12]

SERVER_NAME = os.path.join(
    _runtime_dir, f"dotghostboard-{_uid}-{_profile_hash}.sock"
)
LOCK_FILE_PATH = os.path.join(
    _runtime_dir, f"dotghostboard-{_uid}-{_profile_hash}.lock"
)


def _create_dashboard(
    *, startup_locked: bool, active_key: bytes | None, _allow_recovery=True
):
    """
    Report an unreadable Vault at startup without resetting encrypted data.
    """
    from core.security.vault import VaultUnlockError
    from PyQt6.QtWidgets import QMessageBox
    from ui.dashboard import Dashboard
    from core.services.security_service import SecurityService

    try:
        service = SecurityService()
        if active_key is not None:
            service.set_session_key(active_key)
            if service.vault.independent_password:
                from ui.vault.vault_controller import VaultController
                from ui.vault.unlock_dialog import VaultUnlockDialog

                controller = VaultController(service.vault)
                dialog = VaultUnlockDialog(controller)
                try:
                    from ui.window_utils import (
                        prepare_dialog_for_current_workspace,
                    )

                    prepare_dialog_for_current_workspace(dialog)
                    if dialog.exec() != dialog.DialogCode.Accepted:
                        service.lock()
                        return None
                finally:
                    controller._idle_timer.stop()
                    controller._recovery_timer.stop()
                    dialog.deleteLater()
        return Dashboard(
            startup_locked=startup_locked, security_service=service
        )
    except VaultUnlockError:
        logging.getLogger("DotGhostBoard").error(
            "Startup Vault unlock failed", exc_info=True
        )
        from core.security.vault.recovery import config_path

        if _allow_recovery and config_path().exists():
            from ui.vault.recovery_dialog import RecoveryDialog

            dialog = RecoveryDialog()
            try:
                from ui.window_utils import (
                    prepare_dialog_for_current_workspace,
                )

                prepare_dialog_for_current_workspace(dialog)
                if (
                    dialog.exec() == dialog.DialogCode.Accepted
                    and not dialog.opened_new_profile
                ):
                    return _create_dashboard(
                        startup_locked=startup_locked,
                        active_key=active_key,
                        _allow_recovery=False,
                    )
                return None
            finally:
                dialog.deleteLater()
        QMessageBox.critical(
            None,
            "Could not open The Vault",
            "DotGhostBoard could not read or unlock the Vault key.\n\nThe "
            "key data may be damaged or unavailable. The app will close "
            "safely; your Vault has not been reset or deleted.\n\nCheck "
            "your Vault file and backups before trying again.",
        )
        return None


def main():
    _cleanup_old_appimage()

    if any(arg in sys.argv for arg in ("--help", "-h")):
        print(
            "DotGhostBoard — Modern, privacy-focused Linux clipboard "
            "manager\n\nUsage: dotghostboard [OPTIONS]\n\nOptions:\n  -h, "
            "--help                 Show this help message and exit\n  "
            "-s, --spotlight            Show or toggle Spotlight search "
            "overlay\n  -t, --toggle               Toggle dashboard "
            "visibility\n  --show                     Show dashboard "
            "window\n  --recover                  Open Vault recovery "
            "before signing in\n  -m, --minimized, --tray,   Start "
            "minimized to system tray\n      --startup, --background\n\n"
            "Environment Variables:\n  DOTGHOST_HOME              Custom "
            "profile/config directory\n  DOTGHOST_NO_EWMH=1         "
            "Disable EWMH window migration across workspaces\n"
        )
        sys.exit(0)

    # ── Startup flags ──────────────────────────────────────────────────────
    startup_flags = (
        "--startup",
        "--background",
        "--minimized",
        "--tray",
        "-m",
    )
    is_startup_mode = any(arg in sys.argv for arg in startup_flags)
    is_spotlight_mode = any(
        arg in sys.argv for arg in ("--spotlight", "-s", "spotlight")
    )
    is_toggle_mode = any(
        arg in sys.argv for arg in ("--toggle", "-t", "toggle")
    )

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    app.setApplicationName("DotGhostBoard")
    app.setQuitOnLastWindowClosed(False)

    # ── Global theme ──────────────────────────────────────────────────────
    from core.paths import resource_path

    _qss_file = resource_path("ui", "ghost.qss")
    if os.path.exists(_qss_file):
        try:
            with open(_qss_file, "r", encoding="utf-8") as _f:
                app.setStyleSheet(_f.read())
        except OSError:
            pass

    # ── Single Instance Guard: QLockFile authority + QLocalServer IPC ─────
    lock_file = QLockFile(LOCK_FILE_PATH)
    # Long-lived application lock: Qt explicitly recommends 0 so time-based
    # stale
    # detection is disabled, and Qt relies strictly on OS PID/process check.
    lock_file.setStaleLockTime(0)

    if not lock_file.tryLock(100):
        if is_startup_mode:
            # An active instance is already running and monitoring in
            # background
            sys.exit(0)

        # Forward command over IPC socket: 'spotlight', 'toggle', or default
        # 'show'
        if "--recover" in sys.argv:
            cmd = b"recover"
        elif is_spotlight_mode:
            cmd = b"spotlight"
        elif is_toggle_mode:
            cmd = b"toggle"
        else:
            cmd = b"show"

        socket = QLocalSocket()
        for _ in range(4):
            socket.abort()
            socket.connectToServer(SERVER_NAME)
            if socket.waitForConnected(250):
                socket.write(cmd)
                socket.waitForBytesWritten(500)
                socket.disconnectFromServer()
                print(
                    "[Main] Another instance is running, sent "
                    f"{cmd.decode()}"
                    " command and exiting."
                )
                sys.exit(0)

        print("[Main] Instance lock is held, but IPC server is unavailable.")
        sys.exit(1)

    # Primary instance acquired lock: initialize IPC server
    QLocalServer.removeServer(SERVER_NAME)
    server = QLocalServer()
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
    if not server.listen(SERVER_NAME):
        print(
            "[IPC] Could not start local server on "
            f"{SERVER_NAME}"
            " — continuing without IPC."
        )
        server = None

    window = None
    exit_code = 0
    try:
        # Unix signal handling:
        # Python signal handlers run on the main interpreter thread.
        # While Qt's native event loop is idle, Python may not regain control
        # promptly.
        # This lightweight timer periodically returns control to Python so
        # SIGINT/SIGTERM
        # handlers can call app.quit() and perform a graceful shutdown.
        sig_timer = QTimer(app)
        sig_timer.setInterval(250)
        sig_timer.timeout.connect(lambda: None)
        sig_timer.start()

        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: app.quit())

        # Clean up any leftover legacy autostart entries
        from core.autostart import migrate_legacy_entries

        migrate_legacy_entries()

        # Initialize storage database schema
        from core.storage import init_db

        init_db()
        from core.security.credential_transaction import recover

        try:
            recover()
        except Exception:
            from PyQt6.QtWidgets import QMessageBox

            QMessageBox.critical(
                None, "Credential recovery required",
                "Could not finish the interrupted password change. "
                "Check profile storage and restart DotGhostBoard.")
            sys.exit(1)

        # ── Eclipse: startup lock ──────────────────────────────────────────
        from core.crypto import has_master_password
        from ui.lock_screen import LockScreen

        active_key = None
        startup_locked = False

        from core.security.vault.recovery_restore import needs_recovery

        if "--recover" in sys.argv or needs_recovery():
            from ui.vault.recovery_dialog import RecoveryDialog
            from ui.window_utils import prepare_dialog_for_current_workspace

            recovery = RecoveryDialog()
            prepare_dialog_for_current_workspace(recovery)
            try:
                if recovery.exec() != recovery.DialogCode.Accepted:
                    sys.exit(1)
                if recovery.opened_new_profile:
                    sys.exit(0)
            finally:
                recovery.deleteLater()

        if has_master_password():
            if is_startup_mode:
                # On system boot/autostart, do not block login with a modal
                # window.
                # Start dashboard in locked state; unlocking happens on demand.
                startup_locked = True
            else:
                from ui.window_utils import (
                    prepare_dialog_for_current_workspace,
                )

                lock = LockScreen(setup=False)
                prepare_dialog_for_current_workspace(lock)
                result = lock.exec()
                if result != LockScreen.DialogCode.Accepted:
                    # Locked out → quit gracefully (finally block runs)
                    sys.exit(0)
                active_key = lock.get_key()
                lock.deleteLater()

        # ── Dashboard ──────────────────────────────────────────────────────
        window = _create_dashboard(
            startup_locked=startup_locked, active_key=active_key
        )
        active_key = None
        if window is None:
            sys.exit(1)

        if is_spotlight_mode:
            window.show_spotlight()
        elif not is_startup_mode:
            window.show()

        # ── IPC: handle show / spotlight / toggle commands from subsequent
        # launches ───
        def handle_new_connection():
            client = server.nextPendingConnection()
            if client is None:
                return

            try:
                if client.waitForReadyRead(500):
                    message = (
                        bytes(client.readAll())
                        .decode("utf-8", errors="replace")
                        .strip()
                    )
                    if message == "show":
                        window.show_and_raise()
                    elif message == "spotlight":
                        window.show_spotlight()
                    elif message == "toggle":
                        window.toggle_visibility()
                    elif message == "recover":
                        from ui.vault.wiring import open_recovery

                        open_recovery(window)
            finally:
                client.disconnectFromServer()
                client.deleteLater()

        if server is not None:
            server.newConnection.connect(handle_new_connection)

        exit_code = app.exec()
    finally:
        # Ensure threads are stopped before the interpreter starts destroying
        # objects
        if window is not None:
            from PyQt6.QtCore import QCoreApplication, QEvent

            app.setProperty("main_dashboard", None)
            window.close()
            window.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

        if server is not None:
            server.close()
            QLocalServer.removeServer(SERVER_NAME)
        if lock_file.isLocked():
            lock_file.unlock()

    sys.exit(exit_code)


if __name__ == "__main__":
    main()
