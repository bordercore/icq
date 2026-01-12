#!/usr/bin/env python3
"""
Import ICQ .dat–derived JSONL data into a normalized SQLite schema.

This script expects:
  * A contacts JSONL file produced by the ICQ DAT parser
    (each line is a JSON object with fields like "uin", "nickname", etc.).
  * A messages JSONL file produced by the ICQ DAT parser
    (each line is a JSON object with fields like "uin", "text", "direction",
    "format", "timestamp_raw", "timestamp_utc", etc.).

It creates (if necessary) and populates:
  * contact(id, uin, nickname, first_name, last_name, primary_email, status,
            group_id, where_filed, dat_entry_no, separator,
            offset, length, raw_properties_json)
  * message(id, contact_id, uin, text, direction, format, timestamp_utc,
            timestamp_raw, entry_type, dat_entry_no, separator,
            filing_flags, subtype, status, sent_or_received,
            separator2, offset, length)

Messages are linked to contacts by UIN via contact_id. If no contact exists
for a message's UIN, contact_id is left NULL but the UIN is still stored.

Contacts are upserted by UIN. Messages are deduplicated using a UNIQUE
constraint on (dat_entry_no, offset), so re-importing the same JSONL does not
create duplicates.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create the contact and message tables (and indexes) if they do not exist.

    Args:
        conn: Open SQLite connection.
    """
    conn.execute("PRAGMA foreign_keys = ON;")

    # Contacts
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS contact (
            id INTEGER PRIMARY KEY,
            uin INTEGER UNIQUE NOT NULL,
            nickname TEXT,
            first_name TEXT,
            last_name TEXT,
            primary_email TEXT,
            status INTEGER,
            group_id INTEGER,
            where_filed INTEGER,
            dat_entry_no INTEGER,
            separator INTEGER,
            offset INTEGER,
            length INTEGER,
            raw_properties_json TEXT
        );
        """
    )

    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_contact_uin
            ON contact(uin);
        """
    )

    # Messages
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS message (
            id INTEGER PRIMARY KEY,
            contact_id INTEGER REFERENCES contact(id) ON DELETE SET NULL,
            uin INTEGER,
            text TEXT,
            direction TEXT CHECK (direction IN ('incoming', 'outgoing')),
            format TEXT CHECK (format IN ('short', 'long')),
            timestamp_utc TEXT,
            timestamp_raw INTEGER,
            entry_type INTEGER,
            dat_entry_no INTEGER,
            separator INTEGER,
            filing_flags INTEGER,
            subtype INTEGER,
            status INTEGER,
            sent_or_received INTEGER,
            separator2 INTEGER,
            offset INTEGER,
            length INTEGER,
            UNIQUE(dat_entry_no, offset)
        );
        """
    )

    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_message_uin
            ON message(uin);
        """
    )

    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_message_timestamp
            ON message(timestamp_raw);
        """
    )

    conn.commit()


def load_jsonl(path: Path) -> Iterable[Dict[str, Any]]:
    """Yield JSON objects from a JSON Lines file.

    Args:
        path: Path to a JSONL file.

    Yields:
        Parsed JSON objects, one per line.
    """
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            yield json.loads(line)


def upsert_contact(conn: sqlite3.Connection, obj: Dict[str, Any]) -> None:
    """Insert or update a contact row from a parsed JSON object.

    Contacts are deduplicated by UIN; if a row with the same UIN already
    exists, the record is updated with the new values.

    Args:
        conn: Open SQLite connection.
        obj: Parsed JSON object representing a contact.
    """
    uin = obj.get("uin")
    if uin is None:
        # Ignore contacts without UIN; they cannot be linked.
        return

    raw_properties = obj.get("raw_properties", {})
    raw_properties_json = json.dumps(raw_properties, ensure_ascii=False)

    conn.execute(
        """
        INSERT INTO contact (
            uin,
            nickname,
            first_name,
            last_name,
            primary_email,
            status,
            group_id,
            where_filed,
            dat_entry_no,
            separator,
            offset,
            length,
            raw_properties_json
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(uin) DO UPDATE SET
            nickname = excluded.nickname,
            first_name = excluded.first_name,
            last_name = excluded.last_name,
            primary_email = excluded.primary_email,
            status = excluded.status,
            group_id = excluded.group_id,
            where_filed = excluded.where_filed,
            dat_entry_no = excluded.dat_entry_no,
            separator = excluded.separator,
            offset = excluded.offset,
            length = excluded.length,
            raw_properties_json = excluded.raw_properties_json;
        """,
        (
            uin,
            obj.get("nickname"),
            obj.get("first_name"),
            obj.get("last_name"),
            obj.get("primary_email"),
            obj.get("status"),
            obj.get("group_id"),
            obj.get("where_filed"),
            obj.get("dat_entry_no"),
            obj.get("separator"),
            obj.get("offset"),
            obj.get("length"),
            raw_properties_json,
        ),
    )


def get_contact_id_by_uin(conn: sqlite3.Connection, uin: Optional[int]) -> Optional[int]:
    """Look up the contact.id for a given UIN.

    Args:
        conn: Open SQLite connection.
        uin: ICQ UIN, or None.

    Returns:
        The contact.id if found, otherwise None.
    """
    if uin is None:
        return None
    cur = conn.execute("SELECT id FROM contact WHERE uin = ?;", (uin,))
    row = cur.fetchone()
    return row[0] if row else None


def insert_message(conn: sqlite3.Connection, obj: Dict[str, Any]) -> None:
    """Insert a message row from a parsed JSON object.

    Messages are deduplicated using the UNIQUE(dat_entry_no, offset) constraint.
    Any conflict (same dat_entry_no and offset) is silently ignored.

    Args:
        conn: Open SQLite connection.
        obj: Parsed JSON object representing a message.
    """
    uin = obj.get("uin")
    contact_id = get_contact_id_by_uin(conn, uin)

    conn.execute(
        """
        INSERT INTO message (
            contact_id,
            uin,
            text,
            direction,
            format,
            timestamp_utc,
            timestamp_raw,
            entry_type,
            dat_entry_no,
            separator,
            filing_flags,
            subtype,
            status,
            sent_or_received,
            separator2,
            offset,
            length
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(dat_entry_no, offset) DO NOTHING;
        """,
        (
            contact_id,
            uin,
            obj.get("text"),
            obj.get("direction"),
            obj.get("format"),
            obj.get("timestamp_utc"),
            obj.get("timestamp_raw"),
            obj.get("entry_type"),
            obj.get("dat_entry_no"),
            obj.get("separator"),
            obj.get("filing_flags"),
            obj.get("subtype"),
            obj.get("status"),
            obj.get("sent_or_received"),
            obj.get("separator2"),
            obj.get("offset"),
            obj.get("length"),
        ),
    )


def import_contacts(conn: sqlite3.Connection, contacts_path: Path) -> None:
    """Import all contacts from a JSONL file into the database.

    Args:
        conn: Open SQLite connection.
        contacts_path: Path to contacts JSONL.
    """
    for obj in load_jsonl(contacts_path):
        upsert_contact(conn, obj)
    conn.commit()


def import_messages(conn: sqlite3.Connection, messages_path: Path) -> None:
    """Import all messages from a JSONL file into the database.

    Args:
        conn: Open SQLite connection.
        messages_path: Path to messages JSONL.
    """
    for obj in load_jsonl(messages_path):
        insert_message(conn, obj)
    conn.commit()


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments.

    Returns:
        Populated argparse namespace.
    """
    parser = argparse.ArgumentParser(
        description="Import ICQ contacts and messages JSONL into a SQLite database."
    )
    parser.add_argument(
        "--db",
        type=Path,
        required=True,
        help="Path to SQLite database file (will be created if missing).",
    )
    parser.add_argument(
        "--contacts",
        type=Path,
        required=False,
        help="Path to contacts JSONL file.",
    )
    parser.add_argument(
        "--messages",
        type=Path,
        required=False,
        help="Path to messages JSONL file.",
    )
    return parser.parse_args()


def main() -> None:
    """Main entry point."""
    args = parse_args()

    if not args.contacts and not args.messages:
        raise SystemExit("You must specify at least one of --contacts or --messages.")

    conn = sqlite3.connect(args.db)
    try:
        ensure_schema(conn)

        if args.contacts:
            import_contacts(conn, args.contacts)

        if args.messages:
            import_messages(conn, args.messages)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
