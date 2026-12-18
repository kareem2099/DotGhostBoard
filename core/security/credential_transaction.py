"""Recoverable credential changes spanning SQLite and profile files.

The history transaction publishes the new rows and a matching commit ID
together. Until that commit, the private undo file holds the previous
wrappers and public settings. It never contains session keys or clip text.
"""
import base64
import hashlib
import json
import os
import uuid
from contextlib import contextmanager
from pathlib import Path

from core import crypto
from core.security.vault.database import _vault_db, get_vault_db_path
from core.security.vault.media_store import MediaStore
from core.security.vault.recovery import config_path
from core.security.vault.recovery_archive import atomic_write
from core.storage.database import _db

from core.security.profile_access import journal, profile_access

_METADATA = ("wrapped_dek", "credential_config")


def _files(vault_path):
    return (
        Path(crypto._VERIFY_FILE), Path(crypto._SALT_FILE),
        Path(crypto._CFG_DIR, "capture-inbox-key.json"),
        config_path(vault_path),
    )


def _sync_directory(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _snapshot(vault_path):
    files = [base64.b64encode(p.read_bytes()).decode() if p.exists() else None
             for p in _files(vault_path)]
    with _vault_db(vault_path) as cur:
        metadata = dict(cur.execute(
            "SELECT key,value FROM vault_metadata WHERE key IN (?,?)",
            _METADATA))
    media = MediaStore(vault_path)
    recipient = None
    if media.path.exists():
        with media.db() as db:
            row = db.execute("SELECT hex(pub),quota FROM settings WHERE id=1"
                             ).fetchone()
            recipient = list(row) if row else None
    return dict(version=1, id=uuid.uuid4().hex, files=files,
                metadata=metadata, recipient=recipient)


def _restore(state, vault_path):
    files = _files(vault_path)
    if state["version"] != 1 or len(state["files"]) != len(files):
        raise ValueError("Unrecognized credential recovery record.")
    for path, value in zip(files, state["files"]):
        if value is None:
            path.unlink(missing_ok=True)
            _sync_directory(path.parent)
        else:
            atomic_write(path, base64.b64decode(value, validate=True))
    with _vault_db(vault_path) as cur:
        cur.execute("PRAGMA synchronous=FULL")
        cur.execute("DELETE FROM vault_metadata WHERE key IN (?,?)", _METADATA)
        cur.executemany("INSERT INTO vault_metadata(key,value) VALUES(?,?)",
                        ((k, state["metadata"][k]) for k in _METADATA
                         if k in state["metadata"]))
    media = MediaStore(vault_path)
    if state["recipient"] is not None:
        pub, quota = state["recipient"]
        with media.db() as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES(1,?,?)",
                       (bytes.fromhex(pub), quota))


def recover(vault_path=None):
    """Idempotent startup recovery, before authentication or clipboard IO."""
    if not journal().exists():
        return
    with profile_access(exclusive=True):
        if not journal().exists():
            return
        packet = json.loads(journal().read_bytes())
        payload = packet["payload"].encode()
        if hashlib.sha256(payload).hexdigest() != packet["sha256"]:
            raise ValueError("Credential recovery record is damaged.")
        state = json.loads(payload)
        with _db() as db:
            row = db.execute("SELECT id FROM credential_commit").fetchone()
        if not row or row[0] != state["id"]:
            _restore(state, vault_path or get_vault_db_path())
        _discard()


def _discard():
    journal().unlink()
    _sync_directory(journal().parent)


@contextmanager
def change(vault_path):
    """Caller holds exclusive access through validation and session update."""
    vault_path = vault_path or get_vault_db_path()
    if journal().exists():
        raise RuntimeError("Restart to complete credential recovery.")
    state = _snapshot(vault_path)
    with _db() as db:
        db.execute("CREATE TABLE IF NOT EXISTS credential_commit "
                   "(singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
                   "id TEXT NOT NULL)")
    payload = json.dumps(state)
    packet = {"payload": payload, "sha256": hashlib.sha256(
        payload.encode()).hexdigest()}
    atomic_write(journal(), json.dumps(packet).encode())
    try:
        with _db() as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA cache_spill=OFF")
            db.execute("BEGIN IMMEDIATE")
            yield db
            # Persist credential file unlinks before publishing plaintext.
            _sync_directory(journal().parent)
            db.execute("INSERT OR REPLACE INTO credential_commit VALUES(1,?)",
                       (state["id"],))
    except BaseException:
        recover(vault_path)
        raise
    else:
        # The commit is durable. Cleanup can be retried on the next launch.
        try:
            _discard()
        except OSError:
            pass
