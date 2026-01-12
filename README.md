# ICQ Message Explorer

A modern web-based explorer for vintage ICQ message archives stored in SQLite. Query your historical ICQ conversations with live SQL, filter by sender, search across messages, and explore threaded conversations with an elegant dark-themed interface.

## Features

- **Live SQL Query Interface**: Execute SELECT queries directly against your ICQ message database
- **Sender Filtering**: Filter messages by contact/sender with a dropdown selector
- **Full-Text Search**: Search across all message fields (sender, direction, text, timestamp)
- **Thread Grouping**: Automatic thread detection based on timestamp gaps (30-minute default)
- **Sortable Columns**: Click column headers to sort results ascending/descending
- **Pagination**: Navigate through large result sets (20 rows per page)
- **Message Viewer**: Click any row to view the full message text in a dedicated panel
- **Modern UI**: Dark-themed interface with a retro-futuristic aesthetic
- **Read-Only Safety**: Only SELECT queries are allowed for data protection

## Requirements

- Python 3.7+
- Flask
- Flask-CORS
- SQLite database file (`icq_archive.sqlite`)

## Installation

1. Clone or download this repository

2. Install Python dependencies:

```bash
pip install flask flask-cors
```

3. Ensure you have an `icq_archive.sqlite` database file in the project root directory

## Parsing ICQ Files

The repository includes three parsing scripts that extract data from different ICQ file formats. These scripts convert raw ICQ binary files or text logs into JSONL format, which can then be imported into SQLite using `import_icq_into_sqlite.py`.

### `parse_icq_dat_long.py`

Parses ICQ `.dat` files (the main ICQ database format used by ICQ 99a–2002a). This is the most comprehensive parser and handles:

- **Contact entries**: Extracts contact information from "USER" records, including UIN, nickname, first name, last name, email, and other properties
- **Short messages**: Classic ICQ messages with the `E0 23 A3 DB` signature
- **Long messages**: Extended format messages with the `50 3B C1 5C` signature, including:
  - ANSI text
  - Rich text formatting
  - UTF-8 encoded text (preferred when available)

**Usage:**

```bash
# Extract both contacts and messages (default)
python parse_icq_dat_long.py path/to/icq.dat > output.jsonl

# Extract only contacts
python parse_icq_dat_long.py path/to/icq.dat --contacts > contacts.jsonl

# Extract only messages
python parse_icq_dat_long.py path/to/icq.dat --messages > messages.jsonl
```

**Output:** JSONL format with one JSON object per line. Each contact or message object includes fields compatible with the SQLite importer (e.g., `uin`, `text`, `direction`, `format`, `timestamp_utc`, `timestamp_raw`, `offset`, `length`, etc.).

### `parse_icq_msgdat.py`

Parses compact ICQ message log files in the `msg.dat` format. These are flat binary files containing a sequence of message records.

**Record Structure:**
- 10-byte header (including message type, UIN, message length)
- Variable-length message text (Latin-1 encoded)
- 23-byte trailer (status fields, sent/received flag, Unix timestamp, etc.)

**Usage:**

```bash
python parse_icq_msgdat.py path/to/msg.dat > messages.jsonl
```

**Output:** JSONL format with message objects. Each message includes:
- `uin`: ICQ number
- `text`: Decoded message text
- `direction`: "incoming" or "outgoing"
- `format`: "short"
- `timestamp_raw`: Unix timestamp
- `timestamp_utc`: ISO-8601 UTC timestamp
- `sent_or_received`: 0 for received, 1 for sent
- Other metadata fields

### `parse_icq_custom.py`

Parses custom ICQ-style text logs (human-readable format, not binary files). This script reads from STDIN and imports directly into SQLite (unlike the other parsers which output JSONL).

**Supported Formats:**

1. **Date-first format:**
   ```
   11/18/9 4:13 PM  Nergal it's not too bad, it's the right amount of time.
                     anything more ...
   ```

2. **Sender-first format:**
   ```
   Nergal 11/18/9 4:13 PM it's not too bad, it's the right amount of time.
   ```

**Features:**
- Automatically detects which format is used (based on first header line)
- Unwraps wrapped text lines into paragraphs
- Parses timestamps (assumes Eastern Standard Time, UTC-5)
- Determines message direction based on sender name (if sender == "Nergal", direction = "outgoing")

**Usage:**

```bash
# Import from a text file
cat logfile.txt | python parse_icq_custom.py --db icq_archive.sqlite --contact-name "ContactNickname"

# Dry run (see what would be imported without modifying database)
cat logfile.txt | python parse_icq_custom.py --db icq_archive.sqlite --contact-name "ContactNickname" --dry-run
```

**Requirements:**
- The contact must already exist in the database (looked up by `nickname`)
- The contact must have a non-NULL UIN
- Messages are inserted with `format = "export"`

### Workflow

The typical workflow for importing ICQ data is:

1. **Parse raw ICQ files** using one of the parsing scripts:
   ```bash
   # For .dat files
   python parse_icq_dat_long.py icq.dat --contacts > contacts.jsonl
   python parse_icq_dat_long.py icq.dat --messages > messages.jsonl

   # For msg.dat files
   python parse_icq_msgdat.py msg.dat > messages.jsonl
   ```

2. **Import JSONL into SQLite**:
   ```bash
   python import_icq_into_sqlite.py --db icq_archive.sqlite --contacts contacts.jsonl --messages messages.jsonl
   ```

3. **For custom text logs**, import directly:
   ```bash
   cat custom_log.txt | python parse_icq_custom.py --db icq_archive.sqlite --contact-name "Alice"
   ```

## Importing Data

If you have ICQ data in JSONL format (produced by the parsing scripts described above), you can import it into SQLite using the `import_icq_into_sqlite.py` script.

### Prerequisites

You need JSONL files containing:
- **Contacts JSONL**: Each line is a JSON object with fields like `uin`, `nickname`, `first_name`, `last_name`, etc.
- **Messages JSONL**: Each line is a JSON object with fields like `uin`, `text`, `direction`, `format`, `timestamp_utc`, `timestamp_raw`, etc.

These files are generated by the parsing scripts:
- `parse_icq_dat_long.py` - for ICQ `.dat` files
- `parse_icq_msgdat.py` - for `msg.dat` files
- `parse_icq_custom.py` - imports directly to SQLite (doesn't produce JSONL)

See the [Parsing ICQ Files](#parsing-icq-files) section above for details on how to extract data from raw ICQ files.

### Usage

The import script creates the database schema automatically and imports contacts and/or messages:

```bash
python import_icq_into_sqlite.py --db icq_archive.sqlite --contacts contacts.jsonl --messages messages.jsonl
```

You can import contacts and messages separately:

```bash
# Import only contacts
python import_icq_into_sqlite.py --db icq_archive.sqlite --contacts contacts.jsonl

# Import only messages
python import_icq_into_sqlite.py --db icq_archive.sqlite --messages messages.jsonl
```

### Features

- **Automatic Schema Creation**: The script creates the `contact` and `message` tables with proper indexes if they don't exist
- **Deduplication**:
  - Contacts are deduplicated by UIN (upsert behavior - updates existing contacts)
  - Messages are deduplicated by `(dat_entry_no, offset)` - re-importing the same data won't create duplicates
- **Contact Linking**: Messages are automatically linked to contacts via UIN through the `contact_id` foreign key
- **Safe Re-imports**: You can safely re-run the import script on the same JSONL files without creating duplicate records

### Import Script Options

- `--db`: Path to SQLite database file (required). Will be created if it doesn't exist.
- `--contacts`: Path to contacts JSONL file (optional)
- `--messages`: Path to messages JSONL file (optional)

At least one of `--contacts` or `--messages` must be specified.

### Example

```bash
# Create a new database and import both contacts and messages
python import_icq_into_sqlite.py \
  --db icq_archive.sqlite \
  --contacts contacts.jsonl \
  --messages messages.jsonl

# Later, add more messages to the same database
python import_icq_into_sqlite.py \
  --db icq_archive.sqlite \
  --messages more_messages.jsonl
```

## Usage

1. Start the Flask backend server:

```bash
python app.py
```

The server will start on `http://localhost:8300`

2. Open your web browser and navigate to:

```
http://localhost:8300
```

The frontend interface will be served automatically.

### Using the Interface

#### SQL Query Mode

Enter a SELECT query in the SQL console:

```sql
SELECT c.nickname AS sender, m.direction, m.text, m.timestamp_utc AS timestamp
FROM message m
LEFT JOIN contact c ON m.contact_id = c.id
WHERE c.nickname = 'John'
ORDER BY m.timestamp_utc DESC;
```

Click **Run query** or press `Ctrl+Enter` (or `Cmd+Enter` on Mac) to execute.

#### Sender Filter Mode

1. Select a sender from the **Filter by sender** dropdown
2. Optionally enter a search term in the search box
3. Click **Run query** or press Enter in the search box

The system will automatically build and execute a query filtered by the selected sender.

#### Search Mode

Enter text in the search box to search across all fields (sender, direction, text, timestamp). The search is case-insensitive and supports partial matches.

#### Thread Filtering

- Messages are automatically grouped into threads based on timestamp gaps (30 minutes)
- Click on a thread label (e.g., "T001") in the results table to filter the current page to that thread
- Click the thread filter pill to clear the filter

#### Sorting

Click any column header (except "thread") to sort by that column. Click again to reverse the sort direction.

#### Viewing Messages

Click any row in the results table to view the full message text in the selected message panel below the table.

## API Endpoints

### `GET /`

Serves the main `index.html` frontend interface.

### `GET /senders`

Returns a JSON list of all unique senders/contacts from the database.

**Response:**
```json
{
  "senders": ["Alice", "Bob", "Charlie", ...]
}
```

### `POST /query`

Executes a query against the database with optional filtering and pagination.

**Request Body:**
```json
{
  "sql": "SELECT ... FROM message ...",
  "sender": "Alice",
  "search": "search term",
  "page": 1,
  "sort_column": "timestamp",
  "sort_direction": "asc"
}
```

**Response:**
```json
{
  "columns": ["thread", "sender", "direction", "text", "timestamp"],
  "rows": [[...], [...]],
  "page": 1,
  "page_size": 20,
  "total_pages": 5,
  "total_rows": 100,
  "applied_sql": "SELECT ..."
}
```

## Database Schema

The application expects an SQLite database (`icq_archive.sqlite`) with the following tables. The schema is automatically created by `import_icq_into_sqlite.py` when you first import data.

### `contact` table
- `id`: Primary key
- `uin`: ICQ UIN (UNIQUE, NOT NULL)
- `nickname`: Contact nickname (nullable)
- `first_name`: First name (nullable)
- `last_name`: Last name (nullable)
- `primary_email`: Email address (nullable)
- `status`: Status integer (nullable)
- `group_id`: Group ID (nullable)
- `where_filed`: Filing location (nullable)
- `dat_entry_no`: DAT entry number (nullable)
- `separator`: Separator value (nullable)
- `offset`: Byte offset in source file (nullable)
- `length`: Record length (nullable)
- `raw_properties_json`: JSON string of raw properties (nullable)

**Indexes:**
- `idx_contact_uin` on `uin`

### `message` table
- `id`: Primary key
- `contact_id`: Foreign key to `contact(id)` (nullable, ON DELETE SET NULL)
- `uin`: ICQ UIN (nullable)
- `text`: Message content (nullable)
- `direction`: Message direction - `'incoming'` or `'outgoing'` (nullable)
- `format`: Message format - `'short'` or `'long'` (nullable)
- `timestamp_utc`: Timestamp in UTC as text (nullable)
- `timestamp_raw`: Raw timestamp as integer (nullable)
- `entry_type`: Entry type integer (nullable)
- `dat_entry_no`: DAT entry number (nullable)
- `separator`: Separator value (nullable)
- `filing_flags`: Filing flags integer (nullable)
- `subtype`: Subtype integer (nullable)
- `status`: Status integer (nullable)
- `sent_or_received`: Sent/received flag (nullable)
- `separator2`: Second separator value (nullable)
- `offset`: Byte offset in source file (nullable)
- `length`: Record length (nullable)
- **UNIQUE constraint** on `(dat_entry_no, offset)` for deduplication

**Indexes:**
- `idx_message_uin` on `uin`
- `idx_message_timestamp` on `timestamp_raw`

## Configuration

The database path is configured in `app.py`:

```python
DB_PATH = "icq_archive.sqlite"
```

To use a different database file, modify this constant.

The server runs on port 8300 by default. To change the port, modify the last line in `app.py`:

```python
app.run(host="0.0.0.0", port=8300, debug=False)
```

## Thread Detection

Messages are automatically grouped into threads based on timestamp gaps. The threading is performed **server-side** in the `_attach_thread_column` function, which is called after query results are fetched from the database.

### How It Works

The algorithm processes rows in the order they are returned from the query:
1. Looks for a `timestamp` or `timestamp_utc` column in the results
2. Parses timestamps and calculates the time gap between consecutive messages
3. If the gap is ≤ 30 minutes (default), messages are assigned to the same thread
4. If the gap is > 30 minutes or a timestamp cannot be parsed, a new thread starts
5. Threads are labeled sequentially as `T001`, `T002`, `T003`, etc.

### Current Limitation

**Important**: Threading is currently calculated **per-page only**, not across the entire result set. This means:

- Threading only considers the 20 rows returned for the current page
- If a conversation spans multiple pages, thread labels will be inconsistent across pages
- Thread labels are recalculated independently for each page
- A conversation that continues on the next page will get a new thread label

For example, if messages 1-20 form thread `T001` and messages 21-40 continue the same conversation, message 21 will be labeled as `T001` again (starting a new thread on that page) rather than continuing the previous thread.

### Making Threading More Useful

To make threading more useful, it should be calculated **across the entire result set** before pagination, not per-page. This would require:

1. Fetching all matching rows (or at least calculating thread IDs for all rows)
2. Assigning thread labels based on the complete dataset
3. Then applying pagination to the already-threaded results

This would ensure consistent thread labels across pages and allow users to filter by thread across the entire conversation history.

### Configuration

The gap threshold can be adjusted in the `_attach_thread_column` function in `app.py`:

```python
def _attach_thread_column(
    columns: List[str],
    rows: List[List[Any]],
    gap_minutes: int = 30,  # Adjust this value
) -> Tuple[List[str], List[List[Any]]]:
```

The function is called in two places:
- After `_query_by_sender` returns results (line 279)
- After the main `query` endpoint returns results (line 412)

## License

See [LICENSE](LICENSE) file for details.

## Contributing

Contributions are welcome! Please feel free to submit a Pull Request.
