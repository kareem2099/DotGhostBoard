# Security Policy

## Supported versions

Only the latest stable release receives security fixes. As of 21 December 2026,
that release is **v2.2.0**. When a new stable release is published, update to it.

| Version | Security maintenance |
| --- | --- |
| v2.2.0 (latest stable) | Supported |
| Earlier versions | Upgrade to the latest stable release |

## Reporting a vulnerability

Please report security vulnerabilities privately to **kareem209907@gmail.com**.
Do not include working passwords, API tokens, personal clipboard history, or a
real Vault database in public issues or reports.

Include the affected version and installation format, operating system, reproduction
steps, expected impact, and a minimal example using synthetic data. The maintainer
aims to acknowledge reports within 48 hours; investigation and fixes depend on severity
and reproducibility. Coordinate public disclosure after a fix is available.

## Storage and encryption

DotGhostBoard stores data locally in separate SQLite databases:

- **Dashboard (`ghost.db`):** ordinary clipboard history is not encrypted by default.
  Eclipse-protected items use AES-256-GCM with a password-derived session key.
- **Vault (`vault.db`):** a random 256-bit data key encrypts secrets, titles,
  categories, expiry, and secret history with AES-256-GCM. Authentication binds
  encrypted records and history to their IDs. Database structure, counts,
  timestamps, and ciphertext lengths remain visible; this is not full-file encryption.
- **Dashboard password:** PBKDF2-HMAC-SHA256 with 600,000 iterations and a random
  32-byte profile salt derives the session key. Authentication decrypts a known
  verifier with that key; it is not a plain salted SHA-256 password hash.
- **Shared Vault password (default):** an HKDF-SHA256 key derived from the Dashboard
  session key wraps the Vault data key. Vault idle-lock does not provide independent
  cryptographic protection from an unlocked Dashboard session.
- **Independent Vault password (optional):** Argon2id with 64 MiB memory, three
  passes, one lane, and a random 16-byte salt protects the Vault key without a
  Dashboard-key fallback. Password separation is not multifactor authentication.

New passwords and backup passphrases require at least 12 characters. Legacy
credentials remain readable. The [security model](docs/security-model.md) documents
the implementation, migration rules, remaining visible metadata, and memory limits.

## Network behavior and privacy

The application has no built-in analytics or telemetry service. It does make
network connections for the following features:

- Update checks contact GitHub Releases; installing an update downloads its asset.
- Enabled Nexus discovery and pairing exchange local-network device information;
  paired clipboard sync encrypts text sent between trusted peers.
- The optional API listens on its configured port on all IPv4 interfaces
  (`0.0.0.0`), so peers can pair and sync. Dashboard API requests answer only
  local requests and require its Bearer token, because the token travels in
  plain HTTP. Pairing and peer sync use their separate PIN/trust mechanisms.
  Request bodies are limited to 1 MiB.

Vault databases are not synchronized by the Dashboard LAN sync feature. Recovery
writes encrypted files to the chosen folder; the app does not itself provide cloud
backup hosting. External software synchronizing that folder has its own network behavior.
Review update and API/network settings when controlling connectivity.

## Locks, backups, and recovery

Dashboard auto-lock is optional and disabled by default. Vault idle-lock is separate.
Normal clipboard capture initializes Vault secret recognition before resuming;
recognized Vault values, retained password versions, and imported CSV password
components are excluded from Dashboard capture. The same check protects API imports,
API listings, and LAN sync. A locked Vault retains a process-local keyed recognition index. After the first
successful authentication in a process, Dashboard locking also keeps protected local
capture active while clearing decryption keys and hiding Dashboard/Spotlight. API and
LAN sync stop while locked. After one authenticated setup, cold autostart can seal captures
without retaining a password or decryption key. Each capture uses ephemeral X25519, HKDF-SHA256
and AES-256-GCM, binding its record ID and recipient key. The private key is encrypted with
the Dashboard key in `capture-inbox-key.json`; `capture-inbox.db` contains encrypted event
payloads, including screenshot pixels. Both files are profile-local with mode 0600.
Authentication rechecks queued captures against Vault membership before history insertion.
Known secrets are discarded; suspected new secrets become encrypted Eclipse items. Replay
waits for both passwords in independent mode, suppresses outbound sync, and acknowledges
only persisted or explicitly excluded captures. Corrupt records remain available for recovery.
Password rotation rewraps the inbox key. A private credential journal holds the
previous wrappers and settings during a change. A commit ID in the history
transaction determines which credential state to recover on startup. Password
removal checks for queued captures and active media writes before publishing
decrypted history. If protected data survives missing credential files, startup
opens recovery. Recovery also checks media-only Vaults and pending file imports.
Capture remains stopped when explicitly paused, or when initial setup has not completed
and no safe capture key exists. Unavailable membership checks never authorize plaintext.
The sealed inbox has a 64 MiB limit per event; persistence failures request backend retry.
Back up the whole profile to preserve pending captures and their key; Vault-only exports
do not include this inbox. Losing the Dashboard password also loses access to pending captures.
Application filters run before capture persistence. Clipboard images remain in
memory until policy checks accept them. PRIMARY selections rejected by the capture
policy are not automatically mirrored into the regular clipboard.

New `.vault` exports and `.dgb-recovery` archives use authenticated AES-256-GCM
encryption and Argon2id passphrase protection. Recovery requires a readable archive
and its backup passphrase. It cannot reconstruct data after every usable copy is lost.
Scheduled recovery work requires the application and Vault to be unlocked.
Manual exports use private files and atomic replacement to preserve an existing copy
if publication fails. Manual and recovery archives are limited to 128 MiB.

For a complete profile backup, close the application and preserve the whole profile
directory, including `ghost.db`, `vault.db`, `eclipse.salt`, `eclipse.verify`, and any
recovery configuration. Never mix credential and database files from different
profile states. A readable encrypted export or recovery archive can instead restore
Vault contents independently of those original files.

Legacy Vault records migrate after successful unlock. Older application versions
cannot open the upgraded schema. Preserve a consistent pre-upgrade copy if a
downgrade is needed. See the [recovery guide](docs/vault-recovery.md) for selection,
retention, restoration, and backup failure behavior.

## Scope and security checks

Encryption protects stored authenticated payloads, not a compromised or fully
unlocked device. Malware, debuggers, screenshots, swap, and other applications with
clipboard access can expose plaintext. Key clearing is best effort in Python/Qt.
Use an appropriate device security policy and a strong, unpredictable passphrase.

The project uses pytest regression coverage, GitHub Actions, CodeQL, Dependabot
security updates, and GitHub secret scanning with push protection. These checks
are not an independent security audit or a guarantee against every attack.

The v2.2.0 release tag and commit are OpenPGP-signed. Its official Linux builds are
built by GitHub Actions on Ubuntu 22.04 from the tagged commit, then signed by the
maintainer with detached OpenPGP signatures and SHA-256 checksums. Match the signing
fingerprint in the release notes and verify signatures and checksums before installing.

### Media Vault

The Media Vault stores authenticated 1 MiB chunks in a separate SQLite
database. A per-object ephemeral X25519 key exchange and HKDF-SHA256 derive
the AES-GCM key. The object ID and chunk number bind each encrypted chunk
to its position. Authenticated metadata includes the expected size, content
digest, filename, thumbnail, tags and folder. Record count and approximate
file sizes are visible on disk.

Opening The Vault once provisions a public capture key. The corresponding
private key derives from the Vault data key, including in independent-password
mode. Sealed file-import intents allow retry after an interrupted session.
An unfinished import needs the same source file to complete after restart.
In-process video playback reads authenticated chunks on demand. Copying a
photo uses the password-manager clipboard hint and clears the app's copy
after 30 seconds or on Vault lock. Other applications with clipboard access
can read a photo while it is on the system clipboard.

Portable media backups use a separate passphrase, the project's bounded
Argon2id profile, and an authenticated encrypted index and payloads. A
restore commits complete, verified files individually and can be retried.
Saving a decrypted copy explicitly writes the selected file to the chosen
destination. Existing text recovery archives retain their original scope.
