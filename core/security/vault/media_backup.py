"""Portable passphrase-encrypted backups streamed in chunks."""

import hashlib
import io
import json
import os
import tempfile
import zipfile
from pathlib import Path

from core.security.passwords import (
    derive_password_key, new_kdf_config, validate_new_password,
)
from core.security.profile_access import guarded
from .media_store import BLOCK, seal, unseal

CONTEXT = b"dotghostboard/media-backup/v1/"
MAX_MANIFEST = 64 * 1024 * 1024


def export_media(store, private, path, password, check):
    validate_new_password(password)
    config = new_kdf_config()
    key = derive_password_key(password, config)
    path = Path(path)
    if path.resolve() == store.path.resolve():
        raise ValueError("Choose a separate backup file.")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        name = tmp.name
    try:
        inventory = io.BytesIO()
        inventory.write(b"[")
        with zipfile.ZipFile(name, "w") as archive, store.db() as db:
            db.execute("BEGIN")
            for uid, object_key, info in store.iter_entries(private, db):
                if info.get("pending"):
                    raise ValueError("Unlock to review pending media first.")
                digest = hashlib.sha256()
                with archive.open(uid.hex(), "w", force_zip64=True) as output:
                    for pos in range(0, info["size"], BLOCK):
                        check()
                        seq = pos // BLOCK
                        raw = store.read_block(db, uid, object_key,
                                               info["size"], seq)
                        digest.update(raw)
                        output.write(seal(key, raw, CONTEXT + uid
                                          + seq.to_bytes(8, "big")))
                if digest.hexdigest() != info["digest"]:
                    raise ValueError("Media verification failed.")
                row = json.dumps((uid.hex(), info)).encode()
                if inventory.tell() + len(row) + 2 > MAX_MANIFEST:
                    raise ValueError("Media backup index is too large.")
                if inventory.tell() > 1:
                    inventory.write(b",")
                inventory.write(row)
            inventory.write(b"]")
            archive.writestr("index", seal(key, inventory.getvalue(), CONTEXT))
            inventory.close()
            archive.writestr("kdf", json.dumps(config))
        check()
        with open(name, "rb") as completed:
            os.fsync(completed.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


class BackupStream:
    def __init__(self, source, key, uid, info, check):
        self.source, self.key, self.uid = source, key, uid
        self.info, self.check = info, check
        self.seq = 0
        self.remaining = info["size"]
        self.digest = hashlib.sha256()

    def read(self, n):
        self.check()
        if not self.remaining:
            if (self.source.read(1)
                    or self.digest.hexdigest() != self.info["digest"]):
                raise ValueError("Backup content verification failed.")
            return b""
        length = min(BLOCK, self.remaining)
        if n != length:
            raise ValueError("Unexpected media backup chunk length.")
        raw = unseal(self.key, self.source.read(length + 28),
                     CONTEXT + self.uid + self.seq.to_bytes(8, "big"))
        if len(raw) != length:
            raise ValueError("Truncated media backup.")
        self.digest.update(raw)
        self.remaining -= length
        self.seq += 1
        return raw


@guarded
def restore_media(store, private, path, password, check):
    with zipfile.ZipFile(path) as archive:
        if (archive.getinfo("kdf").file_size > 2048 or
                archive.getinfo("index").file_size > MAX_MANIFEST + 28):
            raise ValueError("Invalid media backup index.")
        key = derive_password_key(password, json.loads(archive.read("kdf")))
        from cryptography.exceptions import InvalidTag
        try:
            items = json.loads(unseal(key, archive.read("index"), CONTEXT))
        except InvalidTag as exc:
            message = "Incorrect passphrase or damaged backup."
            raise ValueError(message) from exc
        with store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            for uid, info in reversed(items):
                check()
                member = archive.getinfo(uid)
                if member.compress_type != zipfile.ZIP_STORED:
                    raise ValueError("Invalid media backup member.")
                with archive.open(member) as source:
                    reader = BackupStream(source, key, bytes.fromhex(uid),
                                          info, check)
                    store.add_to_transaction(db, reader, info["size"], info,
                                             private=private, check=check)
            check()
    return len(items)
