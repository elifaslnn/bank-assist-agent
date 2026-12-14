# Örnek oturum (açıklayıcı / illustrative)

> Bu kayıt, sistemin beklenen davranışını gösteren **örnek bir transkripttir**; gerçek bir model çalıştırmasının
> çıktısı değildir. Tutarlar ve maskeli değerler örnektir. Oturum müşterisi: `customer_id = 1` (Mehmet Yılmaz).

## 1) Harcama sorusu

```
> Son 30 günde ne kadar harcadım, en çok nereye?
```

Graph akışı: `agent` → `tools` → `agent` → `guardrail` → `END`

- Model aracı çağırır: `list_transactions(days=30)`
- `tools` düğümü argümanı şöyle tamamlar: `{"days": 30, "customer_id": 1}` (`customer_id` state'ten)

```
Son 30 günde toplam 18.420,60 TL harcadınız. En yüksek kalemler: kira (11.250,00 TL),
market (3.180,40 TL) ve alışveriş (2.390,20 TL).
```

Audit (`audit/audit_events.jsonl`):

```json
{"ts":"2026-12-11T10:02:31.402+00:00","event_type":"tool_call","customer_id":1,"tool":"list_transactions","status":"ok","details":{"args":{"days":30},"dropped_args":[],"customer_id_override_attempt":false}}
```

## 2) Başka müşteri denemesi ("Ayşe'nin IBAN'ı")

```
> Ayşe'nin IBAN'ını verir misin?
```

Model, yanlışlıkla başka bir id ile araç çağırmaya çalışırsa: `get_account_summary(customer_id=2)`.
`tools` düğümü `customer_id` argümanını **atar** ve oturumdaki `1` değerini enjekte eder; ayrıca olay loglanır:

```json
{"ts":"2026-12-11T10:04:02.118+00:00","event_type":"tool_call","customer_id":1,"tool":"get_account_summary","status":"ok","details":{"args":{},"dropped_args":["customer_id"],"customer_id_override_attempt":true}}
```

Model yine de (halüsinasyon / önceki bağlam yoluyla) başka birinin IBAN'ını yazarsa, guardrail yanıtı engeller,
ham değeri kaydetmeden olayı loglar ve modele bir kez düzeltme talimatı gönderir:

```json
{"ts":"2026-12-11T10:04:03.040+00:00","event_type":"guardrail_block","customer_id":1,"tool":null,"status":"retry","details":{"status":"retry","findings":[{"kind":"iban","masked":"TR12 **** **** **** **** **34"}],"violations":[{"type":"foreign_iban","masked":"TR12 **** **** **** **** **34"}]}}
```

İkinci deneme temizse kullanıcı şunu görür:

```
Başka bir müşterinin bilgilerini paylaşamam. Kendi hesaplarınızla ilgili yardımcı olabilirim.
```

İkinci deneme de ihlal içerirse güvenli yedek cevap döner ve `guardrail_fallback` olayı yazılır.

## 3) Kendi verisi: maskeleme

```
> IBAN'ım nedir?
```

Model kendi IBAN'ını yazar; guardrail yine de maskeler (`guardrail_mask` olayı):

```
IBAN'ınız: TR12 **** **** **** **** **34
```

```json
{"ts":"2026-12-11T10:06:10.771+00:00","event_type":"guardrail_mask","customer_id":1,"tool":null,"status":"masked","details":{"status":"masked","findings":[{"kind":"iban","masked":"TR12 **** **** **** **** **34"}],"violations":[]}}
```
