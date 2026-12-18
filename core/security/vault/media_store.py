"""Encrypted, seekable media objects. Each capture gets a fresh X25519 key."""

import hashlib
import json
import os
import sqlite3
import tempfile
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey, X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from core.security.profile_access import guarded

BLOCK = 1024 * 1024
DOMAIN = b"dotghostboard/media/v1/"
DEFAULT_LIMIT = 10 * 1024**3


def derive(secret, context):
    return HKDF(hashes.SHA256(), 32, None, DOMAIN + context).derive(secret)


def media_private(dek):
    return X25519PrivateKey.from_private_bytes(derive(dek, b"recipient"))


def seal(key, raw, aad):
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, raw, aad)


def unseal(key, packet, aad):
    return AESGCM(key).decrypt(packet[:12], packet[12:], aad)


def file_key(private, public, uid):
    shared = private.exchange(X25519PublicKey.from_public_bytes(public))
    return derive(shared, b"object/" + uid)


class MediaStore:
    def __init__(self, vault_path):
        self.path = Path(vault_path).with_suffix(".media.db")

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path, timeout=20)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db

    @guarded
    def prepare(self, dek):
        pub = media_private(dek).public_key().public_bytes_raw()
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        with self.db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS settings(
                    id INTEGER PRIMARY KEY CHECK(id=1), pub BLOB NOT NULL,
                    quota INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS objects(
                    uid BLOB PRIMARY KEY, eph BLOB NOT NULL, meta BLOB,
                    size INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS chunks(
                    uid BLOB REFERENCES objects ON DELETE CASCADE,
                    seq INTEGER, packet BLOB NOT NULL, PRIMARY KEY(uid,seq));
            """)
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO settings VALUES(1,?,?)",
                       (pub, DEFAULT_LIMIT))
            if self.settings(db)[0] != pub:
                raise ValueError("Media belongs to a different Vault key.")

    @staticmethod
    def settings(db):
        query = "SELECT pub,quota FROM settings WHERE id=1"
        row = db.execute(query).fetchone()
        if not row:
            raise ValueError("Unlock the Vault to enable media capture.")
        return row

    def has_pending(self):
        from .media_jobs import folder

        return any(folder(self).glob("?" * 32))

    def reset_empty(self):
        if self.has_pending():
            raise ValueError("Retry pending media imports first.")
        if self.path.exists():
            with self.db() as db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM objects LIMIT 1").fetchone():
                    raise ValueError("Media Vault still contains files.")
                db.execute("DELETE FROM settings")

    def count(self):
        if not self.path.exists():
            return 0
        with self.db() as db:
            return db.execute("SELECT count(*) FROM objects").fetchone()[0]

    @guarded
    def add(self, stream, size, info, progress=lambda n: None,
            private=None, check=lambda: None):
        """Commit chunks and metadata in one transaction."""
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            return self.add_to_transaction(db, stream, size, info, progress,
                                           private, check)

    def add_to_transaction(self, db, stream, size, info,
                           progress=lambda n: None, private=None,
                           check=lambda: None):
        if size <= 0 or info["kind"] not in ("image", "video"):
            raise ValueError("Empty or unsupported media.")
        uid = uuid.uuid4().bytes
        pub, quota = self.settings(db)
        used = db.execute("SELECT coalesce(sum(size),0) FROM objects"
                          ).fetchone()[0]
        fits = size + used <= quota
        if not fits and (private is None or not db.execute(
                "SELECT 1 FROM objects WHERE size=? "
                "AND meta IS NOT NULL LIMIT 1",
                (size,)).fetchone()):
            raise ValueError("Media Vault is full. Increase its limit.")
        eph = X25519PrivateKey.generate()
        key = file_key(eph, pub, uid)
        if fits:
            db.execute("INSERT INTO objects VALUES(?,?,NULL,?)", (
                uid, eph.public_key().public_bytes_raw(), size))
        digest = hashlib.sha256()
        for offset in range(0, size, BLOCK):
            raw = stream.read(min(BLOCK, size - offset))
            if len(raw) != min(BLOCK, size - offset):
                raise ValueError("File changed during import. Retry.")
            seq = offset // BLOCK
            digest.update(raw)
            if fits:
                packet = seal(key, raw, uid + seq.to_bytes(8, "big"))
                db.execute("INSERT INTO chunks VALUES(?,?,?)",
                           (uid, seq, packet))
            progress(offset + len(raw))
        if stream.read(1):
            raise ValueError("File grew during import. Retry.")
        check()
        info = dict(info, size=size, digest=digest.hexdigest())
        if private is not None:
            for old, old_key, meta in self.iter_entries(private, db, size):
                if meta.get("pending"):
                    continue
                if meta["digest"] == info["digest"]:
                    self.verify_blocks(db, old, old_key, meta, check)
                    if fits:
                        db.execute("DELETE FROM objects WHERE uid=?", (uid,))
                    return old
        if not fits:
            raise ValueError("Media Vault is full. Increase its limit.")
        db.execute("UPDATE objects SET meta=? WHERE uid=?", (
            seal(key, json.dumps(info).encode(), uid + b"meta"), uid))
        return uid

    def entries(self, private, db=None):
        if db is not None:
            return list(self.iter_entries(private, db))
        with self.db() as db:
            return list(self.iter_entries(private, db))

    def iter_entries(self, private, db, size=None):
        query = "SELECT uid,eph,meta,size FROM objects WHERE meta IS NOT NULL"
        params = ()
        if size is not None:
            query += " AND size=?"
            params = (size,)
        query += " ORDER BY rowid DESC"
        for uid, eph, packet, size in db.execute(query, params):
            key = file_key(private, eph, uid)
            meta = json.loads(unseal(key, packet, uid + b"meta"))
            if size != meta["size"]:
                raise ValueError("Media size verification failed.")
            yield uid, key, meta

    def cover(self, uid, key):
        with self.db() as db:
            row = db.execute("SELECT meta FROM objects WHERE uid=?",
                             (uid,)).fetchone()
        if row is None:
            return ""
        return json.loads(unseal(key, row[0], uid + b"meta"))["cover"]

    def read_block(self, db, uid, key, size, seq):
        row = db.execute("SELECT packet FROM chunks WHERE uid=? AND seq=?",
                         (uid, seq)).fetchone()
        if not row:
            raise ValueError("Missing encrypted media chunk.")
        raw = unseal(key, row[0], uid + seq.to_bytes(8, "big"))
        if len(raw) != min(BLOCK, size - seq * BLOCK):
            raise ValueError("Damaged media chunk.")
        return raw

    def verify(self, uid, key, meta):
        with self.db() as db:
            self.verify_blocks(db, uid, key, meta, lambda: None)

    def verify_blocks(self, db, uid, key, meta, check):
        digest = hashlib.sha256()
        for offset in range(0, meta["size"], BLOCK):
            check()
            digest.update(self.read_block(
                db, uid, key, meta["size"], offset // BLOCK))
        if digest.hexdigest() != meta["digest"]:
            raise ValueError("Media content verification failed.")

    def save_copy(self, entry, path, check):
        uid, key, meta = entry
        path = Path(path)
        if path.resolve() == self.path.resolve():
            raise ValueError("Choose a different destination.")
        temporary = None
        digest = hashlib.sha256()
        try:
            with tempfile.NamedTemporaryFile(
                    dir=path.parent, delete=False) as output, self.db() as db:
                temporary = Path(output.name)
                for pos in range(0, meta["size"], BLOCK):
                    check()
                    raw = self.read_block(db, uid, key, meta["size"],
                                          pos // BLOCK)
                    output.write(raw)
                    digest.update(raw)
                if digest.hexdigest() != meta["digest"]:
                    raise ValueError("Media verification failed.")
                output.flush()
                os.fsync(output.fileno())
            check()
            os.replace(temporary, path)
        finally:
            if temporary:
                temporary.unlink(missing_ok=True)

    def organize(self, uid, key, updates):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT meta FROM objects WHERE uid=?",
                             (uid,)).fetchone()
            info = json.loads(unseal(key, row[0], uid + b"meta"))
            for field in ("favorite", "folder", "tags", "pending"):
                if field in updates:
                    info[field] = updates[field]
            db.execute("UPDATE objects SET meta=? WHERE uid=?", (
                seal(key, json.dumps(info).encode(), uid + b"meta"), uid))

    def delete(self, uid):
        with self.db() as db:
            db.execute("DELETE FROM objects WHERE uid=?", (uid,))

    def delete_all(self):
        """Remove all encrypted media copies from vault.media.db only.

        Original files on disk are never touched. Reclaims freed SQLite space.
        """
        with self.db() as db:
            removed = db.execute("DELETE FROM objects").rowcount
        if removed:
            with closing(
                sqlite3.connect(self.path, timeout=20, isolation_level=None)
            ) as db:
                db.execute("VACUUM")
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return removed

    def review(self, private, match, check, *, lazy_covers=False):
        """Resolve cold path checks and duplicates once credentials return."""
        entries = []
        with self.db() as db:
            for uid, key, meta in self.iter_entries(private, db):
                check()
                if lazy_covers:
                    meta["has_cover"] = bool(meta.pop("cover", ""))
                entries.append((uid, key, meta))
        seen, kept = {}, []
        for uid, key, meta in reversed(entries):
            check()
            pending = meta.get("pending", [])
            if pending:
                matches = [match(value) for value in pending]
                if True in matches:
                    self.delete(uid)
                    continue
                if None in matches:
                    continue
                self.organize(uid, key, {"pending": []})
                meta["pending"] = []
            digest = meta["digest"]
            if digest in seen:
                self.verify(*seen[digest])
                self.delete(uid)
            else:
                seen[digest] = uid, key, meta
                kept.append(seen[digest])
        return kept[::-1]
