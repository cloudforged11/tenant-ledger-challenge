import hashlib
from contextlib import asynccontextmanager
from datetime import date
from typing import Any

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse

from app import db, ledger


@asynccontextmanager
async def lifespan(app):
    db.init()
    yield


app = FastAPI(title="Tenant Ledger", lifespan=lifespan)


@app.exception_handler(ledger.LedgerError)
def ledger_error(request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=exc.status)


def auth(x_api_key: str = Header()):
    """The firm comes from the key only, never from the request."""
    digest = hashlib.sha256(x_api_key.encode()).hexdigest()
    with db.transaction() as conn:
        row = conn.execute("SELECT firm_id, actor, role FROM api_keys WHERE key_hash=?",
                           (digest,)).fetchone()
    if row is None:
        raise HTTPException(401, "invalid API key")
    return dict(row)


def writer(user=Depends(auth)):
    if user["role"] != "write":
        raise HTTPException(403, "read-only key")
    return user


@app.post("/transactions")
def create(row: dict = Body(), user=Depends(writer)):
    with db.transaction(write=True) as conn:
        return ledger.record(conn, user["firm_id"], user["actor"], row, allow_overdraft=False)


@app.post("/imports")
def bulk_import(rows: list[Any] = Body(max_length=1000), user=Depends(writer)):
    """One transaction per row. History can arrive out of order, so overdrafts are flagged."""
    results = []
    for index, row in enumerate(rows):
        try:
            with db.transaction(write=True) as conn:
                result = ledger.record(conn, user["firm_id"], user["actor"], row,
                                       allow_overdraft=True)
        except ledger.LedgerError as exc:
            result = {"status": "rejected", "error": str(exc)}
        results.append({"row": index, **result})
    return {"results": results}


@app.post("/entries/{entry_id}/reverse")
def reverse(entry_id: int, user=Depends(writer)):
    with db.transaction(write=True) as conn:
        return ledger.reverse(conn, user["firm_id"], user["actor"], entry_id)


@app.get("/clients/{client}/balance")
def balance(client: str, as_of: date | None = None, user=Depends(auth)):
    day = as_of or date.max
    with db.transaction() as conn:
        return {"as_of": as_of, "balances": ledger.balances(conn, user["firm_id"], client, day)}


@app.get("/clients/{client}/entries")
def entries(client: str, limit: int = Query(100, ge=1, le=500), after_id: int = 0,
            user=Depends(auth)):
    with db.transaction() as conn:
        return ledger.history(conn, user["firm_id"], client, limit, after_id)


@app.get("/clients/{client}/summary")
def summary(client: str, user=Depends(auth)):
    with db.transaction() as conn:
        return ledger.monthly_summary(conn, user["firm_id"], client)


@app.get("/audit")
def audit(limit: int = Query(100, ge=1, le=500), after_id: int = 0, user=Depends(auth)):
    with db.transaction() as conn:
        rows = conn.execute(
            "SELECT id, actor, action, entry_id, at FROM audit_log"
            " WHERE firm_id=? AND id>? ORDER BY id LIMIT ?",
            (user["firm_id"], after_id, limit))
        return [dict(r) for r in rows]
