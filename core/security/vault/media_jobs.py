"""Sealed file-import intents for interrupted desktop sessions."""

import json
import os
import uuid

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from core.security.profile_access import guarded

from .media_store import file_key, seal, unseal
from .recovery_archive import atomic_write


def folder(store):
    return store.path.with_suffix(".jobs")


def identity(stream):
    st = os.fstat(stream.fileno())
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]


@guarded
def remember(store, stream, kind, pending, history_id):
    with store.db() as db:
        pub, _ = store.settings(db)
    uid = uuid.uuid4().bytes
    ephemeral = X25519PrivateKey.generate()
    key = file_key(ephemeral, pub, uid)
    payload = json.dumps(dict(path=os.path.abspath(stream.name),
                              identity=identity(stream), kind=kind,
                              pending=pending, history_id=history_id)).encode()
    packet = (ephemeral.public_key().public_bytes_raw()
              + seal(key, payload, uid + b"intent"))
    directory = folder(store)
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / uid.hex()
    atomic_write(path, packet)
    return path


def read(path, private):
    uid = bytes.fromhex(path.name)
    if path.stat().st_size > 1024 * 1024:
        raise ValueError("Invalid media import intent.")
    packet = path.read_bytes()
    key = file_key(private, packet[:32], uid)
    return json.loads(unseal(key, packet[32:], uid + b"intent"))
