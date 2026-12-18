# 🚀 DotGhostBoard v2.2.0 — Codename: "Nexus"
> **The DotSuite Ecosystem Interconnect & Developer Tooling Bridge**

---

## 🎯 Executive Overview & Vision

**DotGhostBoard v2.2.0 (Nexus)** unites the native Linux cryptographic clipboard manager with the broader **DotSuite** developer ecosystem — establishing seamless, real-time interoperability between **DotGhostBoard**, **DotFetch** (VS Code REST client), and **DotEnvy** (VS Code environment variable manager).

Instead of treating desktop utilities and editor extensions as isolated silos, **Nexus** bridges the gap with zero cloud costs, local hardware-level security, and lightning-fast deep linking.

---

## 🏗️ Architectural Pillars

```
 ┌─────────────────────────────────────────────────────────────────────────┐
 │                   DotGhostBoard (Linux Desktop Engine)                  │
 │                                                                         │
 │   ┌───────────────────────┐          ┌──────────────────────────────┐   │
 │   │   Item Card Actions   │          │   Ghost IPC / API Daemon     │   │
 │   │  (#link, #secret tags)│          │  (core/api_server.py / sock) │   │
 │   └──────────┬────────────┘          └──────────────┬───────────────┘   │
 └──────────────┼──────────────────────────────────────┼───────────────────┘
                │                                      │
       Deep Linking (`vscode://`)             Local IPC / REST API
                │                              (Token / Socket 0600)
                ▼                                      ▼
 ┌─────────────────────────────────────────────────────────────────────────┐
 │                         VS Code Extension Host                          │
 │                                                                         │
 │   ┌───────────────────────────┐      ┌──────────────────────────────┐   │
 │   │         DotFetch          │      │           DotEnvy            │   │
 │   │  Instant REST URL Importer│      │  Vault Secret Autocomplete   │   │
 │   └───────────────────────────┘      └──────────────────────────────┘   │
 └─────────────────────────────────────────────────────────────────────────┘
```

---

## 🧩 Detailed Feature Specifications

### 1. Smart Action Deep-Linking (`vscode://` URI Protocol)
* **Zero Infrastructure Overhead**: Runs 100% locally through the operating system's native desktop URL handler (`xdg-open` / `QDesktopServices.openUrl`).
* **`⚡ Open in DotFetch`**:
  * Displayed automatically on any card tagged with `#link` or containing HTTP/HTTPS URLs.
  * Formats and opens the deep link:
    ```text
    vscode://kareem2099.dotfetch/request?url=<ENCODED_URL>&method=GET
    ```
  * VS Code focuses immediately and opens a new request tab prefilled with the target URL.
* **`🔑 Send to DotEnvy`**:
  * Displayed on detected `#secret` cards and within The Vault item view.
  * Formats and opens the deep link:
    ```text
    vscode://kareem2099.dotenvy/insert?key=<LABEL_OR_KEY>&val=<SECRET_VALUE>
    ```
  * DotEnvy prompts the developer to append or replace the key in the currently active `.env` file.

---

### 2. Ghost Local IPC & API Bridge (`core/api_server.py`)
* **Local Authentication Token**:
  * Generated on first run at `~/.config/dotghostboard/ipc.token` with strict `0600` Linux permissions.
  * Required via `Authorization: Bearer <TOKEN>` on all IPC endpoints.
* **Transport Options**:
  * **Option A**: Localhost HTTP (`http://127.0.0.1:48080`)
  * **Option B**: Unix Domain Socket (`/tmp/dotghostboard.sock`) with file ownership checks.
* **New Endpoints**:
  * `GET /api/v1/nexus/status`: Health check, version (`v2.2.0`), and connection handshake.
  * `GET /api/v1/nexus/links`: Returns the 10 most recent `#link` clipboard items for quick-pick selection inside DotFetch.
  * `GET /api/v1/nexus/vault/keys`: Returns the list of non-expired secret titles/labels for DotEnvy autocompletion (without exposing raw passwords until explicitly requested).
  * `POST /api/v1/nexus/vault/store`: Allows DotEnvy to securely push high-entropy secrets directly into DotGhostBoard's encrypted AES-256-GCM vault.

---

### 3. Settings & Preferences Integration
* **DotSuite Interconnect Tab (`ui/settings/`)**:
  * `[x] Enable DotSuite Ecosystem Interconnect` (Master toggle).
  * `[x] Show 'Open in DotFetch' on URLs`.
  * `[x] Show 'Send to DotEnvy' on Secrets`.
  * Custom VS Code executable override (`code`, `code-insiders`, `vscodium`, or custom path).
  * Regenerate IPC Token button.

---

## 📋 Implementation Checklist

### Phase 1: Deep Linking & UI Card Actions
- [ ] Add `open_in_dotfetch(url)` helper in `ui/widgets/item_card.py` using `QDesktopServices.openUrl`.
- [ ] Add `send_to_dotenvy(key, secret)` helper in `ui/widgets/item_card.py` and `ui/vault/`.
- [ ] Render action buttons conditionally when `#link` or `#secret` is present.
- [ ] Unit tests for URL encoding and URI generation in `tests/test_smart_actions.py`.

### Phase 2: Local IPC Daemon Enhancement
- [ ] Add token generator and permission validator in `core/security/ipc_auth.py`.
- [ ] Implement Nexus endpoints in `core/api_server.py` (`/api/v1/nexus/...`).
- [ ] Add rate limiting and localhost-only IP binding guards.
- [ ] Unit tests for IPC handshake and authentication in `tests/test_api_server.py`.

### Phase 3: Settings & Configuration
- [ ] Add `nexus_enabled`, `nexus_dotfetch`, `nexus_dotenvy` config flags to `core/config.py`.
- [ ] Add "DotSuite Connect" section in Settings dialog.
- [ ] Verify persistence across app restarts.

### Phase 4: Release & Documentation
- [ ] Update version to `v2.2.0` (Codename: `Nexus`).
- [ ] Update `CHANGELOG.md` with full Keep a Changelog documentation.
- [ ] Update `README.md` ecosystem showcase section.
- [ ] Run full test suite (`pytest`) to maintain 100% passing tests.

---

## 💰 Monetization / Business Model Note
* **Local Zero-Cost Advantage**: All IPC and URI routing occurs 100% locally on the user's Linux system — **$0.00 / month** server overhead.
* **Pro Tier Potential**: Basic clipboard functionality remains 100% Free & Open-Source. Advanced automatic syncing and bidirectional editor injection can optionally be tied to a **DotSuite Connect / Pro Pass** ($5 license on [dotsuite.dev](https://www.dotsuite.dev)).

---

*DotGhostBoard v2.2.0 — Unifying Linux Power Tools with Developer Workflows.* 👻⚡
