Chose: tenant isolation, append-only ledger, partial imports, duplicates, reversals, as-of balance, audit, monthly summary, read-only keys.
Money: integer minor units; amounts must be strings; balances are kept per currency.
Overdrafts: refused on live entries (including backdated); flagged on imports and reversals, since history can be out of order.
Reversals use the original date, so past balances are corrected (and can differ from earlier reports). A fixed entry needs a new external_id.
Duplicates: caught by (firm, external_id); the same payment under two different IDs is NOT detected.
Risks: isolation relies on every query filtering by firm; no key expiry, rate limit or TLS here.
Skipped: CSV upload, FX, anomaly flags, rate limiting, PostgreSQL.
At 100x: SQLite allows one writer and balances are summed on each read; move to PostgreSQL (row locks, row-level security) and add balance snapshots.
