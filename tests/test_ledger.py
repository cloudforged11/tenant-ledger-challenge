import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("LEDGER_DB", str(tmp_path / "test.db"))
    with TestClient(app) as c:
        with db.transaction(write=True) as conn:
            for key, firm, role in [("a", "A", "write"), ("b", "B", "write"), ("ro", "A", "read")]:
                conn.execute("INSERT INTO api_keys VALUES (?,?,?,?)",
                             (hashlib.sha256(key.encode()).hexdigest(), firm, key, role))
        yield c


A, B, RO = {"x-api-key": "a"}, {"x-api-key": "b"}, {"x-api-key": "ro"}


def tx(external_id="t1", type="deposit", amount="100.00", day="2026-01-10", **extra):
    return {"external_id": external_id, "client_ref": "c1", "type": type,
            "currency": "INR", "amount": amount, "effective_date": day, **extra}


def balance(c, ref="c1", headers=A, **params):
    return c.get(f"/clients/{ref}/balance", headers=headers, params=params).json()["balances"]


def test_firms_are_isolated(client):
    entry = client.post("/transactions", json=tx(), headers=A).json()["entry_ids"][0]
    assert client.get("/clients/c1/balance", headers=B).status_code == 404
    assert client.post(f"/entries/{entry}/reverse", headers=B).status_code == 404
    assert client.get("/audit", headers=B).json() == []
    # the same external_id is independent per firm
    assert client.post("/transactions", json=tx(), headers=B).json()["status"] == "created"


def test_read_only_key_cannot_write(client):
    assert client.post("/transactions", json=tx(), headers=RO).status_code == 403


def test_import_keeps_good_rows_and_is_safe_to_resend(client):
    rows = [tx(), tx("bad1", amount="-5"), tx("bad2", currency="XXX"),
            tx("bad3", day="2999-01-01"), tx("bad4", amount=None), "junk",
            tx("t2", amount="0.10")]
    first = client.post("/imports", json=rows, headers=A).json()["results"]
    assert [r["status"] for r in first] == ["created"] + ["rejected"] * 5 + ["created"]
    again = client.post("/imports", json=rows, headers=A).json()["results"]
    assert again[0]["status"] == "duplicate"
    assert balance(client) == {"INR": "100.10"}


def test_same_id_with_different_data_is_rejected(client):
    client.post("/transactions", json=tx(), headers=A)
    assert client.post("/transactions", json=tx(amount="1"), headers=A).status_code == 409


def test_overdraft_rejected_including_backdated(client):
    client.post("/transactions", json=tx(), headers=A)
    early = tx("w1", "withdrawal", "1", day="2026-01-01")
    assert client.post("/transactions", json=early, headers=A).status_code == 409
    assert balance(client) == {"INR": "100.00"}
    assert len(client.get("/audit", headers=A).json()) == 1


def test_concurrent_withdrawals_cannot_overspend(client):
    client.post("/transactions", json=tx(), headers=A)
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda i: client.post(
            "/transactions", json=tx(f"w{i}", "withdrawal", "60"), headers=A).status_code, range(8)))
    assert codes.count(200) == 1
    assert balance(client) == {"INR": "40.00"}


def test_transfer_reverses_both_sides_only_once(client):
    client.post("/transactions", json=tx(), headers=A)
    move = tx("m1", "transfer", "30", to_client_ref="c2")
    ids = client.post("/transactions", json=move, headers=A).json()["entry_ids"]
    with ThreadPoolExecutor(2) as pool:
        codes = list(pool.map(lambda i: client.post(
            f"/entries/{i}/reverse", headers=A).status_code, ids))
    assert sorted(codes) == [200, 409]
    assert balance(client) == {"INR": "100.00"}
    assert balance(client, "c2") == {"INR": "0.00"}


def test_balance_as_of_and_summary(client):
    client.post("/transactions", json=tx(), headers=A)
    client.post("/transactions", json=tx("f1", "fee", "2.50", day="2026-04-01"), headers=A)
    assert balance(client, as_of="2026-03-31") == {"INR": "100.00"}
    april = client.get("/clients/c1/summary", headers=A).json()[1]
    assert (april["fee"], april["net_change"]) == ("-2.50", "-2.50")


def test_ledger_rows_cannot_be_edited(client):
    client.post("/transactions", json=tx(), headers=A)
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction(write=True) as conn:
            conn.execute("UPDATE entries SET amount_minor=1")
