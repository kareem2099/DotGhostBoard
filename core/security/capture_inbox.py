"""Public-key sealed captures written before the first authenticated UI
session.

The public X25519 key can seal new events after reboot. Its private key is
wrapped
by the Dashboard key and is only unwrapped transiently during authenticated
replay.
References: cryptography.io/en/stable/hazmat/primitives/asymmetric/x25519/
and cryptography.io/en/stable/hazmat/primitives/aead/ .
"""

import base64
import hashlib
import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from core import crypto
from core.security.profile_access import guarded
from core.clipboard.events import ClipboardEvent

CONTEXT = b"dotghostboard:capture-inbox:v1:"
MAX_CAPTURE_BYTES = 64 * 1024 * 1024
# Captures pile up only while locked, so a cap keeps them from filling the disk.
MAX_PENDING_CAPTURES = 1000
MAX_PENDING_BYTES = 512 * 1024 * 1024


class CaptureInboxError(ValueError):
    pass


def _public_bytes(key):
    return key.public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )


class CaptureInbox:
    def __init__(self, directory=None):
        self.directory = Path(directory or crypto._CFG_DIR)
        self.key_path = self.directory / "capture-inbox-key.json"
        self.db_path = self.directory / "capture-inbox.db"
        self.error = ""

    @contextmanager
    def _db(self):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        connection = sqlite3.connect(self.db_path)
        try:
            os.chmod(self.db_path, 0o600)
            connection.execute("PRAGMA secure_delete=ON")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS captures (seq INTEGER PRIMARY "
                "KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, key_id TEXT "
                "NOT NULL, packet BLOB NOT NULL)"
            )
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def count(self):
        if not self.db_path.exists():
            return 0
        with self._db() as connection:
            return connection.execute(
                "SELECT count(*) FROM captures"
            ).fetchone()[0]

    def _config(self):
        try:
            config = json.loads(self.key_path.read_text())
            public = base64.b64decode(config["public"], validate=True)
            if (
                config["version"] != 1
                or len(public) != 32
                or hashlib.sha256(public).hexdigest() != config["key_id"]
                or not isinstance(config["private_wrapped"], str)
            ):
                raise ValueError()
            X25519PublicKey.from_public_bytes(public)
            return config, public
        except Exception as exc:
            raise CaptureInboxError(
                "Automatic capture keys are missing or damaged. Unlock to "
                "check setup."
            ) from exc

    @property
    def available(self):
        try:
            self._config()
            return True
        except CaptureInboxError as exc:
            self.error = str(exc)
            return False

    @staticmethod
    def _private(config, public, session_key):
        raw = base64.b64decode(
            crypto.decrypt(
                config["private_wrapped"], session_key, CONTEXT + public
            ),
            validate=True,
        )
        private = X25519PrivateKey.from_private_bytes(raw)
        if _public_bytes(private.public_key()) != public:
            raise CaptureInboxError(
                "Automatic capture key verification failed."
            )
        return private

    def write_config(self, data):
        from core.security.vault.recovery_archive import atomic_write

        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(self.key_path, data)

    @guarded
    def prepare(self, session_key):
        try:
            if self.key_path.exists():
                config, public = self._config()
                self._private(config, public, session_key)
            else:
                if self.count():
                    raise CaptureInboxError(
                        "Pending captures exist but their key is missing. "
                        "Existing data was preserved."
                    )
                private = X25519PrivateKey.generate()
                public = _public_bytes(private.public_key())
                raw = private.private_bytes(
                    serialization.Encoding.Raw,
                    serialization.PrivateFormat.Raw,
                    serialization.NoEncryption(),
                )
                config = {
                    "version": 1,
                    "public": base64.b64encode(public).decode(),
                    "key_id": hashlib.sha256(public).hexdigest(),
                    "private_wrapped": crypto.encrypt(
                        base64.b64encode(raw).decode(),
                        session_key,
                        CONTEXT + public,
                    ),
                }
                self.write_config(json.dumps(config, sort_keys=True).encode())
            self.error = ""
        except Exception as exc:
            self.error = (
                "Automatic capture setup could not be opened. Pending "
                "captures were preserved."
            )
            raise CaptureInboxError(self.error) from exc

    def rewrapped_config(self, old_key, new_key):
        if not self.key_path.exists():
            return None
        config, public = self._config()
        private = self._private(config, public, old_key)
        raw = private.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
        config["private_wrapped"] = crypto.encrypt(
            base64.b64encode(raw).decode(), new_key, CONTEXT + public
        )
        return json.dumps(config, sort_keys=True).encode()

    def reset_empty(self):
        if self.count():
            raise CaptureInboxError(
                "Review pending captures before removing the Dashboard "
                "password."
            )
        self.key_path.unlink(missing_ok=True)

    @staticmethod
    def _serialize(event):
        from PyQt6.QtCore import QBuffer, QIODevice
        from PyQt6.QtGui import QImage

        data = {
            "version": 1,
            "type": event.content_type,
            "content": event.content,
            "preview": event.preview,
            "source_app": event.source_app,
            "source_text": event.source_text,
            "timestamp": event.timestamp,
        }
        if isinstance(event.content, QImage):
            buffer = QBuffer()
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            if not event.content.save(buffer, "PNG"):
                raise CaptureInboxError("Could not seal the clipboard image.")
            data["image_png"] = base64.b64encode(bytes(buffer.data())).decode()
            data["content"] = None
        raw = json.dumps(data, ensure_ascii=False).encode()
        if len(raw) > MAX_CAPTURE_BYTES:
            raise CaptureInboxError(
                "This clipboard capture exceeds the 64 MiB sealed-capture "
                "limit."
            )
        return raw

    @staticmethod
    def _deserialize(raw):
        if len(raw) > MAX_CAPTURE_BYTES:
            raise CaptureInboxError("Invalid sealed capture size.")
        data = json.loads(raw)
        if (
            data.get("version") != 1
            or data.get("type") not in ("text", "image", "video")
            or not isinstance(data.get("timestamp"), (int, float))
        ):
            raise CaptureInboxError("Invalid sealed capture.")
        if any(
            data.get(field) is not None and not isinstance(data[field], str)
            for field in ("preview", "source_app", "source_text")
        ):
            raise CaptureInboxError("Invalid sealed capture metadata.")
        content = data.get("content")
        if "image_png" in data:
            from PyQt6.QtGui import QImage

            content = QImage.fromData(
                base64.b64decode(data["image_png"], validate=True), "PNG"
            )
            if content.isNull():
                raise CaptureInboxError("Invalid sealed clipboard image.")
        elif not isinstance(content, str):
            raise CaptureInboxError("Invalid sealed clipboard content.")
        return ClipboardEvent(
            data["type"],
            content,
            preview=data.get("preview"),
            source_app=data.get("source_app"),
            source_text=data.get("source_text"),
            timestamp=data["timestamp"],
        )

    @staticmethod
    def _encryption_key(private, public, aad):
        return HKDF(
            algorithm=hashes.SHA256(), length=32, salt=None, info=aad
        ).derive(private.exchange(public))

    @guarded
    def append(self, event):
        config, public = self._config()
        record_id = uuid.uuid4().hex
        ephemeral = X25519PrivateKey.generate()
        ephemeral_public = _public_bytes(ephemeral.public_key())
        aad = CONTEXT + public + record_id.encode() + ephemeral_public
        key = self._encryption_key(
            ephemeral, X25519PublicKey.from_public_bytes(public), aad
        )
        nonce = os.urandom(12)
        packet = (
            b"\x01"
            + ephemeral_public
            + nonce
            + AESGCM(key).encrypt(nonce, self._serialize(event), aad)
        )
        with self._db() as connection:
            count, size = connection.execute(
                "SELECT count(*), coalesce(sum(length(packet)),0) "
                "FROM captures").fetchone()
            if (count >= MAX_PENDING_CAPTURES
                    or size + len(packet) > MAX_PENDING_BYTES):
                raise CaptureInboxError(
                    "Too many captures are waiting. Unlock to review them "
                    "before more can be saved.")
            connection.execute(
                "INSERT INTO captures(id,key_id,packet) VALUES (?,?,?)",
                (record_id, config["key_id"], packet),
            )
        self.error = ""

    def replay(self, session_key, consume):
        """Acknowledge only events accepted by the authenticated capture
        pipeline."""
        if not self.count():
            return 0
        config, public = self._config()
        private = self._private(config, public, session_key)
        last, replayed = 0, 0
        self.error = ""
        while True:
            with self._db() as connection:
                rows = connection.execute(
                    "SELECT seq,id,key_id,packet FROM captures WHERE seq>? "
                    "ORDER BY seq LIMIT 50",
                    (last,),
                ).fetchall()
            if not rows:
                return replayed
            for sequence, record_id, key_id, packet in rows:
                last = sequence
                try:
                    if (
                        key_id != config["key_id"]
                        or len(packet) < 61
                        or packet[:1] != b"\x01"
                    ):
                        raise CaptureInboxError(
                            "Invalid sealed capture envelope."
                        )
                    ephemeral, nonce = packet[1:33], packet[33:45]
                    aad = CONTEXT + public + record_id.encode() + ephemeral
                    key = self._encryption_key(
                        private,
                        X25519PublicKey.from_public_bytes(ephemeral),
                        aad,
                    )
                    event = self._deserialize(
                        AESGCM(key).decrypt(nonce, packet[45:], aad)
                    )
                except Exception:
                    self.error = (
                        "A sealed capture could not be opened; it was "
                        "preserved for recovery."
                    )
                    continue
                if not consume(event):
                    return replayed
                with self._db() as connection:
                    connection.execute(
                        "DELETE FROM captures WHERE id=?", (record_id,)
                    )
                replayed += 1
