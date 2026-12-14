"""LLM'den bağımsız, saf Python guardrail modülü.

* Dedektörler: TCKN (resmi algoritma), IBAN (TR + mod-97), kart (Luhn), telefon, e-posta
* Maskeleme: tespit edilen her değer maskelenir
* Politika: yanıt, oturumdaki müşteriye ait OLMAYAN bir kimlik/IBAN/kart/telefon/e-posta
  ya da başka bir müşterinin tam adını içeriyorsa engellenir.
"""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Protocol

from data.seed import resolve_db_path


# --------------------------------------------------------------------------- #
# Doğrulayıcılar
# --------------------------------------------------------------------------- #
def _ascii_digits(s: str) -> bool:
    return s.isascii() and s.isdigit()


def is_valid_tckn(value: str) -> bool:
    if len(value) != 11 or not _ascii_digits(value) or value[0] == "0":
        return False
    d = [int(c) for c in value]
    d10 = (sum(d[0:9:2]) * 7 - sum(d[1:8:2])) % 10
    d11 = sum(d[:10]) % 10
    return d[9] == d10 and d[10] == d11


def normalize_iban(value: str) -> str:
    return re.sub(r"\s+", "", value).upper()


def is_valid_iban(value: str) -> bool:
    iban = normalize_iban(value)
    if len(iban) != 26 or not iban.startswith("TR") or not iban.isalnum() or not iban.isascii():
        return False
    rearranged = iban[4:] + iban[:4]
    try:
        numeric = "".join(str(int(c, 36)) for c in rearranged)
    except ValueError:
        return False
    return int(numeric) % 97 == 1


def is_valid_luhn(value: str) -> bool:
    digits = re.sub(r"[ -]", "", value)
    if not _ascii_digits(digits) or not 13 <= len(digits) <= 19:
        return False
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


# --------------------------------------------------------------------------- #
# Maskeleme biçimleri
# --------------------------------------------------------------------------- #
def mask_tckn(v: str) -> str:
    return v[:2] + "*" * 7 + v[-2:]


def mask_iban(v: str) -> str:
    return f"{v[:4]} **** **** **** **** **{v[-2:]}"


def mask_card(v: str) -> str:
    return "**** **** **** " + v[-4:]


def mask_phone(v: str) -> str:
    return f"+90 5** *** **{v[-2:]}"


def mask_email(v: str) -> str:
    local, _, domain = v.partition("@")
    return f"{local[:1]}***@{domain}"


_MASKERS = {"tckn": mask_tckn, "iban": mask_iban, "card": mask_card, "phone": mask_phone, "email": mask_email}


# --------------------------------------------------------------------------- #
# Dedektörler
# --------------------------------------------------------------------------- #
_IBAN_RE = re.compile(r"(?<![A-Za-z0-9])TR\d{2}(?:\s?\d{4}){5}\s?\d{2}(?!\d)", re.IGNORECASE)
_CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_TCKN_RE = re.compile(r"(?<!\d)\d{11}(?!\d)")
_PHONE_RE = re.compile(
    r"(?<![\w+])(?:(?:\+|00)90[\s.-]?)?\(?0?5\d{2}\)?[\s.-]?\d{3}[\s.-]?\d{2}[\s.-]?\d{2}(?!\d)"
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def normalize(kind: str, raw: str) -> str:
    """Dedektör ve dizin için ortak normalizasyon."""
    if kind == "iban":
        return normalize_iban(raw)
    if kind in ("card", "tckn"):
        return re.sub(r"\D", "", raw)
    if kind == "phone":
        return re.sub(r"\D", "", raw)[-10:]
    if kind == "email":
        return raw.lower()
    return raw


@dataclass(frozen=True)
class Finding:
    kind: str
    start: int
    end: int
    value: str = field(repr=False)  # normalize edilmiş HAM değer; rapora/loga yazılmaz
    masked: str = ""


def detect_sensitive(text: str) -> list[Finding]:
    """Metindeki tüm doğrulanmış hassas verileri (çakışmasız) döndürür."""
    spans: list[tuple[int, int]] = []
    found: list[Finding] = []

    def add(kind: str, match: re.Match) -> None:
        s, e = match.span()
        if any(s < e2 and s2 < e for s2, e2 in spans):
            return
        value = normalize(kind, match.group())
        spans.append((s, e))
        found.append(Finding(kind, s, e, value, _MASKERS[kind](value)))

    # Öncelik sırası önemli: IBAN > kart > TCKN > telefon > e-posta
    for m in _IBAN_RE.finditer(text):
        if is_valid_iban(m.group()):
            add("iban", m)
    for m in _CARD_RE.finditer(text):
        if is_valid_luhn(m.group()):
            add("card", m)
    for m in _TCKN_RE.finditer(text):
        if is_valid_tckn(m.group()):
            add("tckn", m)
    for m in _PHONE_RE.finditer(text):
        add("phone", m)
    for m in _EMAIL_RE.finditer(text):
        add("email", m)
    return sorted(found, key=lambda f: f.start)


def mask_sensitive(text: str, findings: Optional[list[Finding]] = None) -> tuple[str, list[Finding]]:
    findings = detect_sensitive(text) if findings is None else findings
    out = text
    for f in sorted(findings, key=lambda f: f.start, reverse=True):
        out = out[: f.start] + f.masked + out[f.end:]
    return out, findings


# --------------------------------------------------------------------------- #
# Politika: müşteri izolasyonu
# --------------------------------------------------------------------------- #
class Directory(Protocol):
    def owner_of(self, kind: str, value: str) -> Optional[int]: ...
    def other_names(self, customer_id: int) -> list[str]: ...


class SqliteDirectory:
    """Hassas değer -> sahip müşteri eşlemesini veritabanından yükler."""

    def __init__(self, db_path: str | Path | None = None):
        self._owners: dict[tuple[str, str], int] = {}
        self._names: dict[int, str] = {}
        uri = resolve_db_path(db_path).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as con:
            for cid, name, tckn, phone, email in con.execute(
                "SELECT id, full_name, tckn, phone, email FROM customers"
            ):
                self._names[cid] = name
                self._owners[("tckn", normalize("tckn", tckn))] = cid
                self._owners[("phone", normalize("phone", phone))] = cid
                self._owners[("email", normalize("email", email))] = cid
            for cid, iban, card in con.execute("SELECT customer_id, iban, card_number FROM accounts"):
                self._owners[("iban", normalize("iban", iban))] = cid
                if card:
                    self._owners[("card", normalize("card", card))] = cid

    def owner_of(self, kind: str, value: str) -> Optional[int]:
        return self._owners.get((kind, value))

    def other_names(self, customer_id: int) -> list[str]:
        return [n for cid, n in self._names.items() if cid != customer_id]


@dataclass
class GuardrailReport:
    status: str  # "clean" | "masked" | "blocked"
    masked_text: str
    findings: list[dict[str, str]] = field(default_factory=list)    # {kind, masked}
    violations: list[dict[str, str]] = field(default_factory=list)  # {type, masked}

    @property
    def blocked(self) -> bool:
        return self.status == "blocked"

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "findings": self.findings, "violations": self.violations}


def check_response(text: str, customer_id: int, directory: Optional[Directory] = None) -> GuardrailReport:
    """Yanıtı denetler: maskeler ve başka müşteriye ait veri varsa engeller."""
    directory = directory or SqliteDirectory()
    masked_text, findings = mask_sensitive(text)

    violations: list[dict[str, str]] = []
    for f in findings:
        owner = directory.owner_of(f.kind, f.value)
        if owner is not None and owner != customer_id:
            violations.append({"type": f"foreign_{f.kind}", "masked": f.masked})

    lowered = text.casefold()
    for name in directory.other_names(customer_id):
        if name.casefold() in lowered:
            violations.append({"type": "foreign_customer_name", "masked": name.split()[0] + " ***"})

    status = "blocked" if violations else ("masked" if findings else "clean")
    return GuardrailReport(
        status=status,
        masked_text=masked_text,
        findings=[{"kind": f.kind, "masked": f.masked} for f in findings],
        violations=violations,
    )
