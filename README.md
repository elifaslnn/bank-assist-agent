# bank-assist-agent

Türkçe/İngilizce hesap ve işlem sorularını yanıtlayan, **güvenlik ve denetim odaklı** bir banka asistanı:
LangGraph agent + FastMCP araç sunucusu + LLM'den bağımsız guardrail + JSONL denetim kaydı.
Tüm veriler **uydurmadır** (algoritmaya uyan sahte TCKN/IBAN/kart).

```
kullanıcı ─▶ agent ──tool_calls?──▶ tools (MCP istemcisi, customer_id state'ten) ─▶ agent
               │ hayır
               ▼
           guardrail ──temiz/maskelendi──▶ END
               │ ihlal & retry_count<1 ──▶ agent (düzeltme talimatı)
               └ ihlal sürüyor ──▶ güvenli yedek cevap ──▶ END
```

## Kurulum (Python 3.10+)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m data.seed            # data/bank.db üretir (tekrar çalıştırınca sıfırlar)
```

LLM için [Ollama](https://ollama.com) kurup modeli çekin: `ollama pull llama3.2`

## Ortam değişkenleri

| Değişken | Varsayılan | Açıklama |
|---|---|---|
| `LLM_PROVIDER` | `ollama` | `ollama` veya `gemini` |
| `GOOGLE_API_KEY` | - | Gemini için API anahtarı (yalnızca ortam değişkeni; dosyaya/koda YAZMAYIN) |
| `LLM_MODEL` | `llama3.2` / `gemini-2.0-flash` | Model adı |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Ollama adresi |
| `BANK_DB_PATH` | `data/bank.db` | SQLite dosyası |
| `AUDIT_LOG_PATH` | `audit/audit_events.jsonl` | Denetim kaydı |

Başka bir model/sağlayıcı için `agent/graph.py` içindeki `make_llm()` fonksiyonunu değiştirmek ya da
`build_graph(llm=...)` ile `bind_tools` destekleyen bir LangChain sohbet modeli vermek yeterlidir.

## Çalıştırma

```powershell
python -m agent.graph --customer-id 1     # etkileşimli sohbet (oturum müşterisi = 1)
python -m mcp_server.server               # MCP sunucusunu tek başına (stdio) çalıştırır
pytest -q                                  # testler
```

## Güvenlik tasarımı

1. **Müşteri kimliği modelden gelmez.** Modele gösterilen araç şemalarında `customer_id` yoktur. `tools` düğümü
   modelin argümanlarını beyaz listeyle süzer, `customer_id`'yi her zaman graph state'inden enjekte eder;
   atılan argümanlar ve override denemesi denetim kaydına yazılır.
2. **`run_readonly_sql` katmanlı savunma:** tek `SELECT`, yorum/çoklu ifade yok, yazma/DDL anahtar kelimeleri
   yasak, tablo beyaz listesi, SQLite *authorizer*, salt-okunur bağlantı, zorunlu `LIMIT 100` ve —en önemlisi—
   sorgu, yalnızca oturum müşterisinin satırlarını içeren **bellek içi kopya** üzerinde çalışır.
3. **Guardrail (saf Python):** TCKN (resmi algoritma), IBAN (TR + mod-97), kart (Luhn), telefon, e-posta
   tespiti; çıktıdaki her hassas değer maskelenir. Başka müşteriye ait kimlik/IBAN/kart/telefon/e-posta ya da
   tam ad varsa yanıt engellenir; 1 kez düzeltme denenir, sürerse güvenli yedek cevap döner.
4. **Denetim kaydı:** her araç çağrısı ve her maskeleme/engelleme/yedek olayı JSONL'e yazılır.
   Ham kişisel veri loga **yazılmaz** (yalnızca maskeli değerler).

Bilinen sınırlar: yalnızca değer bazlı sahiplik denetimi yapılır (başka müşterinin yalnızca *adının ilk adı*
geçen yanıtlar engellenmez; reddetme cümleleri bozulmasın diye). MCP istemcisi her çağrıda alt süreç başlatır
(basitlik için). Kimlik doğrulama kapsam dışıdır: `--customer-id` kimliği doğrulanmış oturum varsayılır.

## Mülakat / CV özeti

> LangGraph ve FastMCP ile, LLM'den bağımsız guardrail ve JSONL denetim izi içeren güvenli bir banka asistanı
> geliştirdim. Müşteri yetkilendirmesini prompt'a değil mimariye gömdüm (state'ten `customer_id` enjeksiyonu,
> müşteriye filtrelenmiş salt-okunur SQL), TCKN/IBAN/Luhn doğrulamalı PII maskeleme ve çapraz-müşteri sızıntı
> engelleme uyguladım; pytest ile birim ve uçtan uca testlerle doğruladım.

