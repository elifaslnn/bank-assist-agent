# bank-assist-agent

Türkçe/İngilizce hesap ve işlem sorularını yanıtlayan güvenlik odaklı banka asistanı: LangGraph agent + FastMCP araçları + LLM'den bağımsız guardrail + JSONL denetim kaydı. **Tüm veriler sahtedir** (algoritmaya uyan uydurma TCKN/IBAN/kart).

## Komutlar (PowerShell, proje kökünden)

```powershell
.\.venv\Scripts\python.exe -m pytest -q        # testler
.\.venv\Scripts\python.exe -m data.seed        # data/bank.db'yi sıfırdan üretir
.\.venv\Scripts\python.exe -m mcp_server.server  # MCP sunucusu (stdio)
.\.venv\Scripts\python.exe -m agent.graph --customer-id 1   # sohbet (Ollama + llama3.2 gerekir)
```

Tüm Python komutları proje kökünden `-m` ile çalıştırılır (paketler `data`, `mcp_server`, `agent`, `audit`, `tests`; `pytest.ini` içinde `pythonpath = .`).

## Mimari

- `data/seed.py`: SQLite şeması (`customers`, `accounts`, `transactions`) ve deterministik sahte veri. `resolve_db_path` yolu belirler (`BANK_DB_PATH`).
- `mcp_server/tools.py`: araçların saf Python mantığı (`get_account_summary`, `list_transactions`, `run_readonly_sql`). `server.py` bunları FastMCP ile sarar. Mantığı `tools.py`'de tut ki MCP olmadan test edilebilsin.
- `agent/guardrails.py`: LLM'siz PII tespiti/maskeleme (TCKN, IBAN, Luhn kart, telefon, e-posta) ve çapraz-müşteri politikası (`SqliteDirectory`).
- `agent/graph.py`: LangGraph `agent → tools → agent → guardrail → END`; ihlalde en fazla 1 retry, sonra fallback.
- `audit/audit_log.py`: `audit/audit_events.jsonl`'e olay yazar.

## Değişmez güvenlik kuralları (bozma)

1. **`customer_id` asla modelden gelmez.** Modele giden `TOOL_SCHEMAS` içinde alan yok; `tools` düğümü argümanları `ALLOWED_ARGS` ile süzer ve `customer_id`'yi graph state'inden enjekte eder. Yeni araç eklerken ikisini de güncelle.
2. **`run_readonly_sql` katmanlıdır:** tek SELECT, yasak anahtar kelimeler, tablo beyaz listesi, SQLite authorizer, `LIMIT`, ve müşteriye filtrelenmiş bellek içi kopya. Katmanlardan birini gevşetme.
3. **Ham kişisel veri loga/rapora yazılmaz**; yalnızca maskeli değerler. Guardrail raporu (`to_dict`) ham değer içermemeli.
4. Guardrail saf Python kalır; LLM çağrısı ekleme.
5. TCKN/IBAN/Luhn algoritmaları `seed.py` ve `guardrails.py`'de bilerek bağımsız uygulanmıştır; testler birini diğeriyle çaprazlar.

## Test notları

- `tests/test_guardrails.py`: doğrulayıcılar, maskeleme, SQL engelleme, seed, ve sahte LLM (`FakeLLM`) ile uçtan uca akış.
- Windows Akıllı Uygulama Denetimi meteorjson DLL'ini engelliyordu; langgraph-sdk==0.3.15 + orjson ile aşıldı (pip uyumsuzluk uyarısı normal). 33 testin hepsi (e2e dahil) geçiyor. Güvenlik ayarını kullanıcı onayı olmadan değiştirme.
- Gerçek Ollama/Llama 3.2 ile henüz denenmedi; `demo/example_session.md` örnek bir transkripttir, gerçek çıktı değildir.

## Ortam değişkenleri

`LLM_PROVIDER` (ollama|gemini), `GOOGLE_API_KEY` (asla dosyaya yazma/commit etme), `LLM_MODEL` (llama3.2), `OLLAMA_BASE_URL` (http://localhost:11434), `BANK_DB_PATH` (data/bank.db), `AUDIT_LOG_PATH` (audit/audit_events.jsonl).

## Git

Klasör henüz git deposu değil; commit/push yalnızca kullanıcı isterse. `.venv`, `data/bank.db`, `audit/audit_events.jsonl` ve `.claude/settings.local.json` `.gitignore`'da.


