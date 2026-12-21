# 🖥️ DotGhostBoard Desktop — Changes for the Android App

> **Scope:** What must change on the desktop, in order, and which Android release depends on it.
> **Basis:** Code review of the v2.1.4 working tree, updated as items are fixed. The attacks described here were not run.

---

## 📅 Proposed Release Order

| Desktop | Contents | Required by |
|---|---|---|
| **v2.1.5** | Security hardening, no format change | Worth shipping regardless of mobile |
| **v2.2.0** "Sentinel" | Shipped: built-in authenticator and the QR bridge to Android ([format](qr-bridge.md)). Nexus moves to a later release, with the two corrections below | Android 1.0.0-beta02 (2FA tab and QR bridge) |
| **v2.3.0** "Bridge" | Sync v2, QR pairing, and test vectors | Android v1.2.0. Test vectors are needed earlier, by Android v1.0.0 |
| **v2.4.0+** | Relay client, then Vault record v3 | Android v2.0.0 and v2.1.0 |

Oracle moves after Bridge. Under the existing roadmap rule, features and refactors stay in separate commits.

---

## 🔴 v2.1.5 — Hardening

Each issue applies when the API server is enabled.

| # | Problem | Status |
|---|---|---|
| 1 | Token-protected endpoints were reachable from the LAN over plain HTTP. | Fixed: they answer only local requests. |
| 2 | Request bodies had no size limit, and a malformed length crashed the handler. | Fixed: bodies are capped at 1 MiB and bad lengths are rejected. |
| 3 | One stalled client could block the single-threaded server. | Fixed: threaded server with a 10-second timeout. |
| 4 | Synced items skipped the capture pipeline. | Partly fixed: Vault-protected text is refused. Route synced items through the full pipeline. |
| 5 | Synced text was shown in the status bar. | Fixed. |
| 6 | Pairing requests can be repeated without limit. | Open. |
| 7 | A pairing session is active before the user accepts it. | Open. |
| 8 | Wrong PIN attempts don't close the session. | Open. |
| 9 | Pending pairing state isn't fully cleaned up. | Open. |
| 10 | Internal error text is returned to clients. | Open. |
| 11 | The desktop `#secret` tag matches emails, paths, and long plain words. Android hides this tag meanwhile. | Open. |

---

## 🟠 v2.3.0 — Sync v2

### Why the current protocol can't be extended

| Issue | Location | Effect |
|---|---|---|
| The GCM tag lets each encrypted public key confirm a PIN guess offline, and there are only 1,000,000 PINs at 100,000 PBKDF2 rounds. | `core/pairing.py`, `core/pairing.py` | An active LAN attacker can recover the PIN from one payload, likely within minutes on a GPU. The initiator's 10-second timeout limits the first attempt, but a retry with the same PIN can then be intercepted. |
| No AAD, sequence number, or per-direction key. | `core/sync_engine.py` | Captured messages can be replayed indefinitely or sent back to their sender. |
| Control messages share a key and format with clipboard data. | `core/services/sync_service.py`, `core/api_server.py` | A captured "unpair" message can be replayed, and a synced clip containing exactly `unpair` is also a valid unpair command. |
| `shared_secret` is stored as plaintext hex in `ghost.db`. | `core/storage/repositories/peers.py` | Anyone with a copy of the database can decrypt recorded traffic and impersonate the peer. |
| The DH output is only hashed, with no binding to either identity. | `core/pairing.py` | The key isn't tied to who performed the exchange. |
| Delivery is one attempt per item, with one new thread per peer. | `core/sync_engine.py` | An offline phone loses items. |
| The peer address is saved once at pairing and not updated. | `core/api_server.py`, `ui/pairing_dialog.py` | Sync fails after a DHCP change, which is routine on phones. |

### New package: `core/sync/`

| File | Responsibility |
|---|---|
| `identity.py` | Long-term Ed25519 and X25519 keys. `node_id` becomes a hash of the public key. |
| `pairing_v2.py` | QR pairing for phones, plus a long one-time code for desktop-to-desktop. |
| `envelope.py` | The single encrypted message format for LAN and later the relay. |
| `outbox.py` | Per-device queue with sequence numbers and expiry. |
| `transport.py` | TLS 1.3 server with pinned certificates. |

### Required behavior

- **QR content:** protocol version, address, port, static public key, TLS fingerprint, one-time 256-bit secret, and expiry of about 2 minutes. The desktop then asks for approval by device name.
- **Key schedule:** HKDF over the DH output and the one-time secret, with both identities in `info`, producing a separate key per direction and for each purpose (data and control).
- **Envelope AAD:** version, sender, recipient, sequence, message type, and timestamp. Reject replayed sequences and messages not addressed to this device.
- **TLS and envelope both:** TLS provides forward secrecy and hides metadata on the LAN. The envelope provides end-to-end protection that also works through the relay. Certificate pinning replaces any CA.
- **Pull model:** the phone calls `POST /sync/v2/pull` with its last acknowledged sequence, and `POST /sync/v2/push` to send. It never listens on a port.
- **Peer storage:** wrap peer keys under an HKDF domain of the session key when a master password exists. Without one, warn the user that peer keys are only protected by file permissions.
- **Migration:** bump `CURRENT_SCHEMA_VERSION` from 1 to 2 in `core/storage/migrations.py`, and add `sync_peers` and `sync_outbox`. Existing peers are marked "re-pair required" and are never silently upgraded.
- **Legacy retirement:** `/api/pair/*` and `/api/sync` are disabled by default in v2.3.0, with a clear warning if enabled, and removed in the next minor release.
- **Discovery:** add `proto=2` to the mDNS properties at `core/network_discovery.py`. Update a paired device's address from discovery results, relying on the TLS pin to verify it.
- **Settings:** per-device direction, item types, and revocation in `ui/settings/pages/`. Secrets never sync.
- **Dependencies:** add `qrcode` to `requirements.txt`, and update packaging scripts and `dotghostboard-app.spec`.

### Test vectors

This has the highest value per line of code, and **Android v1.0.0 needs it first**, so the `.vault` and KDF sets can ship before the rest of Sync v2.

`tests/vectors/` holds JSON that both Python and Kotlin must pass, generated by `scripts/generate_test_vectors.py`:

- [x] Argon2id profile, HKDF domain strings, and AES-GCM.
- [x] `.vault` v1 and v2 files, including wrong-password and tampered cases.
- [ ] Sync v2 pairing, key schedule, envelopes, and replay cases.
- [x] Secret detector and tagger corpus from `core/security/`.

Still to do: document the formats in `docs/protocol/vault-backup-v2.md` and `docs/protocol/sync-v2.md`.

**Password encoding:** `core/security/passwords.py` encodes passwords as raw UTF-8 with no Unicode normalization. An Arabic passphrase could produce different bytes on another device. Keep existing behavior for compatibility, document it, and Android tries the input as typed and then its NFC and NFD forms when opening a `.vault`.

---

## 🟡 v2.2.0 — Corrections to the Nexus Plan

These affect `ROADMAP_2.2.0.md` directly:

| Line | Problem | Change |
|---|---|---|
| 56 | `vscode://...&val=<SECRET_VALUE>` puts a secret in a URI, where it can reach process arguments, logs, and shell history. | Pass a one-time ID and have DotEnvy fetch the value over the authenticated local IPC. |
| 68 | `/tmp/dotghostboard.sock` is in a shared directory. | Use `$XDG_RUNTIME_DIR`, and fall back to a `0700` private directory. |

Item 1 of v2.1.5 also gives Nexus the loopback-only listener it needs, so Nexus endpoints should never be added to the LAN port.

---

## 🔵 v2.4.0+ — For Android v2.x

### Relay client (Android v2.0.0)
- [ ] `core/sync/relay.py` as a second transport for the same envelope.
- [ ] Account settings page for email and password.
- [ ] 2FA by approval from the phone, because most Linux desktops have no platform authenticator. Add optional FIDO2 hardware keys.
- [ ] Device-chain verification, using the same test vectors as Android.
- [ ] `core/notifications.py`: no content in notifications for synced items by default.

### Vault record v3 (Android v2.1.0)
- [ ] Add `uuid`, `updated_at`, and `deleted_at` to the Vault schema.
- [ ] Move AAD from the local row ID to the UUID. `core/security/vault/protected_records.py` and `:30` bind ciphertext to a local integer ID, so records can't currently move between devices.
- [ ] Migrate using the transactional pattern already in `ProtectedRecords.migrate`.

---

## ✅ What Should Not Change

- `.vault` v2 format and the Argon2id profile. Android reuses them as they are.
- The Vault's DEK/KEK envelope model. Android follows the same design.
- Eclipse's PBKDF2 profile in `core/crypto.py`. It isn't part of mobile compatibility.
- The rule that network services stop while the session is locked.
