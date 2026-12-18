"""
core/storage/repositories/stats.py
──────────────────────────────────
Repository queries for dashboard statistics and counters.
"""

from datetime import datetime
from ..database import _db


def get_today_stats() -> dict:
    """
    Get summary statistics for the dashboard state header:
    - total_today: number of items created today
    - total_copies: sum of all item copy counts
    - top_copied_preview: snippet of most copied item created today
    - top_copied_count: copy count of top item
    - total_pinned: total count of pinned items
    """
    today_prefix = datetime.now().strftime("%Y-%m-%d")
    today_like = f"{today_prefix}%"
    with _db() as conn:
        agg = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN created_at LIKE ? THEN 1 ELSE 0 END)
                    AS total_today,
                COALESCE(SUM(copy_count), 0) AS total_copies,
                SUM(CASE WHEN is_pinned = 1 THEN 1 ELSE 0 END)
                    AS total_pinned,
                SUM(CASE WHEN type = 'text' THEN 1 ELSE 0 END) AS texts,
                SUM(CASE WHEN type = 'image' THEN 1 ELSE 0 END) AS images
            FROM clipboard_items
            """,
            (today_like,),
        ).fetchone()

        top_row = conn.execute(
            """
            SELECT preview, content, copy_count
            FROM clipboard_items
            WHERE copy_count > 0
              AND created_at LIKE ?
              AND COALESCE(is_secret, 0) = 0
            ORDER BY copy_count DESC, updated_at DESC
            LIMIT 1
            """,
            (today_like,),
        ).fetchone()

        all_row = conn.execute(
            """
            SELECT preview, content, copy_count
            FROM clipboard_items
            WHERE copy_count > 0
              AND COALESCE(is_secret, 0) = 0
            ORDER BY copy_count DESC, updated_at DESC
            LIMIT 1
            """
        ).fetchone()

    top_copied_preview = ""
    top_copied_count = 0
    if top_row:
        top_copied_preview = top_row["preview"] or top_row["content"] or ""
        top_copied_count = top_row["copy_count"]

    all_time_top_preview = ""
    all_time_top_count = 0
    if all_row:
        all_time_top_preview = all_row["preview"] or all_row["content"] or ""
        all_time_top_count = all_row["copy_count"]

    total = agg["total"] or 0
    total_pinned = agg["total_pinned"] or 0
    return {
        "total": total,
        "total_today": agg["total_today"] or 0,
        "total_copies": agg["total_copies"] or 0,
        "texts": agg["texts"] or 0,
        "images": agg["images"] or 0,
        "top_copied_preview": (
            top_copied_preview[:25] + "…"
            if len(top_copied_preview) > 25
            else top_copied_preview
        ),
        "top_copied_count": top_copied_count,
        "all_time_top_preview": (
            all_time_top_preview[:25] + "…"
            if len(all_time_top_preview) > 25
            else all_time_top_preview
        ),
        "all_time_top_count": all_time_top_count,
        "total_pinned": total_pinned,
        "pinned": total_pinned,
    }


def get_stats() -> dict:
    """Quick statistics for the Dashboard."""
    with _db() as conn:
        row = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN is_pinned = 1 THEN 1 ELSE 0 END) AS pinned,
                SUM(CASE WHEN type = 'text' THEN 1 ELSE 0 END) AS texts,
                SUM(CASE WHEN type = 'image' THEN 1 ELSE 0 END) AS images
            FROM clipboard_items
            """
        ).fetchone()
    return {
        "total": row["total"] or 0,
        "pinned": row["pinned"] or 0,
        "texts": row["texts"] or 0,
        "images": row["images"] or 0,
    }
