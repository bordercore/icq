"""
Local ICQ message explorer for messages.sqlite

Backend API server. The frontend is served from index.html.

Run:
    pip install flask flask-cors
    python app.py

The backend runs on http://localhost:8300 and serves API endpoints.
The frontend index.html calls these endpoints.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, List, Tuple

from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS
import os

app = Flask(__name__)
CORS(app)  # Enable CORS for frontend to call backend API

DB_PATH = "icq_archive.sqlite"


def _sanitize_column_name(name: str | None) -> str | None:
    """Allow only simple SQL column identifiers: letters, digits, underscore."""
    if not name:
        return None
    name = str(name)
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        return name
    return None


def _parse_timestamp(value: Any) -> datetime | None:
    """Best-effort parse of a timestamp value into a timezone-aware datetime."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        # Assume Unix epoch seconds.
        return datetime.fromtimestamp(value, tz=timezone.utc)
    if isinstance(value, str):
        # Try ISO 8601-ish formats, including potential trailing 'Z'.
        text = value.strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            return None
    return None


def _attach_thread_column(
    columns: List[str],
    rows: List[List[Any]],
    gap_minutes: int = 30,
) -> Tuple[List[str], List[List[Any]]]:
    """Attach a 'thread' column based on timestamp gaps.

    Messages are assigned to the same thread if the gap between consecutive
    timestamps (in the current result ordering) is <= gap_minutes. A new thread
    starts when the gap is larger or when the timestamp cannot be parsed.
    """
    # Look for a timestamp column we can use.
    ts_idx = -1
    if "timestamp" in columns:
        ts_idx = columns.index("timestamp")
    elif "timestamp_utc" in columns:
        ts_idx = columns.index("timestamp_utc")

    if ts_idx == -1 or not rows:
        # Nothing to do.
        return columns, rows

    new_columns = ["thread"] + list(columns)
    new_rows: List[List[Any]] = []

    prev_dt: datetime | None = None
    thread_counter = 0
    max_gap = timedelta(minutes=gap_minutes)

    for row in rows:
        raw_ts = row[ts_idx]
        dt = _parse_timestamp(raw_ts)

        if dt is None or prev_dt is None or dt - prev_dt > max_gap:
            thread_counter += 1
        prev_dt = dt if dt is not None else prev_dt

        thread_label = f"T{thread_counter:03d}"
        new_rows.append([thread_label] + row)

    return new_columns, new_rows

@app.route("/", methods=["GET"])
def index() -> str:
    """Serve the index.html file."""
    import os
    from flask import send_from_directory
    return send_from_directory(os.path.dirname(__file__), "index.html")

@app.route("/senders", methods=["GET"])
def list_senders() -> Any:
    """Return a unique, sorted list of senders from the database."""
    try:
        with sqlite3.connect(DB_PATH) as conn:
            # Get senders that are present in both message and contact tables
            cur = conn.execute(
                "SELECT DISTINCT COALESCE(c.nickname, c.first_name, c.last_name, CAST(c.uin AS TEXT)) AS sender "
                "FROM contact c "
                "INNER JOIN message m ON (m.contact_id = c.id OR (m.contact_id IS NULL AND m.uin = c.uin)) "
                "WHERE (c.nickname IS NOT NULL AND c.nickname != '') "
                "   OR (c.first_name IS NOT NULL AND c.first_name != '') "
                "   OR (c.last_name IS NOT NULL AND c.last_name != '') "
                "   OR c.uin IS NOT NULL "
                "ORDER BY sender COLLATE NOCASE"
            )
            senders = [row[0] for row in cur.fetchall()]
        return jsonify({"senders": senders})
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc), "senders": []}), 500


def _query_by_sender(
    sender: str,
    page: int,
    page_size: int,
    sort_column: str | None = None,
    sort_direction: str = "asc",
    search: str = "",
) -> dict[str, Any]:
    """Return rows and metadata for a conversation filtered by sender and search."""
    offset = (page - 1) * page_size
    sort_col = _sanitize_column_name(sort_column) or "timestamp"
    valid_cols = {"sender", "direction", "text", "timestamp_utc", "timestamp"}
    if sort_col not in valid_cols:
        sort_col = "timestamp"
    # Map column names to SQL expressions for ORDER BY
    if sort_col == "timestamp" or sort_col == "timestamp_utc":
        sort_col_sql = "timestamp"  # Use alias from SELECT
    elif sort_col == "sender":
        sort_col_sql = "sender"  # Use alias from SELECT
    elif sort_col in ("direction", "text"):
        sort_col_sql = f"m.{sort_col}"
    else:
        sort_col_sql = "m.timestamp_utc"
    direction_sql = "DESC" if str(sort_direction).lower() == "desc" else "ASC"
    order_clause = f" ORDER BY {sort_col_sql} {direction_sql}"

    search = search or ""
    # Note: sender is now a computed column from contact table
    search_params: list[Any] = []
    search_sql_fragment = ""
    if search:
        pattern = f"%{search}%"
        # Build search conditions for each searchable column
        search_conditions = [
            "COALESCE(c.nickname, c.first_name, c.last_name, CAST(m.uin AS TEXT)) LIKE ?",
            "CAST(m.direction AS TEXT) LIKE ?",
            "CAST(m.text AS TEXT) LIKE ?",
            "CAST(m.timestamp_utc AS TEXT) LIKE ?",
        ]
        search_sql_fragment = " AND (" + " OR ".join(search_conditions) + ")"
        search_params = [pattern] * len(search_conditions)

    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row

        # Find contacts matching the sender name
        cur = conn.execute(
            "SELECT DISTINCT c.id, c.uin FROM contact c "
            "WHERE (c.nickname = ? OR c.first_name = ? OR c.last_name = ? OR CAST(c.uin AS TEXT) = ?) "
            "AND c.uin IS NOT NULL",
            (sender, sender, sender, sender),
        )
        contact_rows = cur.fetchall()
        contact_ids = [row["id"] for row in contact_rows]
        uins = [row["uin"] for row in contact_rows]

        # Build WHERE clause for sender filter
        sender_where = ""
        sender_params: list[Any] = []
        if contact_ids:
            placeholders = ",".join("?" * len(contact_ids))
            sender_where = f"m.contact_id IN ({placeholders})"
            sender_params = list(contact_ids)
        elif uins:
            placeholders = ",".join("?" * len(uins))
            sender_where = f"m.uin IN ({placeholders})"
            sender_params = list(uins)
        else:
            # No matching contacts, return empty result
            return {
                "columns": ["sender", "direction", "text", "timestamp"],
                "rows": [],
                "page": page,
                "page_size": page_size,
                "total_pages": 1,
                "total_rows": 0,
                "applied_sql": f"-- No messages found for sender: {sender}",
            }

        # Count query
        count_sql = (
            "SELECT COUNT(*) AS cnt FROM message m "
            "LEFT JOIN contact c ON m.contact_id = c.id "
            f"WHERE {sender_where}{search_sql_fragment}"
        )
        cur = conn.execute(count_sql, sender_params + search_params)
        row = cur.fetchone()
        total_rows = int(row["cnt"] if row is not None else 0)

        total_pages = (
            max((total_rows + page_size - 1) // page_size, 1)
            if total_rows
            else 1
        )
        if page > total_pages:
            page = total_pages
            offset = (page - 1) * page_size if total_rows else 0

        # Main query
        query_sql = (
            "SELECT "
            "COALESCE(c.nickname, c.first_name, c.last_name, CAST(m.uin AS TEXT)) AS sender, "
            "m.direction, m.text, m.timestamp_utc AS timestamp "
            "FROM message m "
            "LEFT JOIN contact c ON m.contact_id = c.id "
            f"WHERE {sender_where}{search_sql_fragment}{order_clause} LIMIT ? OFFSET ?"
        )
        params: List[Any] = sender_params + search_params + [page_size, offset]
        cur = conn.execute(query_sql, params)

        # For display SQL
        escaped_sender = sender.replace("'", "''")
        escaped_search = search.replace("'", "''")
        display_pattern = f"%{escaped_search}%"
        search_display = ""
        if search:
            search_conditions_display = [
                f"COALESCE(c.nickname, c.first_name, c.last_name, CAST(m.uin AS TEXT)) LIKE '{display_pattern}'",
                f"CAST(m.direction AS TEXT) LIKE '{display_pattern}'",
                f"CAST(m.text AS TEXT) LIKE '{display_pattern}'",
                f"CAST(m.timestamp_utc AS TEXT) LIKE '{display_pattern}'",
            ]
            search_display = " AND (" + " OR ".join(search_conditions_display) + ")"

        sender_display = ""
        if contact_ids:
            sender_display = f"m.contact_id IN ({', '.join(str(cid) for cid in contact_ids)})"
        elif uins:
            sender_display = f"m.uin IN ({', '.join(str(u) for u in uins)})"

        applied_sql = (
            "SELECT "
            "COALESCE(c.nickname, c.first_name, c.last_name, CAST(m.uin AS TEXT)) AS sender, "
            "m.direction, m.text, m.timestamp_utc AS timestamp "
            "FROM message m "
            "LEFT JOIN contact c ON m.contact_id = c.id "
            f"WHERE {sender_display}{search_display}{order_clause} "
            f"LIMIT {page_size} OFFSET {offset};"
        )

        rows = cur.fetchall()
        columns: List[str] = (
            [col[0] for col in cur.description] if cur.description else []
        )
        data_rows = [[row[col] for col in columns] for row in rows]

    columns, data_rows = _attach_thread_column(columns, data_rows)

    return {
        "columns": columns,
        "rows": data_rows,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "total_rows": total_rows,
        "applied_sql": applied_sql,
    }


@app.route("/query", methods=["POST"])
def query() -> Any:
    data = request.get_json(force=True) or {}
    user_sql = str(data.get("sql", "")).strip()
    sender = str(data.get("sender", "") or "").strip()
    search = str(data.get("search", "") or "").strip()
    page = int(data.get("page", 1) or 1)
    page = max(page, 1)
    page_size = 20

    sort_column_raw = str(data.get("sort_column") or "").strip()
    sort_direction_raw = str(data.get("sort_direction") or "asc").lower()
    sort_direction = "DESC" if sort_direction_raw == "desc" else "ASC"
    sort_column = _sanitize_column_name(sort_column_raw)

    if sender:
        try:
            result = _query_by_sender(
                sender,
                page,
                page_size,
                sort_column,
                sort_direction_raw,
                search=search,
            )
            return jsonify(result)
        except Exception as exc:  # noqa: BLE001
            return jsonify({"error": str(exc)}), 400

    if not user_sql and not search:
        return jsonify({"error": "SQL query is empty and no search term provided."}), 400

    if user_sql and not user_sql.lstrip().lower().startswith("select"):
        return jsonify(
            {"error": "Only SELECT queries are allowed in this explorer."}
        ), 400

    # If no explicit SQL, search across message table with contact join
    if not user_sql:
        user_sql = (
            "SELECT "
            "COALESCE(c.nickname, c.first_name, c.last_name, CAST(m.uin AS TEXT)) AS sender, "
            "m.direction, m.text, m.timestamp_utc AS timestamp "
            "FROM message m "
            "LEFT JOIN contact c ON m.contact_id = c.id"
        )

    base_sql = user_sql.rstrip().rstrip(";")

    try:
        offset = (page - 1) * page_size
        with sqlite3.connect(DB_PATH) as conn:
            conn.row_factory = sqlite3.Row

            # Discover columns from the subquery
            preview_sql = f"SELECT * FROM ({base_sql}) AS sub LIMIT 0"
            cur = conn.execute(preview_sql)
            cols = [col[0] for col in cur.description] if cur.description else []

            search_clause = ""
            search_params: list[Any] = []
            if search and cols:
                pattern = f"%{search}%"
                search_conditions = [
                    f'CAST("{col}" AS TEXT) LIKE ?' for col in cols
                ]
                search_clause = " WHERE " + " OR ".join(search_conditions)
                search_params = [pattern] * len(cols)

            # Count with search
            count_sql = (
                f"SELECT COUNT(*) AS cnt FROM ({base_sql}) AS sub{search_clause}"
            )
            cur = conn.execute(count_sql, search_params)
            row = cur.fetchone()
            total_rows = int(row["cnt"] if row is not None else 0)

            total_pages = (
                max((total_rows + page_size - 1) // page_size, 1)
                if total_rows
                else 1
            )
            if page > total_pages:
                page = total_pages
                offset = (page - 1) * page_size if total_rows else 0

            order_clause = ""
            if sort_column:
                order_clause = f' ORDER BY "{sort_column}" {sort_direction}'

            query_sql = (
                f"SELECT * FROM ({base_sql}) AS sub{search_clause}"
                f"{order_clause} LIMIT ? OFFSET ?"
            )
            params: list[Any] = search_params + [page_size, offset]
            cur = conn.execute(query_sql, params)
            rows = cur.fetchall()
            columns: List[str] = (
                [col[0] for col in cur.description]
                if cur.description
                else []
            )
            data_rows = [[row[col] for col in columns] for row in rows]

            # Build applied_sql for display
            escaped_search = search.replace("'", "''")
            applied = "SELECT * FROM (\n" + base_sql + "\n) AS sub"
            if search and cols:
                display_pattern = f"%{escaped_search}%"
                search_display = " OR ".join(
                    [
                        f'CAST("{col}" AS TEXT) LIKE \'{display_pattern}\''
                        for col in cols
                    ]
                )
                applied += "\nWHERE " + search_display
            if order_clause:
                applied += order_clause
            applied += f"\nLIMIT {page_size} OFFSET {offset};"

        columns, data_rows = _attach_thread_column(columns, data_rows)

        return jsonify(
            {
                "columns": columns,
                "rows": data_rows,
                "page": page,
                "page_size": page_size,
                "total_pages": total_pages,
                "total_rows": total_rows,
                "applied_sql": applied,
            }
        )
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 400


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8300, debug=False)
