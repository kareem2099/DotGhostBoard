# QR bridge (DGBQ1)

Moves Vault items, 2FA accounts included, between DotGhostBoard for Linux and
DotGhostBoard for Android **without any network**: the sending device shows QR
codes, the receiving device scans them with a camera.

- Linux → phone: the phone's camera scans the desktop screen.
- Phone → Linux: the desktop scans the phone's screen with a webcam.

## What it protects against

A photo or screenshot of the QR codes is useless on its own. The codes are
encrypted with a **transfer code** that the sender shows *before* the QR codes,
on its own screen, and that the receiver types in. The transfer also expires
10 minutes after it was made, and each transfer has a random id, so a receiver
never mixes parts of two transfers.

It does not protect against someone who records the whole screen session and
watches the transfer code too. Sending asks for the Vault password first.

## Format

```
transfer code   10 characters from ABCDEFGHJKLMNPQRSTUVWXYZ23456789 (≈50 bits),
                shown as XXXXX-XXXXX; spaces, dashes and case are ignored.

plain           UTF-8 JSON, then zlib (RFC 1950):
                {"v": 1, "created": <unix seconds>, "from": "linux"|"android",
                 "items": [{"title", "category", "secret",
                            "history": [..], "expires_at": str|null}]}

key             scrypt(code, salt, N=2^15, r=8, p=1, 32 bytes)
blob            salt(16) || nonce(12) || AES-256-GCM(key, nonce, plain,
                                                     aad = "DGBQ1:" + id)
id              8 lowercase hex characters, random per transfer
parts           blob split into chunks of at most 600 bytes; every part
                but the last has the same size. Android sends 280-byte
                parts, which a laptop webcam reads from a phone screen.
QR text         DGBQ1:<id>:<index>/<total>:<base64url without padding>
                index is 1-based; total ≤ 64
```

A receiver collects parts with the same id in any order, ignores repeats,
and asks for the transfer code once all `total` parts are in. A wrong code,
a damaged part, or a transfer older than 10 minutes (or more than 2 minutes in
the future) is refused and nothing is saved.

Items are merged like a `.vault` import: an item whose title, category and
secret all match an existing one is skipped.

Shared vectors: `tests/vectors/bridge_v1.json` (Linux) and the same file in
the Android repository's `core/crypto/src/test/resources/`.
