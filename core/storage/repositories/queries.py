"""Shared history filtering and stable ordering for every Dashboard view."""

from ..database import _db


def query_items(
    *,
    limit=200,
    offset=0,
    query=None,
    tag=None,
    collection_id=None,
    uncategorized=False,
):
    clauses, parameters = [], []
    if collection_id is not None:
        clauses.append("collection_id = ?")
        parameters.append(collection_id)
    elif uncategorized:
        clauses.append("collection_id IS NULL")
    if query is not None:
        clauses.append("type = 'text' AND content LIKE ? ESCAPE '\\'")
        escaped = (
            query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        parameters.append(f"%{escaped}%")
    if tag:
        normalized = tag.strip().lower()
        normalized = (
            normalized if normalized.startswith("#") else "#" + normalized
        )
        clauses.append("instr(',' || lower(coalesce(tags, '')) || ',', ?) > 0")
        parameters.append("," + normalized + ",")
    where = (
        " WHERE " + " AND ".join(f"({clause})" for clause in clauses)
        if clauses
        else ""
    )
    sql = (
        "SELECT * FROM clipboard_items"
        + where
        + " ORDER BY is_pinned DESC, coalesce(sort_order, 0) ASC, "
        "updated_at DESC, id DESC LIMIT ? OFFSET ?"
    )
    with _db() as connection:
        return [
            dict(row)
            for row in connection.execute(sql, (*parameters, limit, offset))
        ]
