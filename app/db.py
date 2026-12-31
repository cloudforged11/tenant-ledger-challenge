import os
import sqlite3
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS api_keys (
    key_hash TEXT PRIMARY KEY,
    firm_id  TEXT NOT NULL,
    actor    TEXT NOT NULL,
    role     TEXT NOT NULL CHECK (role IN ('read', 'write'))
);
CREATE TABLE IF NOT EXISTS entries (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    firm_id        TEXT NOT NULL,
    external_id    TEXT,               -- NULL for reversals
    leg            INTEGER NOT NULL,   -- 0, or 1 for the receiving side of a transfer
    client_ref     TEXT NOT NULL,
    type           TEXT NOT NULL CHECK (type IN ('deposit','withdrawal','fee','transfer')),
    currency       TEXT NOT NULL,
    amount_minor   INTEGER NOT NULL,   -- signed: money in is positive
    effective_date TEXT NOT NULL,
    reverses_id    INTEGER UNIQUE REFERENCES entries(id),
    UNIQUE (firm_id, external_id, leg)
);
CREATE INDEX IF NOT EXISTS ix_client ON entries (firm_id, client_ref, currency, effective_date);
CREATE TABLE IF NOT EXISTS audit_log (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    firm_id  TEXT NOT NULL,
    actor    TEXT NOT NULL,
    action   TEXT NOT NULL,
    entry_id INTEGER NOT NULL REFERENCES entries(id),
    at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE TRIGGER IF NOT EXISTS entries_no_update BEFORE UPDATE ON entries
BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
CREATE TRIGGER IF NOT EXISTS entries_no_delete BEFORE DELETE ON entries
BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
"""


def path():
    return os.environ.get("LEDGER_DB", "ledger.db")


def init():
    conn = sqlite3.connect(path())
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    conn.close()


@contextmanager
def transaction(write=False):
    conn = sqlite3.connect(path(), timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        # IMMEDIATE takes the write lock up front, so check-then-insert cannot race.
        conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
