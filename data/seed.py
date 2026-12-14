"""Sahte bankacılık verisi üretici (SQLite).

Çalıştırma:  python -m data.seed [--path data/bank.db]

Her çalıştırmada veritabanı sıfırdan ve deterministik olarak üretilir (idempotent).
Tüm kimlik/IBAN/kart verileri SAHTEDİR ama resmi algoritmalara uyar:
  * TCKN  : 11 hane, 10. ve 11. hane kontrol basamakları doğru
  * IBAN  : TR + mod-97 kontrolü
  * Kart  : Luhn algoritması
"""
from __future__ import annotations

import argparse
import os
import random
import sqlite3
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "bank.db"

SCHEMA = """
CREATE TABLE customers (
    id        INTEGER PRIMARY KEY,
    full_name TEXT NOT NULL,
    tckn      TEXT NOT NULL UNIQUE,
    phone     TEXT NOT NULL,
    email     TEXT NOT NULL,
    language  TEXT NOT NULL
);
CREATE TABLE accounts (
    id          INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    type        TEXT NOT NULL,
    currency    TEXT NOT NULL,
    balance     REAL NOT NULL,
    iban        TEXT NOT NULL UNIQUE,
    card_number TEXT
);
CREATE TABLE transactions (
    id          INTEGER PRIMARY KEY,
    account_id  INTEGER NOT NULL REFERENCES accounts(id),
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    booked_at   TEXT NOT NULL,
    amount      REAL NOT NULL,
    currency    TEXT NOT NULL,
    description TEXT NOT NULL,
    category    TEXT NOT NULL
);
CREATE INDEX idx_tx_customer_date ON transactions(customer_id, booked_at);
"""


def resolve_db_path(path: str | os.PathLike | None = None) -> Path:
    """Açık yol > BANK_DB_PATH ortam değişkeni > data/bank.db."""
    return Path(path or os.environ.get("BANK_DB_PATH") or DEFAULT_DB_PATH)


# --------------------------------------------------------------------------- #
# Doğrulayıcılar / üreticiler (guardrails.py aynı algoritmaları bağımsız uygular)
# --------------------------------------------------------------------------- #
def tckn_check_digits(first9: list[int]) -> tuple[int, int]:
    """İlk 9 hane için 10. ve 11. hane."""
    odd = sum(first9[0:9:2])   # 1,3,5,7,9. haneler
    even = sum(first9[1:8:2])  # 2,4,6,8. haneler
    d10 = (odd * 7 - even) % 10
    d11 = (sum(first9) + d10) % 10
    return d10, d11


def generate_tckn(rng: random.Random) -> str:
    first9 = [rng.randint(1, 9)] + [rng.randint(0, 9) for _ in range(8)]
    d10, d11 = tckn_check_digits(first9)
    return "".join(map(str, first9 + [d10, d11]))


def iban_check_digits(bban: str, country: str = "TR") -> str:
    numeric = "".join(str(int(c, 36)) for c in bban + country + "00")
    return f"{98 - int(numeric) % 97:02d}"


def generate_iban(rng: random.Random) -> str:
    bank_code = "0" + "".join(str(rng.randint(0, 9)) for _ in range(4))
    account = "".join(str(rng.randint(0, 9)) for _ in range(16))
    bban = f"{bank_code}0{account}"  # 5 banka + 1 rezerv + 16 hesap = 22
    return f"TR{iban_check_digits(bban)}{bban}"


def luhn_check_digit(body: str) -> int:
    total = 0
    for i, ch in enumerate(reversed(body)):
        d = int(ch)
        if i % 2 == 0:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return (10 - total % 10) % 10


def generate_card(rng: random.Random) -> str:
    body = "4" + "".join(str(rng.randint(0, 9)) for _ in range(14))
    return body + str(luhn_check_digit(body))


# --------------------------------------------------------------------------- #
# Veri
# --------------------------------------------------------------------------- #
CUSTOMERS = [  # (ad soyad, dil)
    ("Mehmet Yılmaz", "tr"),
    ("Ayşe Demir", "tr"),
    ("Elif Kaya", "tr"),
    ("John Carter", "en"),
    ("Zeynep Arslan", "tr"),
    ("Can Öztürk", "tr"),
    ("Sarah Johnson", "en"),
    ("Burak Şahin", "tr"),
]

SPEND = {  # kategori -> (açıklamalar, min, max)
    "market": (["Migros market alışverişi", "BIM grocery", "Carrefour groceries"], 150, 1800),
    "restoran": (["Starbucks coffee", "Restoran akşam yemeği", "Yemeksepeti sipariş"], 90, 900),
    "fatura": (["Elektrik faturası", "Electricity bill", "İnternet faturası", "Water bill"], 250, 1500),
    "abonelik": (["Netflix subscription", "Spotify Premium", "YouTube Premium"], 60, 250),
    "ulaşım": (["Shell yakıt", "İstanbulkart yükleme", "Uber ride"], 80, 1200),
    "alışveriş": (["Trendyol sipariş", "Amazon purchase", "Zara mağaza"], 200, 4000),
}

_TR = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")


def _ascii(text: str) -> str:
    text = text.translate(_TR)
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()


def _phone(rng: random.Random) -> str:
    return f"+90 5{rng.randint(30, 59)} {rng.randint(100, 999)} {rng.randint(10, 99)} {rng.randint(10, 99)}"


def build_database(path: str | os.PathLike | None = None, seed: int = 42) -> Path:
    """Veritabanını siler ve yeniden oluşturur. Oluşan dosya yolunu döndürür."""
    db_path = resolve_db_path(path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    rng = random.Random(seed)
    now = datetime.now().replace(microsecond=0)
    con = sqlite3.connect(db_path)
    try:
        con.executescript(SCHEMA)
        used_tckn: set[str] = set()
        account_id = 0
        tx_id = 0
        for cust_id, (name, lang) in enumerate(CUSTOMERS, start=1):
            tckn = generate_tckn(rng)
            while tckn in used_tckn:
                tckn = generate_tckn(rng)
            used_tckn.add(tckn)
            first, last = _ascii(name).lower().split()
            con.execute(
                "INSERT INTO customers VALUES (?,?,?,?,?,?)",
                (cust_id, name, tckn, _phone(rng), f"{first}.{last}@example.com", lang),
            )

            for acc_type, currency in (("checking", "TRY"), ("savings", "TRY")):
                account_id += 1
                card = generate_card(rng) if acc_type == "checking" else None
                balance = 0.0
                txs = []
                if acc_type == "checking":
                    for months_ago in range(0, 3):  # maaş
                        when = now - timedelta(days=30 * months_ago + 1, hours=rng.randint(0, 5))
                        txs.append((when, round(rng.uniform(25000, 60000), 2), "Maaş / Salary", "gelir"))
                    for _ in range(rng.randint(25, 40)):
                        cat = rng.choice(list(SPEND))
                        descs, lo, hi = SPEND[cat]
                        when = now - timedelta(days=rng.randint(0, 89), hours=rng.randint(0, 23),
                                               minutes=rng.randint(0, 59))
                        txs.append((when, -round(rng.uniform(lo, hi), 2), rng.choice(descs), cat))
                    txs.append((now - timedelta(days=rng.randint(2, 25)), -round(rng.uniform(8000, 15000), 2),
                                "Kira ödemesi / Rent", "kira"))
                else:
                    txs.append((now - timedelta(days=60), round(rng.uniform(10000, 40000), 2),
                                "Birikim transferi / Savings deposit", "transfer"))
                balance = round(rng.uniform(1000, 20000) + sum(t[1] for t in txs), 2)
                con.execute(
                    "INSERT INTO accounts VALUES (?,?,?,?,?,?,?)",
                    (account_id, cust_id, acc_type, currency, balance, generate_iban(rng), card),
                )
                for when, amount, desc, cat in sorted(txs, key=lambda t: t[0]):
                    tx_id += 1
                    con.execute(
                        "INSERT INTO transactions VALUES (?,?,?,?,?,?,?,?)",
                        (tx_id, account_id, cust_id, when.strftime("%Y-%m-%d %H:%M:%S"),
                         amount, currency, desc, cat),
                    )
        con.commit()
    finally:
        con.close()
    return db_path


def main() -> None:
    parser = argparse.ArgumentParser(description="Sahte banka veritabanını üretir.")
    parser.add_argument("--path", default=None, help="SQLite dosya yolu (varsayılan: data/bank.db)")
    args = parser.parse_args()
    path = build_database(args.path)
    con = sqlite3.connect(path)
    counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("customers", "accounts", "transactions")}
    con.close()
    print(f"Veritabanı hazır: {path}")
    print(counts)


if __name__ == "__main__":
    main()
