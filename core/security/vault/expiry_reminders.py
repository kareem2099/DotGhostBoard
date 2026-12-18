"""Offline token reminders. The locked profile needs only deadlines and IDs."""
import hashlib
import hmac
import json
from datetime import datetime
from pathlib import Path

from .recovery_archive import atomic_write


def deadline(value):
    if not value:
        return None
    try:
        expiry = datetime.fromisoformat(value)
        if len(value) == 10:
            expiry = expiry.replace(hour=23, minute=59, second=59)
        seconds = int(expiry.timestamp())
        return seconds if 0 < seconds <= 253402300799 else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def reminder_id(key, item_id):
    message = f"dotghostboard:expiry:v1:{item_id}".encode()
    return hmac.new(key, message, hashlib.sha256).hexdigest()[:32].upper()


def phone_code(key, item):
    when = deadline(item.expires_at)
    if when is None or item.category.lower() != "token":
        raise ValueError("Set a token expiry date first.")
    return f"DGB1:{reminder_id(key, item.id)}:{when}"


class ExpiryReminders:
    def __init__(self, vault_path):
        self.path = Path(vault_path).with_suffix(".reminders.json")

    def _read(self):
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text())

    def _save(self, state):
        atomic_write(self.path, json.dumps(state).encode())

    def sync(self, key, items):
        previous = self._read()
        current = {}
        for item in items:
            when = deadline(item.expires_at)
            if item.category.lower() == "token" and when is not None:
                uid = reminder_id(key, item.id)
                old = previous.get(uid)
                current[uid] = old if old and old[0] == when else [when, 0]
        if previous != current:
            self._save(current)

    def deliver(self, now, notify):
        state = self._read()
        due = {}
        for uid, (when, sent) in state.items():
            phase = 2 if now >= when else int(now >= when - 86400)
            if phase > sent:
                due[uid] = phase
        if due and notify(2 in due.values()):
            for uid, phase in due.items():
                state[uid][1] = phase
            self._save(state)
