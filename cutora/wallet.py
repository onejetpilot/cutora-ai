"""Transactional export reservations and Telegram Stars purchase ledger."""
import math
import os
import time
from uuid import uuid4

from fastapi import HTTPException


STARS = int(os.environ.get("CUTORA_PACK_STARS", "0"))
CREDITS = int(os.environ.get("CUTORA_PACK_CREDITS", "10"))
if STARS < 0 or CREDITS < 1:
    raise ValueError("Некорректные параметры тарифа")

SCHEMA = """
CREATE TABLE IF NOT EXISTS reservations(
    project TEXT PRIMARY KEY, owner INTEGER NOT NULL, credits INTEGER NOT NULL,
    trial INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS trial_used(owner INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS ledger(
    id TEXT PRIMARY KEY, owner INTEGER NOT NULL, credits INTEGER NOT NULL,
    operation TEXT NOT NULL, created INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ledger_owner ON ledger(owner);
CREATE INDEX IF NOT EXISTS reservation_owner ON reservations(owner);
CREATE TABLE IF NOT EXISTS invoices(
    id TEXT PRIMARY KEY, owner INTEGER NOT NULL, stars INTEGER NOT NULL,
    credits INTEGER NOT NULL, created INTEGER NOT NULL, charge TEXT UNIQUE
);
CREATE TABLE IF NOT EXISTS checkout_claims(
    invoice TEXT PRIMARY KEY, query TEXT NOT NULL UNIQUE
);
"""


def balance(conn, owner):
    return conn.execute("SELECT coalesce(sum(credits),0) FROM ledger WHERE owner=?",
                        (owner,)).fetchone()[0]


def available(conn, owner):
    reserved = conn.execute("SELECT coalesce(sum(credits),0) FROM reservations WHERE owner=?",
                            (owner,)).fetchone()[0]
    return balance(conn, owner) - reserved


def trial_available(conn, owner):
    return conn.execute("SELECT 1 FROM trial_used WHERE owner=? "
                        "UNION ALL SELECT 1 FROM reservations WHERE owner=? AND trial=1",
                        (owner, owner)).fetchone() is None


def rate(duration, ratio):
    return math.ceil(duration / 15) * (1 if ratio == "original" else 2)


def quote(conn, owner, duration, ratio, style):
    enabled = bool(STARS and owner > 0)
    trial = enabled and duration <= 60 and style in ("glass", "minimal") and trial_available(conn, owner)
    return {"credits": rate(duration, ratio) if enabled and not trial else 0, "trial": trial}


def reserve(conn, owner, project, order):
    if order["credits"] > available(conn, owner):
        raise HTTPException(402, "Недостаточно кредитов. Пополните баланс в профиле.")
    conn.execute("INSERT INTO reservations VALUES(?,?,?,?)",
                 (project, owner, order["credits"], int(order["trial"])))


def finalize(conn, project, success):
    row = conn.execute("DELETE FROM reservations WHERE project=? RETURNING *", (project,)).fetchone()
    if row is None or not success:
        return
    if row["trial"]:
        conn.execute("INSERT INTO trial_used VALUES(?)", (row["owner"],))
    elif row["credits"]:
        conn.execute("INSERT INTO ledger VALUES(?,?,?,?,?)",
                     (uuid4().hex, row["owner"], -row["credits"], "export", int(time.time())))


def create_invoice(conn, owner):
    invoice = uuid4().hex
    conn.execute("INSERT INTO invoices VALUES(?,?,?,?,?,NULL)", (invoice, owner, STARS, CREDITS, int(time.time())))
    return invoice


def invoice_matches(row, owner, payment):
    return row is not None and (row["owner"], row["stars"], "XTR") == (
        owner, payment.get("total_amount"), payment.get("currency"))


def can_checkout(conn, owner, payment):
    row = conn.execute("SELECT * FROM invoices WHERE id=?", (payment.get("invoice_payload"),)).fetchone()
    return invoice_matches(row, owner, payment) and row["charge"] is None and row["created"] >= time.time() - 86400


def claim_checkout(conn, owner, payment):
    if not can_checkout(conn, owner, payment):
        return False
    invoice, query = payment["invoice_payload"], payment["id"]
    conn.execute("INSERT OR IGNORE INTO checkout_claims VALUES(?,?)", (invoice, query))
    claim = conn.execute("SELECT query FROM checkout_claims WHERE invoice=?", (invoice,)).fetchone()
    return claim is not None and claim["query"] == query


def record_payment(conn, owner, payment):
    row = conn.execute("SELECT * FROM invoices WHERE id=?", (payment.get("invoice_payload"),)).fetchone()
    charge = payment.get("telegram_payment_charge_id")
    if not invoice_matches(row, owner, payment) or row["charge"] or not charge:
        return False
    duplicate = conn.execute("SELECT 1 FROM invoices WHERE charge=?", (charge,)).fetchone()
    if duplicate:
        return False
    conn.execute("UPDATE invoices SET charge=? WHERE id=?", (charge, row["id"]))
    conn.execute("INSERT INTO ledger VALUES(?,?,?,?,?)",
                 (row["id"], owner, row["credits"], "purchase", int(time.time())))
    return True
