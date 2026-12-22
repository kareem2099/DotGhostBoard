# 👻 DotGhostBoard

> **Clipboard, Vault & 2FA** for Linux — encrypted and offline. Part of the [**DotSuite**](https://dotsuite.dev/en) toolkit. **[Product page](https://dotsuite.dev/en/product/dotghostboard)**

[![Ecosystem - DotSuite](https://img.shields.io/badge/Ecosystem-DotSuite-00b4d8?style=flat-square&labelColor=333333)](https://dotsuite.dev/en)

![Version](https://img.shields.io/badge/version-v2.2.1-238636?style=flat-square&labelColor=0f0f0f)
![Codename](https://img.shields.io/badge/codename-Sentinel-238636?style=flat-square&labelColor=0f0f0f)
![Python](https://img.shields.io/badge/python-3.11+-238636?style=flat-square&labelColor=0f0f0f)
![PyQt6](https://img.shields.io/badge/PyQt6-6.6+-238636?style=flat-square&labelColor=0f0f0f)
![Platform](https://img.shields.io/badge/platform-Linux-238636?style=flat-square&labelColor=0f0f0f)
![Tests](https://img.shields.io/badge/tests-1124%20passed-238636?style=flat-square&labelColor=0f0f0f)
![License](https://img.shields.io/badge/license-Apache--2.0-238636?style=flat-square&labelColor=0f0f0f)

## Contents

- [What is DotGhostBoard?](#what-is-dotghostboard)
- [Features](#features)
- [Android companion](#android-companion)
- [Project Structure](#project-structure)
- [Requirements](#requirements)
- [Download](#-download)
- [Installation](#installation)
- [Usage](#usage)
- [Media Vault](#media-vault)
- [Running Tests](#running-tests)
- [Roadmap](#roadmap)
- [Contributing](#contributing)
- [License](#license)

---

## What is DotGhostBoard?

DotGhostBoard is a lightweight, privacy-first clipboard manager built natively for Linux. It runs silently in the background, capturing everything you copy — text, images, and video paths — and stores them locally in a SQLite database. No cloud. No telemetry. No Electron.

Think **Ditto** (Windows) or **CopyQ** (Linux) — but built for the DotSuite ecosystem with a Kali-native dark aesthetic.

<img src="data/assets/demo-ui.gif" width="100%" alt="DotGhostBoard UI Demo" />

<img src="data/assets/demo-capture.gif" width="100%" alt="DotGhostBoard Capture Demo" />

---

## Features

- **Text capture** — Clipboard change events capture fast copies, with polling as a fallback; leading spaces and trailing line breaks are preserved
- **Image capture** — Screenshots and copied images are checked against capture policies before saving as `.png`; duplicate detection compares pixels
- **Video path detection** — Detects copied file paths for `.mp4`, `.mkv`, `.avi`, and more
- **Pin system** — Pin important items; they are protected from deletion forever
- **Persistent storage** — SQLite database survives reboots
- **Real-time search** — Combine text, tag, and collection filters; incoming clips respect the active view
- **Clear history** — Wipe unpinned items in one click (pinned items always stay); completion is reported after deletion finishes, and failures remain visible
- **System tray** — Lives quietly in your tray, always available
- **Global Shortcuts** — `Ctrl+Alt+V` toggles the dashboard from anywhere; `Ctrl+Alt+Space` opens the floating Spotlight search overlay (GNOME & XFCE native)
- **Tiling Window Manager Support (EWMH)** — Seamless cross-workspace migration upon summon (`Ctrl+Alt+V`, `dotghostboard --toggle`) on Qtile, Openbox, and EWMH-compliant window managers; migrates to your active workspace and focuses without hiding
- **Spotlight Quick Search** — Floating, instant clipboard search overlay (`Ctrl+Alt+Space`); search, navigate with arrows, copy, and close instantly with zero window flicker; protected by Eclipse Master Password
- **In-Dashboard Search** — `Ctrl+F` instantly focuses and selects the search bar within the main dashboard
- **App icon** — Auto-generated neon ghost icon via `scripts/generate_icon.py`
- **Dark Neon UI** — Custom QSS theme built for dark desktops
- **Settings panel** — ⚙ Max history limit, privacy clear-on-exit, theme toggle
- **Desktop notifications** — Settings → Notifications → Enable desktop notifications → Save.
  Changes apply immediately; security alerts, update alerts, and notification sounds can be
  controlled separately. Disabling desktop notifications keeps secret protection active.
- **Unified unlock and Vault-aware protection** — By default, enter your Master Password once
  to unlock both Dashboard and Vault. Settings → Eclipse → Vault Password can enable an
  independent password, requested immediately after Dashboard authentication. Reviewing
  queued captures waits for both steps. Secret recognition is initialized before replay, so
  ordinary text is recorded immediately and stored Vault values stay out of history and
  sync even with heuristic detection disabled. The Vault still auto-locks independently
  after its idle timeout; recognition continues until the application exits. Locking the
  whole session locks both. Unified unlock was introduced in v2.1.3.
- **Dashboard auto-lock** — Optional in Settings → Eclipse: Disabled (default), 5 minutes,
  30 minutes, or 1 hour of inactivity. Locking hides Dashboard and Spotlight and clears
  decryption keys. After one authenticated setup in the updated version, autostart records
  copies immediately at desktop login, before entering the app password. These copies are
  sealed with a public key; the password remains required to open history and the Vault.
  Unlock replays pending copies through Vault recognition; stored secrets are excluded and
  new suspected secrets are saved as encrypted Eclipse items. API and LAN sync stay stopped
  while locked, and pending copies are never broadcast during replay. Pause Monitoring
  explicitly stops capture; tray status shows the difference. The Vault keeps its separate
  idle lock. Enable Launch at Startup using the updated executable.
- **Imported-password protection** — The password field of CSV-imported records is also
  recognized independently of the full username/URL/notes record, including existing
  imports. An unreadable Vault key displays an error and exits safely without resetting data.
- **Backup & Recovery** — Settings → Recovery lets you select entries or enable All items / Auto Sync.
  The latest encrypted copy updates after changes; daily, weekly, or monthly versions are
  retained separately from safety/manual copies. Choose a folder and backup passphrase,
  preview and restore versions, or recover into a new profile if the original is lost.
  Scheduled work runs while the app and Vault are unlocked and catches up on unlock.
  [Setup, retention, failure handling, and restore guide](docs/vault-recovery.md).
- **Keyboard navigation** — `↑`/`↓` to move between cards, `Enter` to copy, `Esc` to clear focus
- **Double-click to paste** — Double-click any card to copy it instantly
- **Standalone autostart** — `scripts/setup_autostart.py` sets up boot entry without bash
- **Image thumbnail previews** — Lazy-loaded thumbnails capped at 300×180px; deferred rendering via `QTimer.singleShot`
- **Video thumbnails via ffmpeg** — First-frame extraction from video files; background thread processing; graceful fallback if ffmpeg unavailable
- **Auto-cleanup** — Configurable `max_captures` limit (default 100); oldest unpinned captures deleted from disk on startup
- **Image viewer popup** — Full-size image preview with smooth scaling; `Ctrl+C` to copy image; `Escape` to close
- **Copy image to clipboard** — Image items now copy actual image data (not file path) back to clipboard
- **Drag & drop reorder** — Reorder persists atomically via `sort_order`, including when older pages have not been loaded; pinned cards stay above unpinned cards
- **Tag system** — Assign custom `#tags` to any item; colored chip display with rotating 6-palette colors; inline autocomplete from existing tags

<img src="data/assets/1.3.0-tag.gif" width="100%" alt="Tag System Demo" />

- **Combined search** — Search by text and tag simultaneously (e.g. `"python #code"`); tag-only filter works on all item types
- **Collections & Drag-and-Drop** — Group items into named folders; sidebar panel with click-to-filter, right-click to rename/delete. Features intuitive drag-and-drop interface for organizing items.

<img src="data/assets/demo-drag-and-drop.gif" width="100%" alt="Drag and Drop Collections Demo" />

- **Multi-select** — `Ctrl+Click` to toggle, `Shift+Click` for range selection; neon green `✓` overlay on selected cards

<img src="data/assets/1.3.0-Multi-Select.gif" width="100%" alt="Multi-Select Demo" />

- **Local Encryption (Eclipse Mode)** — Secure sensitive clipboard items using AES-256 encryption. Items are hidden and locked behind a Secret Overlay until explicitly revealed.

<img src="data/assets/demo-eclipse-encryption.gif" width="100%" alt="Local Encryption Demo" />

- **Session Lock & Master Password** — Protect your entire dashboard with a Master Password. Features automatic timeout locking and a stylish blurred lock screen.

<img src="data/assets/demo-session-lock.gif" width="100%" alt="Session Lock Demo" />

- **Advanced Settings & Pro UI** — Comprehensive control over Stealth Mode, App Filters, Auto-lock timeouts, and a beautiful DotSuite licensing/about page.

<img src="data/assets/demo-settings-and-about.gif" width="100%" alt="Settings and About Demo" />

- **Bulk actions toolbar** — Appears when 2+ selected: Pin All, Unpin All, Add Tag, Export, Delete All, Cancel
- **Export** — Export selected items to `.txt` (timestamped blocks) or `.json` (structured data with tags)
- **Global tag manager** — ⚙ Settings → "Manage Tags…"; rename or delete tags across all items in one click
- **Drag & drop visual feedback** — Ghost pixmap with neon border while dragging; source card dims to 35%; drop targets highlight with dashed green border

- **E2EE Local Network Sync (Nexus)** — End-to-end encrypted clipboard synchronization across your local network. AES-256-GCM protection with X25519 (ECDH) handshakes.
- **mDNS Auto-Discovery** — Zero-config discovery of peers on the same WiFi.
- **REST API** — Token-protected API for history and item pushing, answering only on this machine because the token travels in plain HTTP. Pairing and peer sync stay available on the local network. Request bodies are limited to 1 MiB.
- **CLI Companion** — `dotghost push` and `dotghost pop` from your terminal for seamless shell workflow.
- **Secure Device Pairing** — PIN-protected handshakes to ensure unauthorized devices can't intercept your sync data.
- **The Vault Subsystem (`Ctrl+Shift+V`)** — Dedicated encrypted drawer panel (`vault.db`) with envelope encryption (domain-separated KEK + per-database DEK), masked secrets, search filtering, category pills, constant-time deduplication, and auto-scrubbing. Features an expanded 380px drawer with a clean two-row header and an informative Empty State Tips Card.
- **Zero-Log Secret Detector** — Shannon entropy analysis & regex heuristics detecting API keys, tokens, and passwords on copy, offering one-click "Send to Vault" and auto-scrub actions without leaving plaintext in history.
- **Desktop Notifications** — Native FreeDesktop desktop notifications (`notify-send`) with interactive click-to-summon callbacks.
- **Copy Count Badge** — Each card shows a live pill badge (`×2`, `×5`, `×10+`) tracking how many times an item has been copied. Color escalates from teal → orange → 🔥 as the count grows.
- **Auto-Pin Suggestion** — At `×5` copies a non-blocking toast appears suggesting you pin the item. At `×10` the item is **auto-pinned silently** so frequently-used text is always protected from deletion.
- **Smart Auto-Tagging (Leviathan)** — Zero-overhead rules engine automatically categorizes incoming clips (`#link`, `#code`, `#json`, `#secret`, `#email`, `#ip`, `#phone`, `#path`, `#hash`) using local regex heuristics.
- **Contextual Smart Actions** — Inline card actions tailored to content type: `🔗 Open Link` in browser, `{ } Format JSON` with indentation, `✉ Compose` email, `📡 Copy IP`, or `🛡 → Vault` to securely encrypt credentials.
- **Built-in Vault Password & Token Generator** — Cryptographically strong password/token generator in Add/Edit Secret dialog (`⚡ Generate`) with customizable length, symbols, and live Shannon entropy strength bar.
- **Vault Password History** — Retains last 3 previous encrypted password versions (`vault_item_history`) with single-click reveal, copy, or revert via dedicated `📜` history modal dialog.
- **Vault Encrypted Export & Import (`.vault`)** — New AES-256-GCM backup packages use Argon2id (64 MiB, 3 passes, 1 lane). Legacy PBKDF2 backups remain readable. Exports include all secrets, 3-version history, and expiry dates.
- **Secret Expiration Dates & Status Badges** — Optional expiration dates on vault items (`30d`, `90d`, `180d`, `1y`, or custom date picker) with live visual card status badges (`⛔ EXPIRED`, `⚠️ Xd left`, `⏳ YYYY-MM-DD`).
- **Vault Plaintext History Sweep** — Deleting or scrubbing a secret from The Vault automatically purges any lingering unencrypted plaintext copies from clipboard history.
- **Dynamic Auto-Purge History** — Configurable history threshold dynamically enforced from Settings, auto-purging oldest unpinned items while respecting pin immunity.
- **Unified Password Input & Masking (`PasswordInputWidget`)** — Reusable password input with integrated `👁️ / 🙈` eye toggle, unified design system, and compact, balanced spacing across both App Session Lock and Vault Unlock screens.
- **Modern Typography & Aesthetic** — Clean sans-serif UI typography (`Inter` / `Noto Sans`), muted dark-slate theme, refined card padding, compact 26×26 action buttons, and customizable shortcuts button in Settings.
- **Mouse Selection Monitoring (PRIMARY Selection)** — Optional automatic capture of text highlighted with the mouse (X11 `PRIMARY` selection, Issue #2) with 450ms anti-flood debouncing and smart 3-way consolidation (forward append, backward prepend, recoil boundary trimming).
- **Dynamic Primary-to-Clipboard Sync** — Synchronizes accepted mouse selections to `CLIPBOARD` (`Ctrl+V`) without echo loops. Blocked selections and suspected or stored secrets are not mirrored automatically.
- **Card Middle-Click to PRIMARY** — Middle-clicking any item card (`Qt.MouseButton.MiddleButton`) instantly copies its contents into the Linux `PRIMARY` selection buffer for native X11 middle-click pasting.
- **Mouse Clip Badge (`🖱️ mouse`)** — Distinct emerald pill badge rendered on cards captured via mouse drag to easily differentiate from manual `Ctrl+C` keyboard copies.
- **Subtle Audio Feedback** — Configurable non-blocking sound feedback on clipboard capture with 4 built-in synthesized presets (`Ghost Pop`, `Crystal Chime`, `Tactile Click`, `Cyber Beam`) and custom audio file chooser (`.wav`, `.mp3`, `.ogg`, `.flac`).
- **Vault Multi-Format CSV Importer** — Dedicated wizard for The Vault supporting Bitwarden, KeePassXC, 1Password, Google Chrome, and generic CSV credential exports with preview table and duplicate protection.
- **Media Vault (`Ctrl+Shift+M`)** — Encrypted library for copied images and local photos and videos, including HEIC/HEIF photos, with folders, tags, favorites, a 10 GiB default limit, and passphrase-encrypted `.dgm` backups. [Details](#media-vault).
- **Built-in Authenticator (2FA)** — Live two-factor codes in the Vault's **2FA** tab, with a countdown and the next code. Add accounts by scanning the QR code on screen, or import from Google Authenticator, Aegis, 2FAS, Bitwarden and Steam Desktop Authenticator. Steam Guard codes, favorites, codes in Spotlight and the tray, an encrypted Aegis-format export, and a coverage check for sites with a password but no 2FA. [Details](#built-in-authenticator).
- **2FA Backup Code Import** — Import recovery codes from a `.txt` export (UTF-8 or UTF-16, up to 64 KiB). Detected codes are listed for review before they are saved.
- **Token Expiry Reminders** — Tray notifications 24 hours before an API token in The Vault expires and when it does. **Remind me on my phone** shows a QR code that DotGhostBoard for Android scans to remind you there too.
- **Crash-Safe Password Changes** — Changing or removing the master password is journaled. If the app stops midway, the next launch finishes or rolls back the change before anything else runs.

**Native Desktop Integration:**
DotGhostBoard integrates seamlessly with desktop environment dock and app launcher.

<img src="data/assets/dock-icon.png" width="100%" alt="Kali Dock Integration" />

---

## Android companion

**[DotGhostBoard for Android](https://dotsuite.dev/en/product/dotghostboard-android)** brings the encrypted history and Vault to your phone, with a privacy keyboard and an offline build that has no network permission. It's in alpha.

| Shared with this app | How |
|---|---|
| `.vault` backups | Export on either side and import on the other. |
| Token reminders | Scan the **Remind me on my phone** QR code. |
| 2FA accounts | **2FA → ⋯ → Send to phone** shows a transfer code and QR codes for the phone's camera; **Receive from phone** reads the phone's codes with the webcam. No network, encrypted with the transfer code ([format](docs/mobile/qr-bridge.md)). |
| Secret detection and tags | Both apps pass the same test vectors, generated by `scripts/generate_test_vectors.py` into `tests/vectors/`. |

Design notes: the [desktop changes it needs](docs/mobile/desktop-changes.md) and the [QR bridge format](docs/mobile/qr-bridge.md).

---

## Project Structure

```
DotGhostBoard/
├── main.py                          # Entry point + IPC local server (--toggle, --spotlight)
├── core/
│   ├── constants.py                 # App-wide constants (PAGE_SIZE, thresholds)
│   ├── config.py                    # Runtime configuration helpers
│   ├── paths.py                     # XDG path resolution
│   ├── crypto.py                    # AES-256-GCM + HKDF domain-separated key derivation
│   ├── notifications.py             # FreeDesktop notification dispatcher (action callbacks)
│   ├── window_manager.py            # Pure ctypes EWMH X11 window management
│   ├── watcher.py                   # Clipboard Orchestrator → Backend + Pipeline
│   ├── shortcuts.py                 # Global desktop shortcut manager (GNOME/XFCE)
│   ├── autostart.py                 # Modular XDG autostart desktop entry manager
│   ├── sync_engine.py               # E2EE background push worker (Nexus)
│   ├── network_discovery.py         # Zeroconf mDNS peer discovery (Nexus)
│   ├── api_server.py                # Local REST API & Handshake handler (Nexus)
│   ├── pairing.py                   # PIN-based ECDH handshake logic (Nexus)
│   ├── updater.py                   # GitHub auto-updater engine
│   ├── app_filter.py                # App whitelist/blacklist (Eclipse)
│   ├── media.py                     # Image/video handler
│   ├── audio.py                     # Non-blocking audio dispatcher (pw-play, paplay, aplay, mpv)
│   ├── clipboard/                   # Clipboard pipeline & backend abstraction
│   │   ├── events.py                # ClipboardEvent, CaptureDecision, Action enum
│   │   ├── pipeline.py              # Pure policy engine (no Qt dependency)
│   │   ├── backend.py               # ClipboardBackend Protocol
│   │   └── backends/qt_backend.py   # Qt change events, polling fallback, PRIMARY debounce
│   ├── security/                    # Security domain layer
│   │   ├── detector.py              # SecretDetector (regex & entropy heuristics)
│   │   ├── auto_tagger.py           # Rules-based auto-tagging engine (Leviathan)
│   │   ├── capture_inbox.py         # X25519-sealed captures made before unlock
│   │   ├── credential_transaction.py# Journaled, recoverable master password changes
│   │   ├── profile_access.py        # Profile lock between key changes and capture
│   │   └── vault/                   # Vault: isolated vault.db + DEK envelope encryption
│   │       ├── media_store.py       # Encrypted Media Vault storage (per-file X25519)
│   │       ├── media_backup.py      # Passphrase-encrypted .dgm media backups
│   │       ├── backup_codes.py      # 2FA backup code reader for .txt exports
│   │       └── expiry_reminders.py  # Token expiry schedule and phone QR codes
│   ├── services/                    # Business logic layer (Qt-free)
│   │   ├── history_service.py       # Clipboard item queries, pins, tags, copy thresholds
│   │   ├── collection_service.py    # Collection management & categorization
│   │   ├── security_service.py      # Session lock, password lifecycle, Eclipse encryption
│   │   └── sync_service.py          # Peer trust & LAN sync orchestration
│   └── storage/                     # Persistence layer
│       ├── database.py              # Context-managed SQLite connection
│       ├── migrations.py            # Versioned schema migrations
│       ├── __init__.py              # Backward-compatible facade
│       └── repositories/
│           ├── clips.py             # Clipboard item CRUD, encryption, search
│           ├── tags.py              # Tag normalization & global rename/delete
│           ├── collections.py       # Collection categorization
│           ├── peers.py             # Trusted device credentials
│           └── stats.py             # Header metrics & copy counts
├── ui/
│   ├── dashboard.py                 # Window shell + signal bus (Orchestrator ≤ 500 LOC)
│   ├── dashboard_compat.py          # DashboardCompatibilityMixin architectural shim
│   ├── window_utils.py              # EWMH cross-workspace migration & dialog modality
│   ├── components/                  # Isolated UI layout components
│   │   ├── __init__.py              # Component exports
│   │   ├── sidebar.py               # SidebarWidget (collections & devices layout)
│   │   ├── topbar.py                # TopBarWidget (header, logo, stats, action buttons)
│   │   ├── cards_view.py            # CardsView (QScrollArea container & DnD signals)
│   │   ├── bulk_toolbar.py          # BulkToolbar (HintStrip & BulkBar)
│   │   └── tray_manager.py          # DashboardTrayManager (tray icon, context menu, tooltips)
│   ├── controllers/                 # Behavioral QObject controllers
│   │   ├── history_controller.py    # Card lifecycle, pagination, search, pin/copy/delete
│   │   ├── collection_controller.py # Sidebar, drag-drop, collection CRUD
│   │   ├── security_controller.py   # Lock/unlock, secret copy, Eclipse encrypt/decrypt
│   │   ├── sync_controller.py       # Peer pairing, device list, broadcast
│   │   └── update_controller.py     # Update check worker and notification trigger
│   ├── vault/                       # The Vault UI subsystem
│   │   ├── vault_panel.py           # Slide-out Vault drawer widget (two-row header & tips card)
│   │   ├── vault_controller.py      # Vault lifecycle & duplicate detector
│   │   ├── secret_card.py           # Masked secret card with reveal/copy/scrub
│   │   ├── secret_dialog.py         # Add/Edit secret modal
│   │   ├── history_dialog.py        # Password history viewer & version revert modal
│   │   ├── backup_dialog.py         # Passphrase modal for encrypted export & import (.vault)
│   │   ├── csv_import_dialog.py     # CSV credential import wizard modal (Bitwarden, KeePassXC)
│   │   ├── unlock_dialog.py         # Vault master password unlock dialog
│   │   ├── send_to_vault.py         # Bridge from clipboard cards to Vault
│   │   ├── media_gallery.py         # Media Vault library window
│   │   ├── media_capture.py         # Automatic encrypted media capture
│   │   ├── media_viewer.py          # Photo zoom and video playback
│   │   └── expiry_reminders.py      # Tray reminders and phone QR dialog
│   ├── widgets/                     # Modular widget package
│   │   ├── item_card.py             # Full clipboard card widget
│   │   ├── stats_header.py          # Header stats bar
│   │   ├── pin_toast.py             # Non-blocking pin suggestion toast
│   │   ├── tag_chip.py              # Tag chip widget
│   │   ├── tag_input.py             # Inline tag autocomplete input
│   │   └── password_input.py        # Composite PasswordInputWidget with eye visibility toggle
│   ├── spotlight.py                 # Floating Spotlight quick search overlay
│   ├── settings/                    # Settings package (decomposed)
│   │   ├── __init__.py              # Backward-compatible facade
│   │   ├── _io.py                   # Settings I/O and defaults
│   │   ├── dialog.py                # SettingsDialog orchestrator shell
│   │   └── pages/                   # Tab builders (General, Security, API, About)
│   ├── tag_manager.py               # Standalone TagManagerDialog
│   ├── lock_screen.py               # Session lock screen
│   ├── pairing_dialog.py            # Device pairing UI (Nexus)
│   ├── updater_dialog.py            # GUI for GitHub updates
│   ├── update_log_screen.py         # Update installation log & process relauncher
│   └── ghost.qss                    # Dark Neon theme stylesheet
├── cli/
│   └── dotghost.py              # Command-line companion (push, pop, spotlight, toggle)
├── data/
│   ├── icons/                   # Generated app icons + ghost.svg source
│   ├── captures/                # Sample captures (.png)
│   ├── assets/                  # GIFs, screenshots, demo media
│   └── settings.json            # Bundled default settings template
├── scripts/
│   ├── generate_icon.py         # Draws ghost icon at 16/32/48/64/128/256px
│   ├── generate_test_vectors.py # Shared crypto and detection vectors for Android
│   ├── generate_sounds.py       # Wave audio synthesizer generating custom UI feedback presets
│   ├── install.sh               # Autostart + shortcut + CLI symlinker
│   ├── setup_shortcuts.py       # Desktop shortcut configurator (GNOME/XFCE)
│   ├── build_appimage.sh        # AppImage builder
│   └── setup_autostart.py       # Standalone Python autostart installer
├── tests/
│   ├── test_primary_selection.py# Primary selection, mouse ergonomics & audio tests
│   ├── test_api.py              # REST API & Sync tests
│   ├── test_autostart.py        # Autostart manager tests
│   ├── test_eclipse.py          # Encryption & Security tests
│   ├── test_ipc_spotlight.py    # IPC, Spotlight & Shortcuts tests (220 total passed)
│   ├── test_media.py            # Media detection tests
│   ├── test_runtime_dir.py      # Runtime directory tests
│   └── test_storage.py          # Database CRUD tests
├── docs/
│   ├── security-model.md        # Exact guarantees, migrations, and limits
│   ├── vault-recovery.md        # Recovery setup and restore guide
│   └── mobile/                  # Android roadmaps and desktop changes
├── roadmap(v1.x).md
├── CHANGELOG.md
├── requirements.txt
├── pytest.ini
└── .gitignore
```

---

## Requirements

| Dependency | Version  |
|------------|----------|
| Python     | 3.11+    |
| PyQt6      | 6.6.0+   |
| Pillow     | 11.3+    |
| pillow-heif | 1.0+ (HEIC/HEIF photos in the Media Vault) |
| qrcode     | 8.2+ (phone reminder QR codes) |
| cryptography | 44.0.0+ (Argon2id support) |
| zeroconf, requests | Any recent version |
| pytest, pytest-qt | 7.0.0+ (tests only) |

Optional: `ffmpeg` for video thumbnails, and Qt Multimedia codecs for Media Vault video playback.

---

## 📥 Download

Packages below are for **v2.2.1**.

**Binary compatibility:** packages are built by GitHub Actions on Ubuntu 22.04, and
CI checks that no bundled library needs a newer glibc than 2.35. They run on
Ubuntu 22.04, Debian 12 and newer, Kali and Arch. CI also starts the DEB and the
AppImage on a clean Ubuntu 22.04. The AppImage doesn't need libfuse2.

- 🐧 **[AppImage](https://github.com/kareem2099/DotGhostBoard/releases/download/v2.2.1/DotGhostBoard-2.2.1-x86_64.AppImage)** — Portable Linux build
- 📦 **[DEB](https://github.com/kareem2099/DotGhostBoard/releases/download/v2.2.1/dotghostboard_2.2.1_amd64.deb)** — Debian / Ubuntu / Kali
- 📦 **[Arch package](https://github.com/kareem2099/DotGhostBoard/releases/download/v2.2.1/dotghostboard-2.2.1-1-x86_64.pkg.tar.zst)** — `.pkg.tar.zst`
- 🗜️ **[Portable tarball](https://github.com/kareem2099/DotGhostBoard/releases/download/v2.2.1/dotghostboard_2.2.1_amd64.tar.gz)** — Extract & run on compatible Linux systems

---

## Installation

### Option A — System Python (Kali Linux)

PyQt6 and Pillow are usually pre-installed on Kali:

```bash
git clone https://github.com/kareem2099/DotGhostBoard.git
cd DotGhostBoard
python3 main.py
```

### Option B — Virtual Environment (Recommended)

```bash
git clone https://github.com/kareem2099/DotGhostBoard.git
cd DotGhostBoard

# Create isolated environment
python3 -m venv venv --system-site-packages
source venv/bin/activate

# Install dependencies
pip install -r requirements.txt

# Generate app icon (run once)
python3 scripts/generate_icon.py

# Run
python3 main.py
```

### Option C — pip install (PyPI)

> **Note:** PyPI package publication is planned; use DEB, AppImage, or Git clone for the published release.

```bash
# Planned for PyPI release
pip install dotghostboard
dotghostboard
```

### Option D — AppImage (Portable)

Download the [v2.2.1 AppImage](https://github.com/kareem2099/DotGhostBoard/releases/download/v2.2.1/DotGhostBoard-2.2.1-x86_64.AppImage), then:

```bash
chmod +x DotGhostBoard-2.2.1-x86_64.AppImage
./DotGhostBoard-2.2.1-x86_64.AppImage
```

No installation required. Runs on compatible 64-bit Linux distributions.

### Option E — Full install (autostart + shortcut + icon)

```bash
chmod +x scripts/install.sh
./scripts/install.sh
```

This configures autostart, the desktop launcher, CLI companion, and global shortcuts on supported GNOME/XFCE desktops:

- `Ctrl+Alt+V` — Toggle Dashboard
- `Ctrl+Alt+Space` — Spotlight Quick Search

### Option F — Build AppImage from source

```bash
pip install pyinstaller
chmod +x scripts/build_appimage.sh
./scripts/build_appimage.sh
```

### Option G — DEB Package (Debian/Ubuntu/Kali)

**Quick install from Releases:**

```bash
# Download v2.2.1 from GitHub Releases
wget https://github.com/kareem2099/DotGhostBoard/releases/download/v2.2.1/dotghostboard_2.2.1_amd64.deb

# Install via apt
sudo apt install ./dotghostboard_2.2.1_amd64.deb

# Run
dotghostboard
```

**Or build locally:**

```bash
# Clone and build
git clone https://github.com/kareem2099/DotGhostBoard.git
cd DotGhostBoard

# Build the .deb package
chmod +x scripts/build_deb.sh
./scripts/build_deb.sh

# Install
sudo dpkg -i dotghostboard_*.deb

# Run
dotghostboard
```

**Uninstall:**

```bash
sudo apt remove dotghostboard
```

**Installed locations:**
- Binary: `/opt/dotghostboard/`
- Launcher: `/usr/bin/dotghostboard`
- Desktop entry: `/usr/share/applications/dotghostboard.desktop`
- Icon: `/usr/share/icons/hicolor/256x256/apps/dotghostboard.png`

---

## Usage

| Action | How |
|--------|-----|
| Copy anything | Just use `Ctrl+C` anywhere — DotGhostBoard captures it automatically |
| Mouse Selection (PRIMARY) | Highlight text with mouse — captured automatically when enabled in Settings |
| Middle-Click to PRIMARY | Middle-click any card to copy directly to Linux PRIMARY buffer for middle-click paste |
| Toggle window | Press `Ctrl+Alt+V` from anywhere to show or hide the dashboard |
| Media Vault | Press `Ctrl+Shift+M`, or open it from the sidebar |
| The Vault | Press `Ctrl+Shift+V` |
| Spotlight search | Press `Ctrl+Alt+Space` from anywhere for instant floating quick search |
| Focus search | Press `Ctrl+F` inside the dashboard to search history |
| Pin an item | Click 📌 on any card |
| Unpin an item | Click 📍 on a pinned card |
| Copy back | Click ⎘ on any card — or **double-click** the card |
| Delete an item | Click ✕ — pinned items are protected |
| Keyboard navigation | Press `↑` / `↓` to move focus; `Enter` or `Space` to copy; `Esc` to clear |
| Clear history | Click "Clear History" — pinned items are never deleted |
| Settings | Click ⚙ in the top bar — adjust history limit, global shortcuts, privacy |
| Minimize | Click X — the app stays alive in the system tray |
| Quit | Right-click the tray icon → Quit |

### 🛡️ The Vault & Encrypted Backups (`.vault`)

The Vault (`Ctrl+Shift+V`) is a physically isolated, encrypted credential storage engine (`vault.db`).

* **Envelope Encryption**: A random 256-bit Data Encryption Key (DEK) encrypts secrets, titles, categories, expiry dates, and history. Record and history IDs are authenticated to detect ciphertext swapping. Creation/update timestamps, counts, and database structure remain visible. Legacy records migrate after a successful unlock; older app builds cannot read the upgraded format.
* **Password Modes**: Shared mode (default) wraps the DEK using HKDF-SHA256 over the Dashboard key derived with PBKDF2-HMAC-SHA256 (600,000 rounds). An optional independent Vault password uses Argon2id (64 MiB, 3 passes, 1 lane; random 16-byte salt), with no Dashboard-password fallback. Changing modes verifies the required current passwords and preserves the DEK and secrets. New passwords require at least 12 characters; legacy passwords remain usable for authentication.
* **Streamlined Two-Row Drawer**: Slide-out drawer with dedicated title/badge status row and independent action toolbar (`+ Add Secret`, Lock/Unlock, Export, Import, Tips).
* **Empty State Onboarding**: Informative tips card explaining quick shortcuts (`Ctrl+Shift+V`), 30-second clipboard scrubbing, 3-version history, and expiration monitoring.
* **Encrypted Export (`.vault`)**: Clicking `📤 Export` packages all secrets, 3-version password histories, categories, expiration dates, and an export timestamp into a standalone binary file. Exports use private files and atomic replacement; archives are limited to 128 MiB.
  - **Cipher**: `AES-256-GCM` (authenticated encryption with 96-bit random nonce and 128-bit authentication tag).
  - **Key Derivation**: Version 2 uses **Argon2id (64 MiB, 3 passes, 1 lane)** with a per-backup 16-byte random salt. Import still supports version 1 PBKDF2-HMAC-SHA256 backups (100,000 rounds).
  - **Encrypted File**: The application writes an encrypted package. Protection depends on a strong passphrase and a secure device; this does not protect against malware reading an unlocked process, OS swap, or clipboard contents.
  - **Passphrase Security**: Protected by an independent passphrase chosen at export. Passphrases are never stored; backups cannot be decrypted if the passphrase is forgotten.
* **Authenticated Import**: Clicking `📥 Import` prompts for the backup passphrase, verifies the package's cryptographic integrity tag, and imports secrets into your Vault while automatically skipping exact duplicates.
* **CSV Import**: Password whitespace is preserved exactly, invalid text encodings are reported, and identical credentials are skipped. Import runs in the background with the dialog protected against closing until it finishes.
* **History Protection**: Current secrets and retained previous versions stay out of clipboard history, API imports, and LAN sync. Historical reveals mask after 15 seconds; closing or cancelling the dialog clears its plaintext references.

These password-mode, private-metadata, and backup-v2 changes were introduced in v2.1.3.
See the [security model and migration notes](docs/security-model.md) for exact guarantees,
remaining limits, and files required for recovery.

### Media Vault

Open **Media Vault** from the sidebar or press **Ctrl+Shift+M**. After
upgrading, unlock The Vault once to enable encrypted media capture. With a
master password configured, copied images and local photo/video files now go
directly to this library, including after desktop login while the Vault is
locked. Pausing clipboard monitoring also pauses automatic media capture.

Import or drop files, double-click a photo to zoom or a video to play, and
use folders, tags or favorites to organize the library. Playback depends on
the installed Qt multimedia codecs. **Library → Move media from history**
verifies each encrypted copy before removing its old card. Missing originals
stay in history. Files outside the app's capture and pin folders stay in place.

The default logical storage limit is 10 GiB. Adjust it under **Library →
Storage limit**. Interrupted local-file imports retry after unlocking if the
original file is still available and unchanged. Use **Library → Back up
media** and **Restore media backup** for portable, passphrase-encrypted
`.dgm` archives containing the actual files. Existing text Vault backups
cover text records separately.

### Built-in Authenticator

Open The Vault and choose the **2FA** tab. Each account shows its live code,
a countdown ring, and the next code in the last 5 seconds. Click a code to
copy it: it never enters clipboard history or reaches paired devices, and it
is cleared once it stops being valid. Spotlight (`Ctrl+Alt+Space`) and the
tray menu's **2FA codes** copy codes too.

* **Add accounts** with **+ Add 2FA**: scan the QR code on screen, hold a QR
  code up to the webcam, paste or open a QR image or an `otpauth://` link, or
  type the key.
* **Move from another app**: Google Authenticator transfer QR codes (show them
  to the webcam with **Scan with webcam**), Aegis
  (plain or encrypted), 2FAS (plain or encrypted), Bitwarden JSON, Steam
  Desktop Authenticator `.maFile`, and text files of `otpauth://` links.
* **Steam Guard**: 5-character Steam codes, from any of those imports or
  typed in by hand.
* **Favorites**: **⋯ → Pin to top** keeps an account first in the tab,
  Spotlight and the tray.
* **Linked items**: each card shows whether the site's password and backup
  codes are saved, and **⋯ → Copy password** copies the password.
* **Coverage check** (**⋯** next to **+ Add 2FA**): lists sites with a saved
  password but no 2FA yet, and 2FA accounts without backup codes.
* **Export** (**⋯ → Export all**): every account in one encrypted file in
  Aegis format, which Aegis on Android or DotGhostBoard can import. The file
  has its own password.
* **Password before secrets leave the app**: showing an account as a QR code
  for your phone, or exporting, asks for your Vault password again, even when
  the Vault is open. Three wrong passwords lock the Vault.

Accounts are ordinary encrypted Vault items, so they lock, back up and
restore with The Vault.

### Window Manager & Multi-Workspace Compatibility

DotGhostBoard automatically adheres to the **Extended Window Manager Hints (EWMH)** specification under X11. When invoked via global shortcut (`Ctrl+Alt+V`) or Spotlight (`Ctrl+Alt+Space`) on another virtual desktop or workspace, the window and modal dialogs seamlessly migrate to your active workspace (verified against **Qtile** and **Openbox**; should work on any EWMH-compliant tiling WM such as i3 or bspwm, but not yet independently tested on those).

#### Environment Variables

| Variable | Default | Description |
|---|---|---|
| `DOTGHOST_HOME` | `~/.config/dotghostboard` | Override the custom configuration and database directory. |
| `DOTGHOST_NO_EWMH` | `0` | Set to `1` to disable EWMH workspace migration and leave window placement strictly to your window manager's default placement rules. |

---

## Running Tests

```bash
QT_QPA_PLATFORM=offscreen DOTGHOST_FORCE_WAYLAND=1 python3 -m pytest
```

Latest verification (headless Qt):
```text
941 passed
```

---

## Roadmap

| Version | Codename | Status | Goal |
|---------|----------|--------|------|
| v1.0.0 | Ghost | ✅ Released | Stable base — clipboard, pin system, dark UI, SQLite |
| v1.1.0 | Phantom | ✅ Released | Settings panel, keyboard nav, double-click paste, SVG icon |
| v1.2.0 | Specter | ✅ Released | Image thumbnails, video preview via ffmpeg, auto-cleanup, image viewer |
| v1.3.0 | Wraith | ✅ Released | Tags, collections, multi-select, bulk actions, export |
| v1.4.0 | Eclipse | ✅ Released | AES-256 encryption, master lock, stealth mode, pro UI |
| v1.4.1 | Mem & Perf | ✅ Released | Memory optimizations, GitHub auto-updater, IPC/Wayland bug fixes |
| v1.5.0 | Nexus | ✅ Released | E2EE Network Sync, mDNS Discovery, REST API, CLI Companion |
| v1.5.1 | Nexus Hotfix I | ✅ Released | Update pipeline security, self-cleanup install script |
| v1.5.2 | Nexus Hotfix II | ✅ Released | Aura Check easter egg, Pigeon Doctor purge screen, migration fix |
| v1.5.3 | Nexus Hotfix III | ✅ Released | Fix blank/white window in deb & AppImage (PyInstaller resource path) |
| v1.5.4 | Nexus Hotfix IV | ✅ Released | Clipboard capture reliability fix (3-layer bug); Copy Count Badge; Auto-Pin Suggestion |
| v1.5.5 | Nexus Polish & Spotlight | ✅ Released | Spotlight quick search overlay, relative time, copy count reset, image deduplication, search debounce |
| v1.5.6 | Nexus Global Hotkeys & UI Polish | ✅ Released | Per-user Global Desktop Shortcuts (GNOME/XFCE), decoupled Spotlight, Eclipse lock protection, UI theme polish, 220 tests |
| v1.5.7 | Nexus Hotfix V | ✅ Released | CI headless stability, packaging Python dependencies, CLI enhancements, 220 tests |
| v1.6.0 | Phantom | ✅ Released | v2.x Architecture Foundation: Controllers, Services, Repositories, Pipeline (306 tests) |
| v2.0.0 | Cerberus | ✅ Released | The Vault UI, Zero-Log Secret Detector, FreeDesktop Notifications, 2.0.0 Icon Architecture (470 tests) |
| v2.0.1 | Cerberus | ✅ Released | Tiling Window Manager EWMH Migration (Qtile/Openbox), Workspace Toggle Fix, Vault & Notification Hardening (489 tests) |
| v2.1.0 | Leviathan | ✅ Released | Smart Auto-Tagging, Contextual Card Actions, Vault Generator, Password History, Vault Export/Import, Secret Expiry, Vault Sweep, Auto-Purge (522 tests) |
| v2.2.1 | Sentinel | Current version | Scan 2FA QR codes with the webcam (including every Google Authenticator transfer code); fixed a crash when the webcam finished reading a phone transfer (1133 tests) |
| v2.2.0 | Sentinel | ✅ Released | Built-in authenticator: live 2FA codes in the Vault, QR scan, imports from Google Authenticator/Aegis/2FAS/Bitwarden/Steam, Steam Guard, favorites, encrypted Aegis export, 2FA coverage check, password check before secrets leave the app, Spotlight and tray codes (1124 tests) |
| v2.1.5 | Leviathan | ✅ Released | Media Vault, 2FA backup code import, token expiry reminders with phone QR, sealed capture inbox, crash-safe password changes, local-only API (941 tests) |
| v2.1.4 | Leviathan | ✅ Released | Quiet Dashboard lock with continued protected clipboard capture, locked-state Pause/Resume, explicit tray status |
| v2.1.3 | Leviathan | ✅ Released | Independent Vault password, encrypted recovery versions, unified unlock, searchable selection, responsive recovery operations |
| v2.1.2 | Leviathan | ✅ Released | Vault clipboard protection, configurable notifications, PRIMARY fixes, runtime-only packaging (589 tests) |
| v2.1.1 | Leviathan | ✅ Released | Primary Selection (Issue #2), Mouse Ergonomics & Badges, Middle-Click to PRIMARY, UI Audio Feedback & Sound Synthesizer, Vault CSV Importer (546 tests) |


---

## Acknowledgments

Special thanks to **[@knodalyte](https://github.com/knodalyte)** for reporting GitHub Issue [#1](https://github.com/kareem2099/DotGhostBoard/issues/1) ("[BUG] does not behave well under tiling window manager") and GitHub Issue [#2](https://github.com/kareem2099/DotGhostBoard/issues/2) ("[FEATURE] config option to support primary selection"), driving key power-user capabilities across window managers and mouse workflows.

---

## Contributing

Contributions are welcome. Please read [`CONTRIBUTING.md`](CONTRIBUTING.md) before submitting a pull request.

---

## License

Apache 2.0 — see [`LICENSE`](LICENSE) for details.

---

## Part of DotSuite

DotGhostBoard is one tool in the **[DotSuite](https://dotsuite.dev/en)** collection — a suite of modern, lightweight, and privacy-focused productivity tools built for Linux power users.

🌐 **Product page:** [https://dotsuite.dev/en/product/dotghostboard](https://dotsuite.dev/en/product/dotghostboard)  
📱 **Android companion:** [https://dotsuite.dev/en/product/dotghostboard-android](https://dotsuite.dev/en/product/dotghostboard-android)  
🧭 **All DotSuite tools:** [https://dotsuite.dev/en](https://dotsuite.dev/en)  
🔒 **Privacy policy:** [https://dotsuite.dev/en/dotghostboard/privacy](https://dotsuite.dev/en/dotghostboard/privacy)

> DotEnv · DotCommand · DotSense · DotFetch · DotShare · DotScramble · **DotGhostBoard**

---

*Built with 💀 on Kali Linux*
