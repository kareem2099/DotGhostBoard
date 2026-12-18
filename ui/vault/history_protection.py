"""Remove confirmed Vault duplicates from public history without copying Vault
data."""

import logging

from core import storage
from core.crypto import decrypt
from core.storage.database import _db

logger = logging.getLogger(__name__)

_SCAN_BATCH_SIZE = 200


def _iter_text_rows(batch_size: int = _SCAN_BATCH_SIZE):
    """Stream text history rows by ascending id without buffering the full DB.

    Cursor pagination (id > last_id) guarantees deleting matching rows never
    skips subsequent rows and bounds RAM usage to one batch at a time.
    """
    last_id = 0
    while True:
        with _db() as conn:
            rows = conn.execute(
                "SELECT id, content, is_secret FROM clipboard_items "
                "WHERE type = 'text' AND id > ? ORDER BY id ASC LIMIT ?",
                (last_id, batch_size),
            ).fetchall()
        if not rows:
            break
        batch = [dict(row) for row in rows]
        last_id = batch[-1]["id"]
        yield batch
        if len(batch) < batch_size:
            break


def remove_vault_history(dashboard, plaintext: str | None = None) -> None:
    vault = dashboard.security_service.vault
    if plaintext is None and vault.count() == 0:
        return

    target = plaintext.strip() if plaintext is not None else None
    key = dashboard.security_service.active_key
    controller = getattr(dashboard, "history_controller", None)
    removed = False

    for batch in _iter_text_rows():
        for item in batch:
            value = item.get("content", "")
            if item.get("is_secret"):
                if key is None:
                    continue
                try:
                    value = decrypt(value, key)
                except Exception:
                    continue
            try:
                matches = (
                    value.strip() == target
                    if target is not None
                    else vault.match_clipboard_secret(value) is True
                )
                if matches and storage.delete_item(
                    item["id"], secure=True, force=True
                ):
                    removed = True
                    if controller:
                        controller.remove_card(item["id"])
            except Exception:
                logger.warning(
                    "Could not remove a protected history entry", exc_info=True
                )
    if removed and controller:
        controller.refresh_stats()
