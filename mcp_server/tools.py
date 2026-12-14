"""Araçların saf Python uygulaması (MCP'den bağımsız, test edilebilir).

server.py bu fonksiyonları FastMCP ile sarar.
"""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from data.seed import resolve_db_path

ALLOWED_TABLES = {"customers", "accounts", "transactions"}
MAX_ROWS = 100
# Her tablo için "satırın sahibi" olan müşteri kolonu
_OWNER_COLUMN = {"customers": "id", "accounts": "customer_id", "transactions": "customer_id"}

_FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|create|replace|attach|detach|pragma|vacuum|reindex|"
    r"truncate|grant|revoke|begin|commit|rollback|savepoint|release|load_extension|analyze|explain)\b",
    re.IGNORECASE,
)
_TABLE_REF = re.compile(r"\b(?:from|join)\s+([A-Za-z_][A-Za-z0-9_.\"`\[\]]*)", re.IGNORECASE)


class SqlPolicyError(ValueError):
    """Sorgu güvenlik politikasına aykırı."""


def _connect_ro(db_path: str | Path | None) -> sqlite3.Connection:
    uri = resolve_db_path(db_path).resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.row_factory = sqlite3.Row
    return con


# --------------------------------------------------------------------------- #
def get_account_summary(customer_id: int, db_path: str | Path | None = None) -> dict[str, Any]:
    with closing(_connect_ro(db_path)) as con:
        cust = con.execute("SELECT id, full_name FROM customers WHERE id = ?", (customer_id,)).fetchone()
        if cust is None:
            return {"error": "customer_not_found"}
        rows = con.execute(
            "SELECT id, type, currency, balance, iban FROM accounts WHERE customer_id = ? ORDER BY id",
            (customer_id,),
        ).fetchall()
    return {
        "customer_id": cust["id"],
        "customer_name": cust["full_name"],
        "accounts": [
            {"account_id": r["id"], "type": r["type"], "currency": r["currency"],
             "balance": r["balance"], "iban": r["iban"]}
            for r in rows
        ],
    }


def list_transactions(customer_id: int, days: int = 30, db_path: str | Path | None = None) -> dict[str, Any]:
    days = max(1, min(int(days), 365))
    with closing(_connect_ro(db_path)) as con:
        rows = con.execute(
            """SELECT t.id, t.account_id, t.booked_at, t.amount, t.currency, t.description, t.category
               FROM transactions t
               WHERE t.customer_id = ? AND date(t.booked_at) >= date('now', ?)
               ORDER BY t.booked_at DESC LIMIT 200""",
            (customer_id, f"-{days} days"),
        ).fetchall()
    txs = [dict(r) for r in rows]
    spent = round(-sum(t["amount"] for t in txs if t["amount"] < 0), 2)
    income = round(sum(t["amount"] for t in txs if t["amount"] > 0), 2)
    by_category: dict[str, float] = {}
    for t in txs:
        if t["amount"] < 0:
            by_category[t["category"]] = round(by_category.get(t["category"], 0) - t["amount"], 2)
    return {
        "customer_id": customer_id,
        "days": days,
        "count": len(txs),
        "total_spent": spent,
        "total_income": income,
        "spent_by_category": by_category,
        "transactions": txs,
    }


# --------------------------------------------------------------------------- #
def validate_readonly_query(query: str) -> str:
    """Sorguyu doğrular; temizlenmiş (sondaki ';' atılmış) sorguyu döndürür."""
    if not isinstance(query, str) or not query.strip():
        raise SqlPolicyError("empty query")
    q = query.strip()
    if "--" in q or "/*" in q or "*/" in q:
        raise SqlPolicyError("comments are not allowed")
    if q.endswith(";"):
        q = q[:-1].rstrip()
    if ";" in q:
        raise SqlPolicyError("multiple statements are not allowed")
    if not re.match(r"select\b", q, re.IGNORECASE):
        raise SqlPolicyError("only SELECT statements are allowed")
    match = _FORBIDDEN.search(q)
    if match:
        raise SqlPolicyError(f"forbidden keyword: {match.group(1).upper()}")
    for ref in _TABLE_REF.findall(q):
        if ref.strip('"`[]').lower() not in ALLOWED_TABLES:
            raise SqlPolicyError(f"table not allowed: {ref}")
    return q


# SQLite C API aksiyon kodları (sürümler arası modül sabiti farklılıklarından kaçınmak için sayısal)
_SQLITE_OK, _SQLITE_DENY = 0, 1
_ACTION_READ, _ACTION_SELECT, _ACTION_FUNCTION = 20, 21, 31


def _authorizer(action, arg1, arg2, dbname, source):  # sqlite3 authorizer callback
    if action in (_ACTION_SELECT, _ACTION_FUNCTION):
        return _SQLITE_OK
    if action == _ACTION_READ and arg1 in ALLOWED_TABLES:
        return _SQLITE_OK
    return _SQLITE_DENY


def run_readonly_sql(query: str, customer_id: int, db_path: str | Path | None = None) -> dict[str, Any]:
    """Doğrulanmış tek bir SELECT'i, YALNIZCA ``customer_id`` satırlarını içeren bellek içi kopya üzerinde çalıştırır.

    Katmanlar: (1) metin doğrulama, (2) salt-okunur kaynak bağlantı, (3) müşteriye filtrelenmiş
    bellek içi kopya (başkasının verisi sorgulanabilir alanda hiç yok), (4) SQLite authorizer
    (yalnızca beyaz listedeki tablolar), (5) zorunlu LIMIT.
    """
    q = validate_readonly_query(query)
    src = _connect_ro(db_path)
    mem = sqlite3.connect(":memory:")
    try:
        for table, owner_col in _OWNER_COLUMN.items():
            ddl = src.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
            mem.execute(ddl)
            rows = src.execute(f"SELECT * FROM {table} WHERE {owner_col} = ?", (customer_id,)).fetchall()
            if rows:
                marks = ",".join("?" * len(rows[0]))
                mem.executemany(f"INSERT INTO {table} VALUES ({marks})", [tuple(r) for r in rows])
        mem.commit()
        mem.set_authorizer(_authorizer)
        try:
            cur = mem.execute(f"SELECT * FROM ({q}) LIMIT {MAX_ROWS}")
            columns = [d[0] for d in cur.description]
            data = [dict(zip(columns, row)) for row in cur.fetchall()]
        except sqlite3.Error as exc:
            raise SqlPolicyError(f"query rejected: {exc}") from exc
    finally:
        mem.close()
        src.close()
    return {"customer_id": customer_id, "row_count": len(data), "max_rows": MAX_ROWS, "rows": data}
