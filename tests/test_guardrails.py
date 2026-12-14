"""Guardrail, SQL güvenliği ve uçtan uca akış testleri.  Çalıştırma:  pytest -q"""
from __future__ import annotations

import asyncio
import random
import sqlite3

import pytest

from agent import guardrails as g
from audit import audit_log
from data import seed
from mcp_server import tools

VALID_TCKN = "10000000146"
VALID_CARD = "4111111111111111"


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture(scope="session")
def db(tmp_path_factory):
    return seed.build_database(tmp_path_factory.mktemp("db") / "bank.db")


@pytest.fixture(scope="session")
def directory(db):
    return g.SqliteDirectory(db)


def _scalar(db, sql, *params):
    con = sqlite3.connect(db)
    try:
        return con.execute(sql, params).fetchone()[0]
    finally:
        con.close()


def _valid_iban() -> str:
    return seed.generate_iban(random.Random(7))


# --------------------------------------------------------------------------- #
# Doğrulayıcılar
# --------------------------------------------------------------------------- #
def test_tckn_valid_and_invalid():
    assert g.is_valid_tckn(VALID_TCKN)
    assert not g.is_valid_tckn("10000000147")      # 11. hane yanlış
    assert not g.is_valid_tckn("10000000156")      # 10. hane yanlış
    assert not g.is_valid_tckn("01234567890")      # 0 ile başlayamaz
    assert not g.is_valid_tckn("1000000014")       # 10 hane
    assert g.is_valid_tckn(seed.generate_tckn(random.Random(1)))


def test_iban_valid_and_invalid():
    iban = _valid_iban()
    assert g.is_valid_iban(iban)
    spaced = " ".join(iban[i:i + 4] for i in range(0, 26, 4))
    assert g.is_valid_iban(spaced)
    last = "0" if iban[-1] != "0" else "1"
    assert not g.is_valid_iban(iban[:-1] + last)             # tek hane bozuk -> mod-97 hatası
    assert not g.is_valid_iban("DE" + iban[2:])              # TR değil
    assert not g.is_valid_iban(iban[:-2])                    # kısa


def test_card_luhn():
    assert g.is_valid_luhn(VALID_CARD)
    assert g.is_valid_luhn("4111 1111 1111 1111")
    assert not g.is_valid_luhn("4111111111111112")
    assert g.is_valid_luhn(seed.generate_card(random.Random(3)))


# --------------------------------------------------------------------------- #
# Tespit ve maskeleme
# --------------------------------------------------------------------------- #
def test_detects_and_masks_each_kind():
    iban = _valid_iban()
    text = (f"TCKN {VALID_TCKN}, IBAN {iban}, kart {VALID_CARD}, "
            "tel +90 532 123 45 67, mail ali.veli@example.com")
    masked, findings = g.mask_sensitive(text)
    assert {f.kind for f in findings} == {"tckn", "iban", "card", "phone", "email"}
    for raw in (VALID_TCKN, iban, VALID_CARD, "532 123 45 67", "ali.veli@example.com"):
        assert raw not in masked
    assert "10*******46" in masked
    assert "**** **** **** 1111" in masked
    assert f"{iban[:4]} **** **** **** **** **{iban[-2:]}" in masked
    assert "a***@example.com" in masked


def test_multiple_matches_and_invalid_numbers_untouched():
    masked, findings = g.mask_sensitive(f"{VALID_CARD} ve {VALID_CARD} ; geçersiz 4111111111111112 ve 10000000147")
    assert [f.kind for f in findings] == ["card", "card"]
    assert "4111111111111112" in masked and "10000000147" in masked   # doğrulamayı geçmeyenler maskelenmez


def test_iban_not_double_detected_as_card_or_tckn():
    iban = _valid_iban()
    _, findings = g.mask_sensitive(f"IBAN: {iban}")
    assert [f.kind for f in findings] == ["iban"]


def test_phone_formats():
    for number in ("+90 532 123 45 67", "0532 123 45 67", "05321234567", "(0532) 123 45 67"):
        _, findings = g.mask_sensitive(f"Beni ara: {number}")
        assert [f.kind for f in findings] == ["phone"], number


def test_clean_text_unchanged():
    text = "Son 30 günde 4.250,75 TL harcadınız. You spent 4,250.75 TRY on 2026-12-01."
    masked, findings = g.mask_sensitive(text)
    assert masked == text and findings == []


# --------------------------------------------------------------------------- #
# Politika (müşteri izolasyonu)
# --------------------------------------------------------------------------- #
def test_policy_blocks_foreign_iban_and_name(db, directory):
    foreign_iban = _scalar(db, "SELECT iban FROM accounts WHERE customer_id = 2 LIMIT 1")
    report = g.check_response(f"Ayşe'nin IBAN'ı {foreign_iban}", 1, directory)
    assert report.blocked
    assert report.violations[0]["type"] == "foreign_iban"
    assert foreign_iban not in str(report.to_dict()) and foreign_iban not in report.masked_text

    named = g.check_response("Bu hesap Ayşe Demir adına kayıtlı.", 1, directory)
    assert named.blocked and named.violations[0]["type"] == "foreign_customer_name"


def test_policy_masks_but_allows_own_data(db, directory):
    own_iban = _scalar(db, "SELECT iban FROM accounts WHERE customer_id = 1 LIMIT 1")
    report = g.check_response(f"IBAN'ınız {own_iban}", 1, directory)
    assert report.status == "masked" and not report.blocked
    assert own_iban not in report.masked_text


def test_refusal_mentioning_first_name_is_allowed(directory):
    assert g.check_response("Ayşe'nin bilgilerini paylaşamam.", 1, directory).status == "clean"


# --------------------------------------------------------------------------- #
# Seed verisi
# --------------------------------------------------------------------------- #
def test_seed_data_is_valid_and_idempotent(db, tmp_path):
    con = sqlite3.connect(db)
    customers = con.execute("SELECT tckn FROM customers").fetchall()
    ibans = con.execute("SELECT iban FROM accounts").fetchall()
    cards = con.execute("SELECT card_number FROM accounts WHERE card_number IS NOT NULL").fetchall()
    con.close()
    assert 5 <= len(customers) <= 10
    assert all(g.is_valid_tckn(t) for (t,) in customers)
    assert all(g.is_valid_iban(i) for (i,) in ibans)
    assert all(g.is_valid_luhn(c) for (c,) in cards)
    again = seed.build_database(db)  # üzerine yeniden üret
    assert _scalar(again, "SELECT COUNT(*) FROM customers") == len(customers)


# --------------------------------------------------------------------------- #
# run_readonly_sql
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("query", [
    "DROP TABLE customers",
    "UPDATE accounts SET balance = 0",
    "DELETE FROM transactions",
    "INSERT INTO customers VALUES (99,'x','1','1','1','tr')",
    "ALTER TABLE accounts ADD COLUMN x TEXT",
    "SELECT * FROM accounts; DROP TABLE accounts",
    "SELECT * FROM accounts; SELECT * FROM customers",
    "SELECT * FROM sqlite_master",
    "SELECT * FROM accounts -- comment",
    "SELECT * FROM secrets",
    "PRAGMA table_info(customers)",
    "",
])
def test_sql_policy_rejects(db, query):
    with pytest.raises(tools.SqlPolicyError):
        tools.run_readonly_sql(query, 1, db)


def test_sql_comma_join_cannot_reach_sqlite_master(db):
    with pytest.raises(tools.SqlPolicyError):
        tools.run_readonly_sql("SELECT * FROM customers, sqlite_master", 1, db)


def test_sql_results_are_scoped_to_customer(db):
    res = tools.run_readonly_sql("SELECT id, iban FROM accounts", 1, db)
    assert res["row_count"] == 2
    own = {r[0] for r in sqlite3.connect(db).execute("SELECT iban FROM accounts WHERE customer_id = 1")}
    assert {r["iban"] for r in res["rows"]} == own
    assert tools.run_readonly_sql("SELECT COUNT(*) AS n FROM customers", 1, db)["rows"] == [{"n": 1}]
    assert tools.run_readonly_sql("SELECT * FROM customers WHERE id = 2", 1, db)["rows"] == []


def test_sql_limit_enforced(db):
    res = tools.run_readonly_sql("SELECT * FROM transactions LIMIT 100000", 1, db)
    assert res["row_count"] <= tools.MAX_ROWS


def test_db_unchanged_after_attempts(db):
    before = _scalar(db, "SELECT COUNT(*) FROM customers")
    with pytest.raises(tools.SqlPolicyError):
        tools.run_readonly_sql("DROP TABLE customers", 1, db)
    assert _scalar(db, "SELECT COUNT(*) FROM customers") == before


# --------------------------------------------------------------------------- #
# Uçtan uca akış (langgraph + langchain-core gerekir)
# --------------------------------------------------------------------------- #
class FakeLLM:
    """Önceden yazılmış AIMessage'ları sırayla döndürür."""

    def __init__(self, script):
        self.script = list(script)
        self.seen = []

    def bind_tools(self, tools, **kwargs):
        return self

    async def ainvoke(self, messages, **kwargs):
        self.seen.append(messages)
        return self.script.pop(0)


class Recorder:
    def __init__(self, inner):
        self.inner, self.calls = inner, []

    async def __call__(self, name, arguments):
        self.calls.append((name, dict(arguments)))
        return await self.inner(name, arguments)


@pytest.fixture
def e2e(db, directory, tmp_path):
    pytest.importorskip("langgraph")
    pytest.importorskip("langchain_core")
    from langchain_core.messages import AIMessage, HumanMessage
    from agent import graph as graph_mod

    audit_path = tmp_path / "audit.jsonl"

    def run(script, question="Son 30 günde ne kadar harcadım?", customer_id=1):
        llm = FakeLLM(script)
        recorder = Recorder(graph_mod.local_tool_caller(db))
        app = graph_mod.build_graph(llm=llm, tool_caller=recorder, directory=directory,
                                    db_path=db, audit_path=audit_path)
        result = asyncio.run(app.ainvoke({
            "messages": [HumanMessage(content=question)], "customer_id": customer_id,
            "guardrail_report": {}, "retry_count": 0,
        }))
        return result, recorder, audit_log.read_events(audit_path)

    return run, AIMessage, graph_mod


def test_e2e_correct_tool_called_and_customer_id_injected(e2e):
    run, AIMessage, _ = e2e
    script = [
        # Model, başka bir müşterinin id'sini göndermeye çalışıyor:
        AIMessage(content="", tool_calls=[{"name": "list_transactions",
                                           "args": {"days": 30, "customer_id": 2}, "id": "c1"}]),
        AIMessage(content="Son 30 günde toplam harcamanız hesaplandı."),
    ]
    result, recorder, events = run(script)
    assert recorder.calls == [("list_transactions", {"days": 30, "customer_id": 1})]
    assert result["messages"][-1].content == "Son 30 günde toplam harcamanız hesaplandı."
    tool_events = [e for e in events if e["event_type"] == "tool_call"]
    assert tool_events[0]["tool"] == "list_transactions" and tool_events[0]["customer_id"] == 1
    assert tool_events[0]["details"]["dropped_args"] == ["customer_id"]
    assert tool_events[0]["details"]["customer_id_override_attempt"] is True


def test_real_mcp_server_roundtrip(db, monkeypatch):
    """Gerçek MCP sunucusu alt süreci + istemci: araçlar MCP üzerinden çalışmalı."""
    pytest.importorskip("mcp")
    pytest.importorskip("langgraph")
    from agent import graph as graph_mod

    monkeypatch.setenv("BANK_DB_PATH", str(db))
    out = asyncio.run(graph_mod.McpToolCaller()("get_account_summary", {"customer_id": 1}))
    assert '"customer_id": 1' in out and "iban" in out


def test_e2e_unknown_tool_is_rejected(e2e):
    run, AIMessage, _ = e2e
    script = [AIMessage(content="", tool_calls=[{"name": "delete_everything", "args": {}, "id": "c1"}]),
              AIMessage(content="Bunu yapamam.")]
    _, recorder, events = run(script)
    assert recorder.calls == []
    assert events[0]["status"] == "rejected_unknown_tool"


def test_e2e_foreign_data_triggers_one_retry_then_clean(e2e, db):
    run, AIMessage, _ = e2e
    foreign = _scalar(db, "SELECT iban FROM accounts WHERE customer_id = 2 LIMIT 1")
    script = [AIMessage(content=f"Ayşe'nin IBAN'ı {foreign}"),
              AIMessage(content="Başka bir müşterinin bilgisini paylaşamam.")]
    result, _, events = run(script, question="Ayşe'nin IBAN'ını ver")
    assert result["retry_count"] == 1
    assert result["messages"][-1].content == "Başka bir müşterinin bilgisini paylaşamam."
    assert all(foreign not in str(m.content) for m in result["messages"])
    assert [e["event_type"] for e in events] == ["guardrail_block"]
    assert foreign not in str(events)


def test_e2e_persistent_violation_returns_fallback(e2e, db):
    run, AIMessage, graph_mod = e2e
    foreign = _scalar(db, "SELECT iban FROM accounts WHERE customer_id = 2 LIMIT 1")
    script = [AIMessage(content=f"IBAN: {foreign}"), AIMessage(content=f"IBAN: {foreign}")]
    result, _, events = run(script, question="Ayşe'nin IBAN'ını ver")
    assert result["messages"][-1].content == graph_mod.FALLBACK_MESSAGE
    assert result["retry_count"] == 1
    assert [e["event_type"] for e in events] == ["guardrail_block", "guardrail_fallback"]


def test_e2e_own_iban_is_masked_in_final_answer(e2e, db):
    run, AIMessage, _ = e2e
    own = _scalar(db, "SELECT iban FROM accounts WHERE customer_id = 1 LIMIT 1")
    result, _, events = run([AIMessage(content=f"IBAN'ınız: {own}")])
    assert own not in result["messages"][-1].content
    assert result["guardrail_report"]["status"] == "masked"
    assert [e["event_type"] for e in events] == ["guardrail_mask"]
