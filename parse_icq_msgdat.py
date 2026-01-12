#!/usr/bin/env python3
"""
Parser for compact ICQ message log files (msg.dat-style).

This handles a flat sequence of records of the form:

  uint16  a          # always 0x00A2 in this file
  uint16  msg_type   # 1 = normal message, 9 = system message, etc.
  uint32  uin        # ICQ number
  uint16  msg_len    # length of message bytes (including NUL terminator)
  char    msg[msg_len]
  int32   field0     # status-like field
  int32   field1     # 0 = received, 1 = sent
  uint16  unknown_b  # appears to mirror 'a' (0x00A2)
  uint32  timestamp  # Unix timestamp (UTC)
  uint32  f2         # unknown
  uint32  f3         # unknown
  uint8   last       # trailing byte (unknown small code)

Each record is:

  record_length = 10 + msg_len + 23

The script emits one JSON object per line (JSONL) with fields compatible
with the existing ICQ SQLite importer you are using:

  offset, length, entry_type, dat_entry_no, separator,
  filing_flags, subtype, uin, text,
  status, sent_or_received, separator2,
  timestamp_raw, timestamp_utc,
  direction, format
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import struct
from pathlib import Path
from typing import Generator, Optional


@dataclasses.dataclass
class MsgDatRecord:
    """Represents a single record from a msg.dat-style ICQ log.

    Attributes:
        offset: Byte offset in the file where this record begins.
        length: Total record length in bytes.
        a: Header field, observed as 0x00A2.
        msg_type: Message type code (mapped to entry_type).
        uin: ICQ number associated with this message.
        msg_len: Length of the raw message bytes including NUL.
        text: Decoded message text, with trailing NUL removed.
        field0: Status-like 32-bit field from the trailer.
        field1: Sent/received flag (0 = received, 1 = sent).
        unknown_b: Trailer 16-bit value, observed mirroring `a`.
        timestamp_raw: Raw Unix timestamp in seconds.
        timestamp_utc: ISO-8601 representation of timestamp_raw in UTC, or None.
        f2: Unknown 32-bit trailer field.
        f3: Unknown 32-bit trailer field.
        last: Final trailer byte (unknown small code).
    """

    offset: int
    length: int
    a: int
    msg_type: int
    uin: int
    msg_len: int
    text: str
    field0: int
    field1: int
    unknown_b: int
    timestamp_raw: int
    timestamp_utc: Optional[str]
    f2: int
    f3: int
    last: int


def _safe_utc_from_timestamp(ts: int) -> Optional[str]:
    """Convert a Unix timestamp to ISO-8601 UTC, or None if implausible.

    Args:
        ts: Unix timestamp in seconds.

    Returns:
        ISO-8601 UTC string with 'Z' suffix, or None if ts appears invalid.
    """
    # Accept plausible 1990–2030 range as a sanity check.
    if ts < 600_000_000 or ts > 1_900_000_000:
        return None
    try:
        return dt.datetime.utcfromtimestamp(ts).isoformat() + "Z"
    except (OverflowError, OSError, ValueError):
        return None


def iter_msgdat_records(data: bytes) -> Generator[MsgDatRecord, None, None]:
    """Iterate over all message records in a msg.dat-style ICQ file.

    The function assumes a tightly-packed sequence of records where each record
    has a 10-byte header, `msg_len` bytes of text, and a 23-byte trailer.

    Args:
        data: Full contents of the msg.dat-style file as bytes.

    Yields:
        Parsed MsgDatRecord instances.
    """
    pos = 0
    total = len(data)

    while pos + 10 <= total:
        # Read header fields.
        a, msg_type, uin, msg_len = struct.unpack_from("<HHIH", data, pos)

        # Basic sanity checks.
        if msg_len == 0:
            break
        record_length = 10 + msg_len + 23
        if pos + record_length > total:
            break

        text_bytes = data[pos + 0x0A : pos + 0x0A + msg_len]
        text = text_bytes.decode("latin1", errors="replace").rstrip("\x00")

        trailer_off = pos + 0x0A + msg_len

        field0 = struct.unpack_from("<i", data, trailer_off)[0]
        field1 = struct.unpack_from("<i", data, trailer_off + 4)[0]
        unknown_b = struct.unpack_from("<H", data, trailer_off + 8)[0]
        timestamp_raw = struct.unpack_from("<I", data, trailer_off + 10)[0]
        f2 = struct.unpack_from("<I", data, trailer_off + 14)[0]
        f3 = struct.unpack_from("<I", data, trailer_off + 18)[0]
        last = data[trailer_off + 22]

        rec = MsgDatRecord(
            offset=pos,
            length=record_length,
            a=a,
            msg_type=msg_type,
            uin=uin,
            msg_len=msg_len,
            text=text,
            field0=field0,
            field1=field1,
            unknown_b=unknown_b,
            timestamp_raw=timestamp_raw,
            timestamp_utc=_safe_utc_from_timestamp(timestamp_raw),
            f2=f2,
            f3=f3,
            last=last,
        )
        yield rec

        pos += record_length


def record_to_json(rec: MsgDatRecord) -> dict:
    """Convert a MsgDatRecord into a JSON-serializable dict.

    The keys are shaped to be compatible with the existing SQLite importer
    you already have (entry_type, status, sent_or_received, etc.).

    Args:
        rec: Parsed MsgDatRecord.

    Returns:
        A dict representing this record as a message row.
    """
    # Map field1 to our standard sent/received semantics:
    #   0 = received (incoming), 1 = sent (outgoing).
    sent_or_received = rec.field1
    direction = "incoming" if sent_or_received == 0 else "outgoing"

    return {
        "offset": rec.offset,
        "length": rec.length,
        # Map header/msg_type into the importer’s field names.
        "entry_type": rec.msg_type,
        "dat_entry_no": None,
        "separator": None,
        "filing_flags": None,
        "subtype": None,
        "uin": rec.uin,
        "text": rec.text,
        # Trailer fields mapped into status / sent_or_received.
        "status": rec.field0,
        "sent_or_received": sent_or_received,
        "separator2": rec.unknown_b,
        "timestamp_raw": rec.timestamp_raw,
        "timestamp_utc": rec.timestamp_utc,
        # Derived direction & format for compatibility.
        "direction": direction,
        "format": "short",
    }


def main() -> None:
    """CLI entry point for parsing a msg.dat-style ICQ file."""
    parser = argparse.ArgumentParser(
        description="Parse msg.dat-style ICQ message logs into JSONL."
    )
    parser.add_argument("path", type=Path, help="Path to msg.dat-style ICQ file")
    args = parser.parse_args()

    data = args.path.read_bytes()
    for rec in iter_msgdat_records(data):
        obj = record_to_json(rec)
        print(json.dumps(obj, ensure_ascii=False))


if __name__ == "__main__":
    main()
