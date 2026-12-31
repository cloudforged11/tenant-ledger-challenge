"""Business rules. Every query here is scoped by firm_id."""
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

CURRENCIES = {"INR": 2, "USD": 2, "EUR": 2, "GBP": 2, "JPY": 0}  # decimal places
SIGNS = {"deposit": 1, "withdrawal": -1, "fee": -1, "transfer": -1}
AMOUNT = re.compile(r"[0-9]{1,13}(\.[0-9]{1,2})?")
REF = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


class LedgerError(Exception):
    def __init__(self, message, status=422):
        super().__init__(message)
        self.status = status


def to_text(minor, currency):
    return f"{Decimal(minor).scaleb(-CURRENCIES[currency]):f}"


def parse(row):
    """Validate one raw row and return the ledger lines it should create."""
    if not isinstance(row, dict):
        raise LedgerError("row must be an object")

    def text(name):
        value = row.get(name)
        if not isinstance(value, str) or not value:
            raise LedgerError(f"missing or non-string field: {name}")
        return value

    def ref(name):
        value = text(name)
        if not REF.fullmatch(value):
            raise LedgerError(f"invalid {name}")
        return value

    kind, currency, amount = text("type"), text("currency"), text("amount")
    if kind not in SIGNS:
        raise LedgerError("unknown type")
    if currency not in CURRENCIES:
        raise LedgerError("unknown currency")
    if not AMOUNT.fullmatch(amount):
        raise LedgerError("amount must be a positive decimal string")
    scaled = Decimal(amount).scaleb(CURRENCIES[currency])
    if scaled <= 0 or scaled != int(scaled):
        raise LedgerError("amount is zero or has too many decimal places")
    try:
        day = date.fromisoformat(text("effective_date"))
    except ValueError:
        raise LedgerError("effective_date must be YYYY-MM-DD")
    # UTC+14 is the furthest-ahead time zone, so no firm's "today" is rejected.
    if day > (datetime.now(timezone.utc) + timedelta(hours=14)).date():
        raise LedgerError("effective_date is in the future")

    base = {"external_id": ref("external_id"), "type": kind,
            "currency": currency, "effective_date": day.isoformat()}
    client = ref("client_ref")
    lines = [{**base, "leg": 0, "client_ref": client, "amount_minor": SIGNS[kind] * int(scaled)}]
    if kind == "transfer":
        target = ref("to_client_ref")
        if target == client:
            raise LedgerError("cannot transfer to the same client")
        lines.append({**base, "leg": 1, "client_ref": target, "amount_minor": int(scaled)})
    return lines


def lowest_balance(db, firm, client, currency, from_date):
    """Lowest end-of-day balance on or after from_date (catches backdated overdrafts)."""
    rows = db.execute(
        "SELECT effective_date d, SUM(amount_minor) s FROM entries"
        " WHERE firm_id=? AND client_ref=? AND currency=? GROUP BY d ORDER BY d",
        (firm, client, currency)).fetchall()
    total, seen = 0, []
    for r in rows:
        if r["d"] > from_date and not seen:
            seen.append(total)  # balance carried into from_date
        total += r["s"]
        if r["d"] >= from_date:
            seen.append(total)
    return min(seen, default=total)


def overdrawn(db, firm, lines):
    return sorted({l["client_ref"] for l in lines if lowest_balance(
        db, firm, l["client_ref"], l["currency"], l["effective_date"]) < 0})


def insert(db, firm, actor, action, line, reverses_id=None):
    cur = db.execute(
        "INSERT INTO entries (firm_id, external_id, leg, client_ref, type, currency,"
        " amount_minor, effective_date, reverses_id) VALUES (?,?,?,?,?,?,?,?,?)",
        (firm, line["external_id"], line["leg"], line["client_ref"], line["type"],
         line["currency"], line["amount_minor"], line["effective_date"], reverses_id))
    db.execute("INSERT INTO audit_log (firm_id, actor, action, entry_id) VALUES (?,?,?,?)",
               (firm, actor, action, cur.lastrowid))
    return cur.lastrowid


def record(db, firm, actor, row, allow_overdraft):
    """Must run inside a write transaction."""
    lines = parse(row)
    old = db.execute("SELECT * FROM entries WHERE firm_id=? AND external_id=? ORDER BY leg",
                     (firm, lines[0]["external_id"])).fetchall()
    if old:
        if [{k: o[k] for k in lines[0]} for o in old] != lines:
            raise LedgerError("external_id already used with different data", 409)
        return {"status": "duplicate", "entry_ids": [o["id"] for o in old]}
    ids = [insert(db, firm, actor, "create", line) for line in lines]
    negative = overdrawn(db, firm, [l for l in lines if l["amount_minor"] < 0])
    if negative and not allow_overdraft:
        raise LedgerError("insufficient funds", 409)  # rolls the inserts back
    return {"status": "created", "entry_ids": ids, "overdrawn": negative}


def reverse(db, firm, actor, entry_id):
    original = db.execute("SELECT * FROM entries WHERE firm_id=? AND id=?",
                          (firm, entry_id)).fetchone()
    if original is None:
        raise LedgerError("entry not found", 404)
    if original["reverses_id"] is not None:
        raise LedgerError("a reversal cannot be reversed", 409)
    group = [original]
    if original["type"] == "transfer":  # both sides or neither
        group = db.execute("SELECT * FROM entries WHERE firm_id=? AND external_id=?",
                           (firm, original["external_id"])).fetchall()
    marks = ",".join("?" * len(group))
    if db.execute(f"SELECT 1 FROM entries WHERE reverses_id IN ({marks})",
                  [g["id"] for g in group]).fetchone():
        raise LedgerError("already reversed", 409)
    lines = [{**dict(g), "external_id": None, "amount_minor": -g["amount_minor"]} for g in group]
    ids = [insert(db, firm, actor, "reverse", line, g["id"]) for line, g in zip(lines, group)]
    # Corrections are always allowed; report any balance they push below zero.
    return {"status": "reversed", "entry_ids": ids, "overdrawn": overdrawn(db, firm, lines)}


def require_client(db, firm, client):
    if not db.execute("SELECT 1 FROM entries WHERE firm_id=? AND client_ref=? LIMIT 1",
                      (firm, client)).fetchone():
        raise LedgerError("client not found", 404)


def balances(db, firm, client, as_of):
    require_client(db, firm, client)
    rows = db.execute(
        "SELECT currency, SUM(amount_minor) s FROM entries"
        " WHERE firm_id=? AND client_ref=? AND effective_date<=? GROUP BY currency",
        (firm, client, as_of.isoformat()))
    return {r["currency"]: to_text(r["s"], r["currency"]) for r in rows}


def history(db, firm, client, limit, after_id):
    require_client(db, firm, client)
    rows = db.execute(
        "SELECT id, external_id, type, currency, amount_minor, effective_date, reverses_id"
        " FROM entries WHERE firm_id=? AND client_ref=? AND id>? ORDER BY id LIMIT ?",
        (firm, client, after_id, limit))
    return [{**{k: r[k] for k in r.keys() if k != "amount_minor"},
             "amount": to_text(r["amount_minor"], r["currency"])} for r in rows]


def monthly_summary(db, firm, client):
    require_client(db, firm, client)
    rows = db.execute(
        "SELECT substr(effective_date,1,7) month, currency, type, SUM(amount_minor) s"
        " FROM entries WHERE firm_id=? AND client_ref=? GROUP BY 1,2,3 ORDER BY 1,2",
        (firm, client))
    out = {}
    for r in rows:
        key = (r["month"], r["currency"])
        item = out.setdefault(key, {t: 0 for t in (*SIGNS, "net_change")})
        item[r["type"]] += r["s"]
        item["net_change"] += r["s"]
    return [{"month": m, "currency": c, **{k: to_text(v, c) for k, v in item.items()}}
            for (m, c), item in out.items()]
