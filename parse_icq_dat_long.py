#!/usr/bin/env python3
"""
ICQ .dat spelunker with long-message support.

Parses:
  * Contact entries (ICQ 99a–2002a "USER" records).
  * Short messages (classic E0 23 A3 DB ... signature).
  * Long messages (50 3B C1 5C ... signature), including ANSI, rich text,
    and UTF-8 variants when present.

Outputs JSON Lines (one object per line) for easy downstream ingestion.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import struct
from typing import Any, Dict, Iterable, Optional, Tuple

CONTACT_SIGNATURE = bytes.fromhex("E5 23 A3 DB DF B8 D1 11 8A 65 00 60 08 71 A3 91")
SHORT_MSG_SIGNATURE = bytes.fromhex("E0 23 A3 DB DF B8 D1 11 8A 65 00 60 08 71 A3 91")
LONG_MSG_SIGNATURE = bytes.fromhex("50 3B C1 5C 5C 95 D3 11 8D D7 00 10 4B 06 46 2E")
URL_ALT_SIGNATURE = bytes.fromhex("A0 C0 0C 2F 5C 95 D3 11 8D D7 00 10 4B 06 46 2E")


@dataclasses.dataclass
class ContactEntry:
    """Represents a parsed ICQ contact entry."""

    offset: int
    length: int
    where_filed: int
    dat_entry_no: int
    separator: int
    status: int
    group_id: int
    properties: Dict[str, Any]


@dataclasses.dataclass
class MessageEntry:
    """Represents a parsed ICQ message entry (short or long)."""

    offset: int
    length: int
    entry_type: int
    dat_entry_no: int
    separator: int
    filing_flags: int
    subtype: int
    uin: int
    text: str
    status: int
    sent_or_received: int
    separator2: int
    timestamp_raw: int
    timestamp_utc: Optional[str]
    direction: str  # "incoming" or "outgoing"
    format: str  # "short" or "long"


def read_le_uint32(buf: bytes, offset: int) -> int:
    """Read a 32-bit little-endian unsigned integer from the buffer."""
    return struct.unpack_from("<L", buf, offset)[0]


def read_le_int32(buf: bytes, offset: int) -> int:
    """Read a 32-bit little-endian signed integer from the buffer."""
    return struct.unpack_from("<l", buf, offset)[0]


def find_all(data: bytes, needle: bytes) -> Iterable[int]:
    """Yield all offsets where `needle` occurs in `data`."""
    start = 0
    nlen = len(needle)
    while True:
        idx = data.find(needle, start)
        if idx == -1:
            break
        yield idx
        start = idx + 1


def parse_property_block(buf: bytes, offset: int) -> Tuple[Dict[str, Any], int]:
    """Parse a single property block starting at `offset`.

    Property block layout (ICQ 2000/2002 style):

    0x00  WORD  separator
    0x02  LONG  number of properties
    0x06  ...   property list
    """
    if offset + 6 > len(buf):
        return {}, offset

    num_props = struct.unpack_from("<L", buf, offset + 2)[0]

    props: Dict[str, Any] = {}
    pos = offset + 6

    for _ in range(num_props):
        if pos + 2 > len(buf):
            break

        name_len = struct.unpack_from("<H", buf, pos)[0]
        pos += 2
        if pos + name_len > len(buf):
            break

        name_bytes = buf[pos : pos + name_len]
        pos += name_len
        name = name_bytes.decode("latin1", errors="replace").rstrip("\x00")

        if pos >= len(buf):
            break

        ptype = buf[pos]
        pos += 1

        value: Any

        if ptype == 0x64:  # CHAR
            if pos + 1 > len(buf):
                break
            value = buf[pos : pos + 1].decode("latin1", errors="replace")
            pos += 1

        elif ptype == 0x65:  # BYTE
            if pos + 1 > len(buf):
                break
            value = buf[pos]
            pos += 1

        elif ptype == 0x66:  # WORD
            if pos + 2 > len(buf):
                break
            value = struct.unpack_from("<H", buf, pos)[0]
            pos += 2

        elif ptype in (0x67, 0x68, 0x69):  # 32-bit integer-ish
            if pos + 4 > len(buf):
                break
            value = struct.unpack_from("<L", buf, pos)[0]
            pos += 4

        elif ptype == 0x6B:  # ASCIIZ with WORD length
            if pos + 2 > len(buf):
                break
            slen = struct.unpack_from("<H", buf, pos)[0]
            pos += 2
            if pos + slen > len(buf):
                break
            sbytes = buf[pos : pos + slen]
            pos += slen
            value = sbytes.decode("latin1", errors="replace").rstrip("\x00")

        elif ptype == 0x6F:  # BYTE array with DWORD length
            if pos + 4 > len(buf):
                break
            dlen = struct.unpack_from("<L", buf, pos)[0]
            pos += 4
            if pos + dlen > len(buf):
                break
            value = buf[pos : pos + dlen]
            pos += dlen

        else:
            # Unknown / unsupported; stop to avoid misalignment.
            break

        if name:
            props[name] = value

    return props, pos


def iter_contacts(data: bytes) -> Iterable[ContactEntry]:
    """Yield all contact entries found in the ICQ .dat file."""
    for sig_off in find_all(data, CONTACT_SIGNATURE):
        start = sig_off - 0x0C
        if start < 0:
            continue

        try:
            length = read_le_uint32(data, start)
            where_filed = read_le_uint32(data, start + 4)
            dat_entry_no = read_le_uint32(data, start + 8)
        except struct.error:
            continue

        if length <= 0 or start + length > len(data):
            continue

        separator = struct.unpack_from("<H", data, sig_off + 0x10)[0]
        label = read_le_uint32(data, sig_off + 0x12)
        if label != 0x55534552:  # 'USER'
            continue

        status = read_le_uint32(data, sig_off + 0x16)
        group_id = read_le_uint32(data, sig_off + 0x1A)

        blob = data[start : start + length]
        props: Dict[str, Any] = {}

        # Matches 2000/2002-style "My Details"/contact blocks.
        if length >= 0x36 + 6:
            try:
                num_blocks = read_le_uint32(blob, 0x32)
                pos = 0x36
                for _ in range(num_blocks):
                    block_props, pos = parse_property_block(blob, pos)
                    props.update(block_props)
            except struct.error:
                pass

        yield ContactEntry(
            offset=start,
            length=length,
            where_filed=where_filed,
            dat_entry_no=dat_entry_no,
            separator=separator,
            status=status,
            group_id=group_id,
            properties=props,
        )


def safe_utc_from_timestamp(ts: int) -> Optional[str]:
    """Convert a Unix timestamp to ISO UTC string, or None if it looks bogus."""
    if ts < 600_000_000 or ts > 1_600_000_000:
        return None
    try:
        return dt.datetime.utcfromtimestamp(ts).isoformat() + "Z"
    except (OverflowError, OSError, ValueError):
        return None


def _decode_direction(filing_flags: int, sent_or_received: int) -> str:
    """
    Decide direction based on filing_flags and sent_or_received.

    filing_flags bit 0:
      0 = outgoing
      1 = incoming

    sent_or_received:
      0 = received (incoming)
      1 = sent (outgoing)
    """
    incoming_flag = bool(filing_flags & 0x1)
    sr_incoming = sent_or_received == 0

    if incoming_flag == sr_incoming:
        return "incoming" if incoming_flag else "outgoing"

    # If they ever disagree, favour explicit sent_or_received.
    return "incoming" if sr_incoming else "outgoing"


def iter_short_messages(data: bytes) -> Iterable[MessageEntry]:
    """Yield all short message (and URL-with-short-signature) entries."""
    for sig_off in find_all(data, SHORT_MSG_SIGNATURE):
        start = sig_off - 0x0C
        if start < 0:
            continue

        try:
            length = read_le_uint32(data, start)
            entry_type = read_le_uint32(data, start + 4)
            dat_entry_no = read_le_uint32(data, start + 8)
        except struct.error:
            continue

        if length <= 0 or length > 4096:
            continue
        if start + length > len(data):
            continue

        try:
            separator = struct.unpack_from("<H", data, sig_off + 0x10)[0]
            filing_flags = read_le_uint32(data, sig_off + 0x12)
            subtype = struct.unpack_from("<H", data, sig_off + 0x16)[0]
            uin = read_le_uint32(data, sig_off + 0x18)
            msg_len = struct.unpack_from("<H", data, sig_off + 0x1C)[0]
        except struct.error:
            continue

        text_start = sig_off + 0x1E
        text_end = text_start + msg_len
        if text_end > len(data):
            continue

        text_bytes = data[text_start:text_end]
        text = text_bytes.rstrip(b"\x00").decode("latin1", errors="replace")

        meta_start = text_end
        if meta_start + 4 * 2 + 2 + 4 > len(data):
            continue

        status = read_le_int32(data, meta_start + 0)
        sent_or_received = read_le_int32(data, meta_start + 4)
        separator2 = struct.unpack_from("<H", data, meta_start + 8)[0]
        timestamp_raw = read_le_uint32(data, meta_start + 10)
        timestamp_utc = safe_utc_from_timestamp(timestamp_raw)

        direction = _decode_direction(filing_flags, sent_or_received)

        yield MessageEntry(
            offset=start,
            length=length,
            entry_type=entry_type,
            dat_entry_no=dat_entry_no,
            separator=separator,
            filing_flags=filing_flags,
            subtype=subtype,
            uin=uin,
            text=text,
            status=status,
            sent_or_received=sent_or_received,
            separator2=separator2,
            timestamp_raw=timestamp_raw,
            timestamp_utc=timestamp_utc,
            direction=direction,
            format="short",
        )


def iter_long_messages(data: bytes) -> Iterable[MessageEntry]:
    """Yield all long-format message entries (rich/UTF8-capable)."""
    for sig_off in find_all(data, LONG_MSG_SIGNATURE):
        start = sig_off - 0x0C
        if start < 0:
            continue

        try:
            length = read_le_uint32(data, start)
            entry_type = read_le_uint32(data, start + 4)
            dat_entry_no = read_le_uint32(data, start + 8)
        except struct.error:
            continue

        if length <= 0 or length > 16384:
            continue
        if start + length > len(data):
            continue

        try:
            separator = struct.unpack_from("<H", data, sig_off + 0x10)[0]
            filing_flags = read_le_uint32(data, sig_off + 0x12)
            subtype = struct.unpack_from("<H", data, sig_off + 0x16)[0]
            uin = read_le_uint32(data, sig_off + 0x18)
            ansi_len = struct.unpack_from("<H", data, sig_off + 0x1C)[0]
        except struct.error:
            continue

        ansi_start = sig_off + 0x1E
        ansi_end = ansi_start + ansi_len
        if ansi_end > len(data):
            continue

        ansi_bytes = data[ansi_start:ansi_end]
        ansi_text = ansi_bytes.rstrip(b"\x00").decode("latin1", errors="replace")

        meta_start = ansi_end
        # Need status, sent/received, sep2, timestamp, 19 zero bytes.
        if meta_start + 4 * 2 + 2 + 4 + 19 > len(data):
            continue

        status = read_le_int32(data, meta_start + 0)
        sent_or_received = read_le_int32(data, meta_start + 4)
        separator2 = struct.unpack_from("<H", data, meta_start + 8)[0]
        timestamp_raw = read_le_uint32(data, meta_start + 10)
        timestamp_utc = safe_utc_from_timestamp(timestamp_raw)

        # Skip 19 zero bytes after timestamp
        rich_hdr = meta_start + 14 + 19
        rich_text = ""
        utf8_text = ""

        if rich_hdr + 2 <= len(data):
            rich_len = struct.unpack_from("<H", data, rich_hdr)[0]
            pos = rich_hdr + 2

            if pos + rich_len <= len(data):
                rich_bytes = data[pos : pos + rich_len]
                pos += rich_len
                rich_text = rich_bytes.rstrip(b"\x00").decode("latin1", errors="replace")

            if pos + 2 <= len(data):
                utf8_len = struct.unpack_from("<H", data, pos)[0]
                pos += 2
                if pos + utf8_len <= len(data):
                    utf8_bytes = data[pos : pos + utf8_len]
                    utf8_text = utf8_bytes.rstrip(b"\x00").decode("utf-8", errors="replace")

        # Pick the “best” text representation.
        if utf8_text:
            text = utf8_text
        elif rich_text:
            text = rich_text
        else:
            text = ansi_text

        direction = _decode_direction(filing_flags, sent_or_received)

        yield MessageEntry(
            offset=start,
            length=length,
            entry_type=entry_type,
            dat_entry_no=dat_entry_no,
            separator=separator,
            filing_flags=filing_flags,
            subtype=subtype,
            uin=uin,
            text=text,
            status=status,
            sent_or_received=sent_or_received,
            separator2=separator2,
            timestamp_raw=timestamp_raw,
            timestamp_utc=timestamp_utc,
            direction=direction,
            format="long",
        )


def contact_to_json(contact: ContactEntry) -> Dict[str, Any]:
    """Convert a ContactEntry into a JSON-serializable dict."""
    props = contact.properties
    return {
        "offset": contact.offset,
        "length": contact.length,
        "where_filed": contact.where_filed,
        "dat_entry_no": contact.dat_entry_no,
        "separator": contact.separator,
        "status": contact.status,
        "group_id": contact.group_id,
        "uin": props.get("UIN"),
        "nickname": props.get("NickName"),
        "first_name": props.get("FirstName"),
        "last_name": props.get("LastName"),
        "primary_email": props.get("PrimaryEmail"),
        "raw_properties": props,
    }


def message_to_json(msg: MessageEntry) -> Dict[str, Any]:
    """Convert a MessageEntry into a JSON-serializable dict."""
    return dataclasses.asdict(msg)


def main() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description=(
            "Parse ICQ .dat contacts, short messages, and long messages into JSONL."
        )
    )
    parser.add_argument("path", help="Path to ICQ .dat file")
    parser.add_argument(
        "--contacts",
        action="store_true",
        help="Output contacts (one JSON object per line)",
    )
    parser.add_argument(
        "--messages",
        action="store_true",
        help="Output messages (short + long, one JSON object per line)",
    )
    args = parser.parse_args()

    with open(args.path, "rb") as f:
        data = f.read()

    # Default: if no flags given, output both.
    do_contacts = args.contacts or not (args.contacts or args.messages)
    do_messages = args.messages or not (args.contacts or args.messages)

    if do_contacts:
        for c in iter_contacts(data):
            print(json.dumps(contact_to_json(c), ensure_ascii=False))

    if do_messages:
        for m in iter_short_messages(data):
            print(json.dumps(message_to_json(m), ensure_ascii=False))
        for m in iter_long_messages(data):
            print(json.dumps(message_to_json(m), ensure_ascii=False))


if __name__ == "__main__":
    main()
