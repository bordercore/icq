#!/usr/bin/env python3
"""
Import custom ICQ-style text logs into the existing SQLite ICQ archive.

Supported header formats (per file, consistent within a file):

  1) Date-first:
       11/18/9 4:13 PM  Username it's not too bad, it's the right amount of time.
                          anything more ...
       ^date  ^time     ^sender  ^----------- first_text --------------------^

  2) Sender-first:
       Username 11/18/9 4:13 PM it's not too bad, it's the right amount of time.
       ^sender ^date   ^time   ^----------- first_text --------------------^

For both formats:
  * First line of a message:
      - Timestamp: "MM/DD/YY H:MM AM/PM"
      - Sender: single token (no spaces)
      - Text: everything after sender and whitespace
  * Following lines up to the next header line belong to the same message.

Body text is "unwrapped":
  * Lines are grouped into paragraphs separated by one or more blank lines.
  * Within each paragraph:
      - lines are stripped and joined with a single space.
  * Paragraphs are joined with a single newline ('\\n').

Behavior:
  * Mandatory --contact-name: looked up in 'contact.nickname'
      - Error if not found or UIN is NULL.
      - contact_id from that row is used for all inserted messages.
      - uin from that row is used for message.uin.
  * Direction / sent_or_received:
      - If sender == --my-username:  direction = "outgoing", sent_or_received = 0
      - Else:                        direction = "incoming", sent_or_received = 1
  * format = "export"
  * Timestamp:
      - Parse "MM/DD/YY H:MM AM/PM"
      - Year 00-69 => 2000-2069, 70-99 => 1970-1999
      - Assume Eastern Standard Time (UTC-5, no DST)
      - Convert to UTC:
          * timestamp_utc: "YYYY-MM-DDTHH:MM:00Z"
          * timestamp_raw: Unix epoch seconds
  * All other message columns are NULL.

Dry run:
  * -n / --dry-run parses and prints what would be inserted without touching the DB.
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import sqlite3
import sys
from typing import Iterable, List, Optional, Tuple

# Case 1: date first
#   11/18/9 4:13 PM  Username it's not too bad...
#   |date| | time  |  |sender| |------ first_text ------|
HEADER_DATE_FIRST_RE = re.compile(
    r"^(\d{1,2}/\d{1,2}/\d{1,2})\s+(\d{1,2}:\d{2}\s*[AP]M)\s+(\S+)\s*(.*)$"
)

# Case 2: sender first
#   Username 11/18/9 4:13 PM it's not too bad...
#   |sender| |date| | time  | |------ first_text ------|
HEADER_SENDER_FIRST_RE = re.compile(
    r"^(\S+)\s+(\d{1,2}/\d{1,2}/\d{1,2})\s+(\d{1,2}:\d{2}\s*[AP]M)\s*(.*)$"
)


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description=(
            "Import ICQ-style text logs from STDIN into the existing "
            "SQLite ICQ archive."
        )
    )
    parser.add_argument(
        "--db",
        required=True,
        help="Path to the SQLite database (e.g. icq_archive.sqlite).",
    )
    parser.add_argument(
        "--contact-name",
        type=str,
        required=True,
        help="Nickname of the contact in the 'contact' table.",
    )
    parser.add_argument(
        "--my-username",
        type=str,
        required=True,
        help="Your username/nickname in the log file. Messages from this sender will be marked as outgoing.",
    )
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="Parse and show what would be inserted without modifying the database.",
    )
    return parser.parse_args()


def parse_year_two_digits(year_two_digits: int) -> int:
    """Convert a 2-digit year to a 4-digit year.

    Year mapping:
        00-69 => 2000-2069
        70-99 => 1970-1999
    """
    if 0 <= year_two_digits <= 69:
        return 2000 + year_two_digits
    return 1900 + year_two_digits


def parse_timestamp(date_str: str, time_str: str) -> Tuple[int, str]:
    """Parse a timestamp string into Unix time and UTC ISO-8601.

    Input:
        date_str: "MM/DD/YY"
        time_str: "H:MM AM/PM"

    Assumptions:
        * Timezone: Eastern Standard Time (UTC-5, no DST).
        * Seconds = 00.

    Returns:
        (timestamp_raw, timestamp_utc)
    """
    month_str, day_str, year_str = date_str.split("/")
    month = int(month_str)
    day = int(day_str)
    year_two = int(year_str)
    year = parse_year_two_digits(year_two)

    time_str = time_str.strip().upper()

    naive = dt.datetime.strptime(
        f"{year:04d}-{month:02d}-{day:02d} {time_str}",
        "%Y-%m-%d %I:%M %p",
    )
    est = dt.timezone(dt.timedelta(hours=-5))
    local_dt = naive.replace(tzinfo=est)
    utc_dt = local_dt.astimezone(dt.timezone.utc).replace(second=0, microsecond=0)

    timestamp_raw = int(utc_dt.timestamp())
    timestamp_utc = utc_dt.isoformat().replace("+00:00", "Z")
    return timestamp_raw, timestamp_utc


def load_lines_from_stdin() -> List[str]:
    """Load all lines from stdin (without trailing newlines)."""
    return [line.rstrip("\n") for line in sys.stdin]


def iter_messages_from_log(
    lines: List[str],
) -> Iterable[Tuple[str, str, str, List[str]]]:
    """Iterate over messages parsed from the log lines.

    Each message is represented as a tuple:
        (date_str, time_str, sender, text_lines)

    Header formats:
        date-first:
            (date, time, sender, first_text)
        sender-first:
            (sender, date, time, first_text)

    Detection:
        * The script detects which format is in use based on the first
          header line it encounters, and uses that for the rest of the file.
    """
    current_date: Optional[str] = None
    current_time: Optional[str] = None
    current_sender: Optional[str] = None
    current_text_lines: List[str] = []

    header_mode: Optional[str] = None  # "date_first" or "sender_first"

    def flush_current() -> Optional[Tuple[str, str, str, List[str]]]:
        if current_date is None or current_time is None or current_sender is None:
            return None
        return (current_date, current_time, current_sender, current_text_lines.copy())

    for line in lines:
        m = None

        if header_mode is None:
            # We haven't yet decided which header format this file uses.
            m1 = HEADER_DATE_FIRST_RE.match(line)
            m2 = HEADER_SENDER_FIRST_RE.match(line)

            if m1:
                header_mode = "date_first"
                m = m1
            elif m2:
                header_mode = "sender_first"
                m = m2
        else:
            if header_mode == "date_first":
                m = HEADER_DATE_FIRST_RE.match(line)
            else:
                m = HEADER_SENDER_FIRST_RE.match(line)

        if m:
            flushed = flush_current()
            if flushed is not None:
                yield flushed

            if header_mode == "date_first":
                date_str, time_str, sender_raw, first_text = m.groups()
            else:  # sender_first
                sender_raw, date_str, time_str, first_text = m.groups()

            sender = sender_raw.strip().rstrip(":")

            current_date = date_str
            current_time = time_str
            current_sender = sender
            current_text_lines = []

            if first_text:
                current_text_lines.append(first_text)
        else:
            # Continuation of current message text.
            if current_date is not None:
                current_text_lines.append(line)

    # Flush the last message at EOF.
    last = flush_current()
    if last is not None:
        yield last


def get_contact_by_name(
    conn: sqlite3.Connection,
    contact_name: str,
) -> Tuple[int, int]:
    """Look up a contact by nickname in the 'contact' table.

    Returns:
        (contact_id, uin)

    Raises:
        RuntimeError: If no contact or no UIN.
    """
    cur = conn.execute(
        "SELECT id, uin FROM contact WHERE nickname = ?;",
        (contact_name,),
    )
    row = cur.fetchone()
    if not row:
        raise RuntimeError(
            f"Contact with nickname '{contact_name}' not found in contact table."
        )
    contact_id, uin = row
    if uin is None:
        raise RuntimeError(
            f"Contact '{contact_name}' has NULL UIN; cannot import messages."
        )
    return int(contact_id), int(uin)


def compute_direction_and_flag(sender: str, my_username: str) -> Tuple[str, int]:
    """Compute direction and sent_or_received flag from sender name.

    Args:
        sender: The sender name from the log file.
        my_username: The username that identifies messages sent by the user.

    Returns:
        (direction, sent_or_received) tuple where:
        - direction is "outgoing" if sender matches my_username, else "incoming"
        - sent_or_received is 0 for outgoing, 1 for incoming
    """
    if sender == my_username:
        return "outgoing", 0
    return "incoming", 1


def reflow_text_lines(text_lines: List[str]) -> str:
    """Unwrap wrapped lines into paragraphs with a single newline between paragraphs.

    Behavior:
        * Strip leading/trailing whitespace on each line.
        * Treat one or more blank lines as a paragraph separator.
        * Within a paragraph, join lines with a single space.
        * Join paragraphs with a single '\\n'.

    Example input lines:

        "it's not too bad, it's the right amount of time.",
        "        anything more and yes, you're right, i would be bored.",
        "",
        "        i downloaded the new star wars trailer today.  it's",
        "        awesome.  this movie is gonna rule.  i can't believe i",
        "        have to wait until may!"

    ->

        "it's not too bad, it's the right amount of time. anything more and yes, you're right, i would be bored.\n"
        "i downloaded the new star wars trailer today. it's awesome. this movie is gonna rule. i can't believe i have to wait until may!"
    """
    paragraphs: List[List[str]] = []
    current: List[str] = []

    for raw in text_lines:
        line = raw.strip()
        if line == "":
            if current:
                paragraphs.append(current)
                current = []
        else:
            current.append(line)

    if current:
        paragraphs.append(current)

    para_texts = [" ".join(p) for p in paragraphs]
    return "\n".join(para_texts)


def insert_message(
    conn: sqlite3.Connection,
    contact_id: int,
    uin: int,
    sender: str,
    timestamp_raw: int,
    timestamp_utc: str,
    text: str,
    my_username: str,
) -> None:
    """Insert a single message row into the 'message' table."""
    direction, sent_or_received = compute_direction_and_flag(sender, my_username)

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
            sent_or_received
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?);
        """,
        (
            contact_id,
            uin,
            text,
            direction,
            "export",
            timestamp_utc,
            timestamp_raw,
            sent_or_received,
        ),
    )


def main() -> None:
    """Main entry point for the custom log importer (stdin)."""
    args = parse_args()

    conn = sqlite3.connect(args.db)
    conn.execute("PRAGMA foreign_keys = ON;")

    try:
        contact_id, uin = get_contact_by_name(conn, args.contact_name)

        lines = load_lines_from_stdin()
        messages = list(iter_messages_from_log(lines))

        if not messages:
            raise RuntimeError("No messages found in the log input from stdin.")

        for date_str, time_str, sender, text_lines in messages:
            timestamp_raw, timestamp_utc = parse_timestamp(date_str, time_str)
            text = reflow_text_lines(text_lines)
            direction, sent_or_received = compute_direction_and_flag(sender, args.my_username)

            if args.dry_run:
                print(
                    "DRY RUN: would insert message:",
                    f"contact_id={contact_id}, uin={uin}, sender={sender!r},",
                    f"direction={direction}, sent_or_received={sent_or_received},",
                    f"timestamp_utc={timestamp_utc}, timestamp_raw={timestamp_raw},",
                    f"text={text!r}",
                )
            else:
                insert_message(
                    conn=conn,
                    contact_id=contact_id,
                    uin=uin,
                    sender=sender,
                    timestamp_raw=timestamp_raw,
                    timestamp_utc=timestamp_utc,
                    text=text,
                    my_username=args.my_username,
                )

        if not args.dry_run:
            conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    main()
