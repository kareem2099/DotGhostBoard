"""
core/storage/repositories/clips.py
──────────────────────────────────
Repository for clipboard items (text, image, video), encryption, search, and
cleanup.
"""

import os
import json as _json
import hashlib
from datetime import datetime
from core.constants import HISTORY_MAX_ITEMS
from ..database import _db, get_thumb_dir
from .tags import get_tags

_FILE_HASH_CACHE: dict[str, tuple[int, int, str]] = {}
_FILE_HASH_CACHE_LIMIT = 256


def _get_allowed_media_roots() -> list[str]:
    """
    Return the strictly allowed canonical root directories for reading and
    deleting media files:
      - ~/.config/dotghostboard/ (captures, pins, v_logs, etc.)
      - Active captures_dir and thumb_dir from database module
      - System/test temporary directory (tempfile.gettempdir())
    """
    import tempfile

    roots = [
        os.path.realpath(os.path.expanduser("~/.config/dotghostboard")),
        os.path.realpath(tempfile.gettempdir()),
    ]
    try:
        from ..database import get_thumb_dir, get_captures_dir

        for getter in (get_thumb_dir, get_captures_dir):
            d = getter()
            if d:
                roots.append(os.path.realpath(d))
    except Exception:
        pass
    return list(dict.fromkeys(roots))


def _get_allowed_media_prefixes() -> tuple[str, ...]:
    """
    Return canonical directory prefix strings (with trailing separator)
    for all allowed media root directories.
    """
    roots = _get_allowed_media_roots()
    prefixes = []
    for r in roots:
        prefixes.append(r if r.endswith(os.sep) else r + os.sep)
    return tuple(prefixes)


def _is_path_in_allowed_roots(filepath: str) -> str | None:
    """
    Resolve filepath and verify it is strictly located inside one of the
    allowed media roots.
    Returns the resolved canonical path, or None if invalid or outside
    allowed boundaries.
    """
    if not filepath or not isinstance(filepath, str):
        return None
    try:
        resolved = os.path.realpath(os.path.abspath(filepath))
    except (ValueError, OSError):
        return None

    prefixes = _get_allowed_media_prefixes()
    if not resolved.startswith(prefixes):
        return None

    return resolved


def _get_safe_image_path(filepath: str) -> str | None:
    """
    Validate that filepath is a legitimate regular file located strictly
    inside allowed application media directories or temporary storage.
    """
    if not filepath or not isinstance(filepath, str):
        return None
    try:
        safe_path = os.path.realpath(os.path.abspath(filepath))
    except (ValueError, OSError):
        return None

    prefixes = _get_allowed_media_prefixes()
    if not safe_path.startswith(prefixes):
        return None

    if os.path.isfile(safe_path):
        return safe_path
    return None


def _safe_remove_file(filepath: str) -> bool:
    """
    Safely delete a file ONLY if it is strictly located inside allowed
    application
    media directories or temporary storage. Prevents any arbitrary file
    deletion.
    """
    if not filepath or not isinstance(filepath, str):
        return False
    try:
        safe_path = os.path.realpath(os.path.abspath(filepath))
    except (ValueError, OSError):
        return False

    prefixes = _get_allowed_media_prefixes()
    if not safe_path.startswith(prefixes):
        return False

    if os.path.isfile(safe_path):
        try:
            os.remove(safe_path)
            return True
        except OSError:
            return False
    return False


def _get_file_hash(filepath: str) -> str | None:
    """Calculate SHA-256 hash of a file for image duplicate detection."""
    safe_path = _get_safe_image_path(filepath)
    if not safe_path:
        return None

    prefixes = _get_allowed_media_prefixes()
    if not safe_path.startswith(prefixes):
        return None

    try:
        st = os.stat(safe_path)
    except OSError:
        return None
    cached = _FILE_HASH_CACHE.get(safe_path)
    if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]

    sha256 = hashlib.sha256()
    try:
        with open(safe_path, "rb") as f:
            while chunk := f.read(65536):
                sha256.update(chunk)
        digest = sha256.hexdigest()
    except (OSError, PermissionError):
        return None
    if len(_FILE_HASH_CACHE) >= _FILE_HASH_CACHE_LIMIT:
        _FILE_HASH_CACHE.clear()
    _FILE_HASH_CACHE[safe_path] = (st.st_mtime_ns, st.st_size, digest)
    return digest


def bump_duplicate_image_by_hash(
    content_hash: str, content_size: int
) -> tuple[int, str] | None:
    """Find a recent image with matching size and SHA-256 and bump it.

    Returns (item_id, existing_path) if found, else None. Lets callers avoid
    writing a duplicate PNG to disk only to delete it immediately.
    """
    prefixes = _get_allowed_media_prefixes()
    with _db() as conn:
        rows = conn.execute(
            "SELECT id, content FROM clipboard_items "
            "WHERE type = 'image' ORDER BY updated_at DESC LIMIT 100"
        ).fetchall()

        for row in rows:
            existing_path = _get_safe_image_path(row["content"])
            if not existing_path or not existing_path.startswith(prefixes):
                continue
            try:
                if os.path.getsize(existing_path) != content_size:
                    continue
            except OSError:
                continue
            if _get_file_hash(existing_path) == content_hash:
                now = datetime.now().isoformat()
                conn.execute(
                    "UPDATE clipboard_items SET updated_at = ?, "
                    "sort_order = 0, copy_count = copy_count + 1 WHERE id = ?",
                    (now, row["id"]),
                )
                return row["id"], row["content"]
    return None


def add_item(item_type: str, content: str, preview: str = None) -> int:
    """
    Add a new item to the database.
    If the item already exists (by content or image hash), bump its updated_at
    (move to top) and increment its copy_count, then return the existing ID
    so the watcher can refresh the UI.
    """
    now = datetime.now().isoformat()
    with _db() as conn:
        # 1. Direct content match (text string, video path, or image path)
        existing = conn.execute(
            "SELECT id FROM clipboard_items WHERE content = ? LIMIT 1",
            (content,),
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE clipboard_items SET updated_at = ?, sort_order = "
                "0, copy_count = copy_count + 1 WHERE id = ?",
                (now, existing["id"]),
            )
            return existing["id"]

        # 2. Image content hash match (duplicate screenshots / pixel data)
        if item_type == "image":
            safe_content = _get_safe_image_path(content)
            if safe_content:
                prefixes = _get_allowed_media_prefixes()
                if safe_content.startswith(prefixes):
                    new_hash = _get_file_hash(safe_content)
                    if new_hash:
                        new_size = os.path.getsize(safe_content)
                        rows = conn.execute(
                            "SELECT id, content FROM clipboard_items "
                            "WHERE type = 'image' ORDER BY updated_at "
                            "DESC LIMIT 100"
                        ).fetchall()
                        for row in rows:
                            existing_path = _get_safe_image_path(
                                row["content"]
                            )
                            if existing_path and existing_path.startswith(
                                prefixes
                            ):
                                if (
                                    os.path.getsize(existing_path) == new_size
                                    and _get_file_hash(existing_path)
                                    == new_hash
                                ):
                                    _safe_remove_file(safe_content)
                                    conn.execute(
                                        "UPDATE clipboard_items SET "
                                        "updated_at = ?, sort_order = 0, "
                                        "copy_count = copy_count + 1 "
                                        "WHERE id = ?",
                                        (now, row["id"]),
                                    )
                                    return row["id"]

        # 3. New item insertion
        cursor = conn.execute(
            "INSERT INTO clipboard_items (type, content, preview, "
            "is_pinned, copy_count, created_at, updated_at) "
            "VALUES (?, ?, ?, 0, 1, ?, ?)",
            (item_type, content, preview, now, now),
        )
        return cursor.lastrowid


def add_encrypted_item(ciphertext: str, preview: str = "") -> int:
    """Insert an already-encrypted ciphertext item directly with is_secret=1
    (zero plaintext in DB)."""
    now = datetime.now().isoformat()
    with _db() as conn:
        cursor = conn.execute(
            "\n            INSERT INTO clipboard_items (type, content, "
            "preview, is_secret, is_pinned, copy_count, created_at, "
            "updated_at)\n            VALUES ('text', ?, ?, 1, 0, 1, ?, ?)\n  "
            "      ",
            (ciphertext, preview, now, now),
        )
        return cursor.lastrowid


def increment_copy_count(item_id: int) -> int:
    """
    Increment the copy_count for an item (called when user presses the copy
    button).
    Returns the new copy_count value.
    """
    with _db() as conn:
        conn.execute(
            "UPDATE clipboard_items SET copy_count = copy_count + 1 WHERE "
            "id = ?",
            (item_id,),
        )
        cursor = conn.execute(
            "SELECT copy_count FROM clipboard_items WHERE id = ?", (item_id,)
        )
        row = cursor.fetchone()
        return row["copy_count"] if row else 0


def reset_copy_count(item_id: int) -> bool:
    """Reset the copy_count for an item to 0. Returns True if updated, False if
    item not found."""
    with _db() as conn:
        cursor = conn.execute(
            "UPDATE clipboard_items SET copy_count = 0 WHERE id = ?",
            (item_id,),
        )
        return cursor.rowcount > 0


def get_all_items(limit: int = 200, offset: int = 0) -> list:
    """
    Retrieve all items.
    Pinned items first + descending order by date.
    """
    from .queries import query_items

    return query_items(limit=limit, offset=offset)


def get_item_by_content(content: str) -> dict | None:
    """Get item by its content"""
    with _db() as conn:
        cursor = conn.execute(
            "SELECT * FROM clipboard_items WHERE content = ? LIMIT 1",
            (content,),
        )
        row = cursor.fetchone()
        return dict(row) if row else None


def get_item_by_id(item_id: int) -> dict | None:
    """Get item by its ID"""
    with _db() as conn:
        cursor = conn.execute(
            "SELECT * FROM clipboard_items WHERE id = ?", (item_id,)
        )
        row = cursor.fetchone()
        return dict(row) if row else None


def search_items(
    query: str,
    tag_filter: str | None = None,
    limit: int = 200,
    offset: int = 0,
) -> list[dict]:
    """
    Search text items by content.

    Args:
        query:      Free-text search (empty string → all text items).
        tag_filter: Optional tag string like '#code'. When provided, only
                    items that carry that tag are returned.

    Combines results as:  content LIKE query  AND  tag_filter (if set).
    """
    from .queries import query_items

    return query_items(query=query, tag=tag_filter, limit=limit, offset=offset)


def toggle_pin(item_id: int) -> bool:
    """
    Toggle pin status.
    Returns the new state (True = pinned).
    """
    item = get_item_by_id(item_id)
    if not item:
        return False

    new_state = 0 if item["is_pinned"] else 1
    now = datetime.now().isoformat()

    with _db() as conn:
        conn.execute(
            """
            UPDATE clipboard_items
            SET is_pinned = ?, updated_at = ?
            WHERE id = ?
        """,
            (new_state, now, item_id),
        )
    return bool(new_state)


def update_item_field(item_id: int, field: str, value: any) -> None:
    """Update a specific field for an item with whitelist protection."""
    ALLOWED = {"is_secret", "is_pinned", "sort_order", "collection_id"}
    if field not in ALLOWED:
        raise ValueError(
            f"Field '{field}' is not whitelisted for direct update"
        )

    now = datetime.now().isoformat()
    with _db() as conn:
        conn.execute(
            "UPDATE clipboard_items SET "
            f"{field}"
            " = ?, updated_at = ? WHERE id = ?",
            (value, now, item_id),
        )


def update_preview(item_id: int, preview_path: str) -> None:
    """Store a thumbnail / preview path for an item (S002)."""
    now = datetime.now().isoformat()
    with _db() as conn:
        conn.execute(
            "UPDATE clipboard_items SET preview = ?, updated_at = ? WHERE "
            "id = ?",
            (preview_path, now, item_id),
        )


def update_sort_order(item_id: int, order: int) -> None:
    """Persist drag-and-drop sort order for a pinned card (S006)."""
    with _db() as conn:
        conn.execute(
            "UPDATE clipboard_items SET sort_order = ? WHERE id = ?",
            (order, item_id),
        )


def reorder_items(item_ids: list[int]) -> dict[int, int]:
    """Reorder visible records atomically while preserving every other record's
    slot."""
    with _db() as conn:
        rows = conn.execute(
            "SELECT id FROM clipboard_items ORDER BY is_pinned DESC, "
            "coalesce(sort_order, 0) ASC, updated_at DESC, id DESC"
        ).fetchall()
        existing = {row["id"] for row in rows}
        requested = list(dict.fromkeys(i for i in item_ids if i in existing))
        selected = set(requested)
        replacements = iter(requested)
        ordered = [
            next(replacements) if row["id"] in selected else row["id"]
            for row in rows
        ]
        ranks = {item_id: rank for rank, item_id in enumerate(ordered)}
        conn.executemany(
            "UPDATE clipboard_items SET sort_order = ? WHERE id = ?",
            [(rank, item_id) for item_id, rank in ranks.items()],
        )
        return ranks


def export_items_txt(item_ids: list[int]) -> str:
    """Export items as plain text. One block per item."""
    lines = []
    for iid in item_ids:
        item = get_item_by_id(iid)
        if not item:
            continue
        lines.append(f"[{item['type'].upper()}] {item['created_at']}")
        if item["type"] == "text":
            lines.append(item["content"])
        else:
            lines.append(item["content"])
        if item.get("tags"):
            lines.append(f"Tags: {item['tags']}")
        lines.append("")  # blank separator
    return "\n".join(lines)


def export_items_json(item_ids: list[int]) -> list[dict]:
    """Export items as a JSON-serializable list of dicts."""
    result = []
    for iid in item_ids:
        item = get_item_by_id(iid)
        if item:
            result.append(
                {
                    "id": item["id"],
                    "type": item["type"],
                    "content": item["content"],
                    "tags": item.get("tags", ""),
                    "is_pinned": item["is_pinned"],
                    "created_at": item["created_at"],
                }
            )
    return result


def export_items(item_ids: list[int], fmt: str) -> str:
    """
    Export items to a formatted string.
    fmt: 'txt' or 'json'
    Returns the formatted string content.
    """
    from datetime import datetime as _dt

    if fmt == "json":
        rows = []
        for iid in item_ids:
            item = get_item_by_id(iid)
            if item:
                rows.append(
                    {
                        "id": item["id"],
                        "type": item["type"],
                        "content": item["content"],
                        "created_at": item["created_at"],
                        "tags": get_tags(item["id"]),
                    }
                )
        return _json.dumps(rows, indent=2, ensure_ascii=False)

    else:  # txt
        lines = []
        for iid in item_ids:
            item = get_item_by_id(iid)
            if not item:
                continue
            ts = item.get("created_at", "")
            try:
                ts = _dt.fromisoformat(ts).strftime("%Y-%m-%d %H:%M")
            except Exception:
                pass
            lines.append(f"[{ts}] ({item['type'].upper()})")
            lines.append(item["content"])
            tags = get_tags(item["id"])
            if tags:
                lines.append("Tags: " + ", ".join(tags))
            lines.append("─" * 48)
        return "\n".join(lines)


def delete_item(
    item_id: int, secure: bool = False, force: bool = False
) -> bool:
    """
    Delete item — pinned items are protected unless force=True.

    Args:
        item_id: ID of the item to delete.
        secure:  If True, overwrite database columns and file bytes before
        deletion.
        force:   If True, delete even if the item is pinned (e.g. migrating
        to Vault).
    """
    item = get_item_by_id(item_id)
    if not item:
        return False
    if item["is_pinned"] and not force:
        return False  # ← basic protection for pinned items

    # Secure-delete file-based items if requested
    if secure and item["type"] in ("image", "video"):
        from core.secure_delete import secure_delete

        for path in (item["content"], item.get("preview")):
            safe_p = _get_safe_image_path(path)
            if safe_p:
                secure_delete(safe_p)
        # Also secure-delete thumbnail
        thumb = os.path.join(get_thumb_dir(), f"{item_id}.png")
        safe_thumb = _get_safe_image_path(thumb)
        if safe_thumb:
            secure_delete(safe_thumb)
    else:
        # Original cleanup: plain safe remove
        for path in (item["content"], item.get("preview")):
            if item["type"] in ("image", "video"):
                _safe_remove_file(path)
        # Also remove thumbnail if not secure
        thumb = os.path.join(get_thumb_dir(), f"{item_id}.png")
        _safe_remove_file(thumb)

    with _db() as conn:
        if secure:
            conn.execute("PRAGMA secure_delete = ON")
            conn.execute(
                "UPDATE clipboard_items SET content = '', preview = '' "
                "WHERE id = ?",
                (item_id,),
            )
            conn.execute(
                "DELETE FROM clipboard_items WHERE id = ?", (item_id,)
            )
        else:
            conn.execute(
                "DELETE FROM clipboard_items WHERE id = ?", (item_id,)
            )

    if secure:
        try:
            with _db() as chk_conn:
                res = chk_conn.execute(
                    "PRAGMA wal_checkpoint(TRUNCATE)"
                ).fetchone()
                if res and res[0] != 0:
                    import logging

                    logging.getLogger(__name__).warning(
                        "WAL checkpoint busy (code %s)", res[0]
                    )
        except Exception:
            pass

    return True


def delete_unpinned_items():
    """Delete all unpinned items (Clear History) and their files"""
    with _db() as conn:
        rows = conn.execute("""
            SELECT id, type, content, preview
            FROM clipboard_items
            WHERE is_pinned = 0 AND type IN ('image', 'video')
        """).fetchall()

    for row in rows:
        # Remove original and preview files safely
        for path in (row["content"], row["preview"]):
            _safe_remove_file(path)
        # Remove auto-generated thumbnail safely
        thumb = os.path.join(get_thumb_dir(), f"{row['id']}.png")
        _safe_remove_file(thumb)

    with _db() as conn:
        conn.execute("DELETE FROM clipboard_items WHERE is_pinned = 0")


def mark_secret(item_id: int, secret: bool) -> None:
    """
    Toggle the is_secret flag on an item.

    NOTE: This only sets the flag — it does NOT encrypt/decrypt the content.
    Use encrypt_item() / decrypt_item() for that.
    """
    now = datetime.now().isoformat()
    with _db() as conn:
        conn.execute(
            "UPDATE clipboard_items SET is_secret = ?, updated_at = ? "
            "WHERE id = ?",
            (1 if secret else 0, now, item_id),
        )


def encrypt_item(item_id: int, key: bytes) -> bool:
    """
    Encrypt an item's content in-place using AES-256-GCM.
    Sets is_secret = 1 after encryption.

    Returns False if:
      - Item not found
      - Item is already encrypted (is_secret = 1)
      - Item type is not 'text' (binary items are referenced by path, not
      stored inline)
    """
    from core.crypto import encrypt as _encrypt

    item = get_item_by_id(item_id)
    if not item:
        return False
    if item.get("is_secret"):
        return False  # Already encrypted
    if item["type"] != "text":
        return False  # File paths are not encrypted — only text content

    ciphertext = _encrypt(item["content"], key)
    now = datetime.now().isoformat()
    with _db() as conn:
        conn.execute(
            "UPDATE clipboard_items SET content = ?, is_secret = 1, "
            "updated_at = ? WHERE id = ?",
            (ciphertext, now, item_id),
        )
    return True


def decrypt_item(item_id: int, key: bytes) -> str | None:
    """
    Decrypt and return the plaintext content of a secret item.
    Does NOT modify the database — returns plaintext for in-memory use only.

    Returns:
        Plaintext string  — if decryption succeeded.
        Plain content     — if item is not secret (pass-through).
        None              — if item not found or decryption fails.
    """
    from core.crypto import decrypt as _decrypt

    item = get_item_by_id(item_id)
    if not item:
        return None
    if not item.get("is_secret"):
        return item["content"]  # Not encrypted — return as-is
    try:
        return _decrypt(item["content"], key)
    except ValueError:
        return None  # Wrong key or corrupted data


def decrypt_item_permanent(item_id: int, key: bytes) -> bool:
    """
    Decrypt an item and store the plaintext back in the DB (un-secret it).
    Sets is_secret = 0 after decryption.

    Returns True on success, False if item not found / wrong key.
    """
    plaintext = decrypt_item(item_id, key)
    if plaintext is None:
        return False
    now = datetime.now().isoformat()
    with _db() as conn:
        conn.execute(
            "UPDATE clipboard_items SET content = ?, is_secret = 0, "
            "updated_at = ? WHERE id = ?",
            (plaintext, now, item_id),
        )
    return True


def get_secret_items() -> list[dict]:
    """Return all items marked as secret (is_secret = 1)."""
    with _db() as conn:
        cursor = conn.execute("""
            SELECT * FROM clipboard_items
            WHERE is_secret = 1
            ORDER BY is_pinned DESC, created_at DESC
            """)
        return [dict(row) for row in cursor.fetchall()]


def encrypt_all_text_items(key: bytes) -> int:
    """
    Encrypt ALL unencrypted text items in one call.
    Useful when the user enables master password on an existing database.
    Returns the number of items encrypted.
    """
    with _db() as conn:
        rows = conn.execute("""
            SELECT id FROM clipboard_items
            WHERE type = 'text' AND is_secret = 0
            """).fetchall()
    count = 0
    for row in rows:
        if encrypt_item(row["id"], key):
            count += 1
    return count


def decrypt_all_secret_items(key: bytes) -> int:
    """
    Permanently decrypt ALL secret items.
    Used when the user removes their master password.
    Two-phase atomic approach: verifies all items decrypt in-memory before
    mutating DB.
    Returns the number of items decrypted, or -1 if key is wrong or any item
    is corrupted.
    """
    try:
        with _db() as db:
            db.execute("BEGIN IMMEDIATE")
            return rewrite_secret_items(db, key, None)
    except ValueError:
        return -1


def rewrite_secret_items(db, old_key, new_key):
    """Transform every protected row under the caller's write transaction."""
    from core.crypto import decrypt, encrypt

    # Read every row first, so updates never touch a table being scanned.
    rows = db.execute("SELECT id,content FROM clipboard_items "
                      "WHERE is_secret=1 ORDER BY id").fetchall()
    now = datetime.now().isoformat()
    count = 0
    for item_id, ciphertext in rows:
        plain = decrypt(ciphertext, old_key)
        content = encrypt(plain, new_key) if new_key is not None else plain
        db.execute("UPDATE clipboard_items SET content=?,is_secret=?,"
                   "updated_at=? WHERE id=?",
                   (content, int(new_key is not None), now, item_id))
        count += 1
    return count


def reencrypt_all_secret_items(old_key: bytes, new_key: bytes) -> int:
    try:
        with _db() as db:
            db.execute("BEGIN IMMEDIATE")
            return rewrite_secret_items(db, old_key, new_key)
    except ValueError:
        return -1


def clean_old_captures(keep: int = 100) -> int:
    """
    Delete the oldest unpinned image/video items beyond the `keep` limit.
    Also removes their .png files from data/captures/ and data/thumbnails/.
    Returns the number of items deleted.
    """
    with _db() as conn:
        rows = conn.execute("""
            SELECT id, type, content, preview
            FROM clipboard_items
            WHERE is_pinned = 0 AND type IN ('image', 'video')
            ORDER BY created_at DESC
        """).fetchall()

    rows = [dict(r) for r in rows]
    to_delete = rows[keep:]  # everything beyond the keep-th newest

    if not to_delete:
        return 0

    deleted = 0
    for row in to_delete:
        # Remove capture file safely
        for path in (row["content"], row["preview"]):
            _safe_remove_file(path)
        # Also remove from thumbnails dir by item id safely
        thumb = os.path.join(get_thumb_dir(), f"{row['id']}.png")
        _safe_remove_file(thumb)
        deleted += 1

    # Bulk-delete all rows in a single transaction
    if to_delete:
        ids = [row["id"] for row in to_delete]
        placeholders = ",".join("?" * len(ids))
        with _db() as conn:
            conn.execute(
                f"DELETE FROM clipboard_items WHERE id IN ({placeholders})",
                ids,
            )

    return deleted


def auto_purge_history(
    max_items: int = HISTORY_MAX_ITEMS,
    chunk: int = 50,
    *,
    removed_ids: list[int] | None = None,
) -> int:
    """
    Trim the oldest unpinned, non-secret items when the total count
    exceeds `max_items`. Removes up to `chunk` items per call to avoid
    a large blocking DELETE on the UI thread.

    Returns the number of items deleted (0 if under the limit).
    """
    with _db() as conn:
        total = conn.execute(
            "SELECT COUNT(*) FROM clipboard_items WHERE is_pinned = 0 AND "
            "is_secret = 0"
        ).fetchone()[0]

        if total <= max_items:
            return 0

        to_remove = min(total - max_items, chunk)
        rows = conn.execute(
            """
            SELECT id, type, content, preview
            FROM clipboard_items
            WHERE is_pinned = 0 AND is_secret = 0
            ORDER BY updated_at ASC
            LIMIT ?
            """,
            (to_remove,),
        ).fetchall()

        if not rows:
            return 0

        ids = [row["id"] for row in rows]
        placeholders = ",".join("?" * len(ids))
        conn.execute(
            f"DELETE FROM clipboard_items WHERE id IN ({placeholders})", ids
        )

    for row in rows:
        for path in (row["content"], row["preview"]):
            if row["type"] in ("image", "video"):
                _safe_remove_file(path)
        thumb = os.path.join(get_thumb_dir(), f"{row['id']}.png")
        _safe_remove_file(thumb)

    if removed_ids is not None:
        removed_ids.extend(ids)
    return len(ids)
