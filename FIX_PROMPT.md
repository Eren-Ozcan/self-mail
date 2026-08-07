# self-mail — doğrulanmış bug'ları düzeltme görevi

Bu repo (`C:\Projects\self-mail`) 5 Gmail (IMAP + uygulama şifresi) + 1 Hotmail
(Microsoft Graph OAuth) hesabını yerel bir SQLite veritabanına senkronize eden bir CLI.
Toplam ~1150 satır. Aşağıdaki bulgular kod okunarak VE canlı `check` çalıştırılarak
doğrulandı — spekülasyon değil, hepsini teyit et ama baştan var kabul edebilirsin.

## Kapsam kararı (önemli — buna uy)

Kullanıcı **tüm mail geçmişine ihtiyaç duymuyor**; "bugünden itibaren" yeterli. Yani:

- **YAPMA:** geçmişi geriye doğru dolduran bir backfill modu, `--since-days`'i artımlı
  duruma rağmen çalıştırma, tarihsel arşiv indirme.
- **YAP:** bugünden sonra gelen maillerin eksiksiz, doğru ve güncel yakalanmasını sağla.
  Aşağıdaki bug'ların hepsi tam da bunu bozuyor.

Mevcut DB (572 mesaj, son ~30 gün) korunacak, silinmeyecek.

## Dil kuralı

Kod, değişken/fonksiyon adları ve **kod içi yorumlar İngilizce** yazılacak (global kural).
Mevcut dosyalardaki Türkçe docstring'leri toplu çevirme — sadece dokunduğun/yeni eklediğin
satırlar İngilizce olsun. **Kullanıcıya gösterilen CLI çıktıları Türkçe kalacak** (mevcut
`[OK]`/`[FAIL]`/`HATA:` biçemiyle tutarlı).

## Commit kuralı

Tek büyük commit ATMA. Her düzeltme kendi mantıksal commit'i olsun (aşağıdaki 1-9
maddeleri kabaca commit sınırlarıdır). Sonunda push et.

---

## Düzeltilecekler (öncelik sırasıyla)

### 1. `--limit` kalıcı veri kaybı yaratıyor — EN KRİTİK

`mailfetch/sources/gmail_imap.py:119-128`:

```python
uids = self._search(conn, last_uid, since_days)
if limit:
    uids = uids[-limit:]                                    # en YENİ N alınıyor
...
self.store.set_state(self.name, "last_uid", str(max(int(u) for u in uids)))
```

En yeni N mesaj alınıp `last_uid` en tepeye zıplıyor; aradaki mesajlar bir daha asla
çekilmiyor (sonraki çalıştırma `UID last+1:*` diyor). `README.md`'nin önerdiği
`fetch --since-days 30 --limit 200` komutu bu boşluğu doğrudan üretiyor.

**Düzeltme:** `limit` "kaç tane atlayayım" değil "bu çalıştırmada en fazla kaç tane
işleyeyim" anlamına gelmeli. En **eski** N'i al (`uids[:limit]`) ki kalanı bir sonraki
çalıştırma devralsın — böylece `last_uid = max(işlenenler)` boşluk bırakmaz.

`mailfetch/sources/graph.py:110-156`'da aynı bug var, ayrıca orada iki ek sorun:
- `$filter` varken `$orderby` siliniyor (satır 118, 125). Yorum "aynı alanda olmalı"
  diyor ama filtre de sıralama da `receivedDateTime` üzerinde — Graph bunu kabul eder.
  `$orderby: receivedDateTime asc` filtreyle birlikte KALSIN; sıralama olmadan `limit`
  rastgele bir alt küme seçiyor.
- `newest_seen` string karşılaştırmasıyla bulunuyor (satır 146). Graph bazen kesirli
  saniye döndürüyor, `...:42.123+00:00` vs `...:42+00:00` string olarak yanlış
  kıyaslanır. Parse edilmiş `datetime` ile karşılaştır.

**Kabul kriteri:** `limit`'ten fazla yeni mesaj varken arka arkaya iki `fetch`
çalıştırıldığında hiçbir mesaj atlanmıyor (test yaz, madde 8).

### 2. `--since-days` sessizce yok sayılıyor

`gmail_imap.py:143-149` (`_search`) — `last_uid` doluysa `since_days` dalına hiç
girilmiyor, uyarı da verilmiyor. `graph.py`'de aynı durum (`last_datetime` varken).
Şu an tüm hesaplarda artımlı durum dolu, yani bu bayrak fiilen ölü.

**Düzeltme:** Backfill EKLEME (kapsam dışı). Bunun yerine sessizliği bitir: artımlı durum
varken `--since-days` verilirse net bir uyarı bas —
`[UYARI] <hesap>: --since-days yok sayıldı (artımlı durum mevcut). Baştan taramak için --reset kullan.`
Bayrağın hiçbir şey yapmadığı halde başarılı görünmesi kabul edilemez.

### 3. Graph'ta `folder` sabit yazılmış → junk mailleri "inbox" olarak kaydediliyor

`graph.py:165-189` — `_to_message` bir `@staticmethod` ve satır 187'de `folder="inbox"`
sabit. Sonuç: `hotmail_junk` hesabının ("Gereksiz E-posta" klasörü) 37 maili yerelde
`folder='inbox'` olarak duruyor; junk ile gelen kutusu ayırt edilemiyor.

**Düzeltme:** `_to_message`'ı instance metoduna çevir, `folder=self.account.folder` kullan.
Ayrıca mevcut hatalı satırları onaracak tek seferlik bir veri düzeltmesi çalıştır
(`UPDATE messages SET folder = 'junkemail' WHERE account = 'hotmail_junk'`) — bunu
madde 6'daki migration mekanizmasının içine koy, elle SQL çalıştırma.

Gmail kaynağı bunu doğru yapıyor (`gmail_imap.py:213`), dokunma.

### 4. Okundu/okunmadı durumu ilk çekimden sonra hiç güncellenmiyor

`store.save()`'de `ON CONFLICT ... DO UPDATE SET is_read = excluded.is_read` var ama
artımlı senkron eski mesajlara asla dönmüyor (Gmail `UID last+1:*`, Graph
`receivedDateTime gt ...`), dolayısıyla bu dal hiç tetiklenmiyor. Gmail'de bir maili
okuduğunda yerel DB sonsuza kadar "okunmamış" diyor; `list --unread` ve `stats`'ın
okunmamış sütunu her gün biraz daha yanlışlanıyor.

**Düzeltme:** Gövde indirmeyen hafif bir "flag tazeleme" geçişi ekle:
- Gmail: `UID SEARCH SINCE <N gün önce>` → dönen UID'ler için `UID FETCH <uids> (FLAGS)`
  → sadece `is_read` güncelle.
- Graph: `$filter=receivedDateTime ge <N gün önce>`, `$select=id,internetMessageId,isRead`
  → sadece `is_read` güncelle.
- `Source` arayüzüne `refresh_flags(days: int) -> int` ekle (dönen: güncellenen satır
  sayısı), `store.py`'ye toplu `update_flags()` yaz.
- `fetch` komutunun sonunda **varsayılan olarak** çalışsın (pencere: 14 gün),
  `--no-refresh` ile kapatılabilsin. Günlük bir senkronun ekstra bayrak istemeden doğru
  çalışması gerekiyor.

### 5. Silinen/taşınan mailler yerelde kalıyor

Uzlaştırma yok; DB tek yönlü büyüyor. Madde 4'teki tazeleme geçişi zaten sunucudaki
pencere içi kimlik kümesini biliyor — o pencerede yerelde olup sunucuda olmayan
mesajları işaretle.

**Düzeltme:** Sert silme YAPMA. `messages` tablosuna `deleted_at TEXT` sütunu ekle
(migration, madde 6), tazeleme geçişinde eksik olanlara damga vur. `query()` varsayılan
olarak `deleted_at IS NULL` filtrelesin; `list`/`search`'e `--include-deleted` bayrağı ekle.

Not: bu tespit madde 4'ün 14 günlük penceresiyle sınırlı — 14 günden eski bir mail
silinirse bir daha o pencereye girmeyeceği için tombstone'lanmaz. Kabul edilebilir bir
sınır (dokümante et), ayrı bir şey yapma.

### 6. Şema migration mekanizması yok

`store.py:12-42` sadece `CREATE TABLE IF NOT EXISTS` kullanıyor — mevcut bir tabloya sütun
eklemenin yolu yok. Madde 3 ve 5 bunu gerektiriyor.

**Düzeltme:** `PRAGMA user_version` tabanlı basit, ileri-yönlü bir migration listesi kur.
v1 = mevcut şema (var olan DB'leri v1 kabul et), v2 = `deleted_at` sütunu + `hotmail_junk`
folder düzeltmesi. `Store.__init__` açılışta eksik migration'ları sırayla uygulasın.
Mevcut `mail.db` (572 mesaj) kayıpsız yükseltilmeli — bunu gerçek dosyanın bir kopyası
üzerinde doğrula.

### 7. Paketleme + çalışma dizini bağımlılığı

`config.py:11-15` `ROOT`'u kaynak dizinine sabitliyor (`accounts.json`, `.env`, `.tokens/`,
`mail.db` hep orada aranıyor), `pyproject.toml` yok, log yazılmıyor.

**Düzeltme:**
- `pyproject.toml` ekle (`[project.scripts] mailfetch = "mailfetch.__main__:main"`),
  `requirements.txt`'i oraya taşı ama dosyayı silme (README ona referans veriyor).
- Yolları `MAILFETCH_HOME` ortam değişkeniyle geçersiz kılınabilir yap; tanımsızsa
  bugünkü davranış (repo kökü) sürsün — kırıcı değişiklik olmasın.
- `logging` kur: `fetch` çalıştırmaları `MAILFETCH_HOME/fetch.log`'a hesap başına
  sonuç + hata yazsın (`.gitignore`'da zaten var). Zamanlanmış çalıştırmada hatanın
  görünmez olmaması için şart.

### 8. Test yok

Hiç test yok. Madde 1'deki bug birim testiyle yazılırken yakalanırdı.

**Düzeltme:** `pytest` ekle, `tests/` altında en az şunlar:
- `_search` + `limit` mantığı: `limit`'ten fazla bekleyen UID varken iki ardışık
  çalıştırmanın hiçbir UID'yi atlamadığı (sahte IMAP bağlantısı ile).
- `store.save()` upsert davranışı: aynı `(account, message_id)` ikinci kez yazılınca
  yeni sayılmıyor, `is_read` güncelleniyor.
- `update_flags()` + `deleted_at` işaretleme.
- Migration: v1 şemalı bir DB v2'ye kayıpsız yükseliyor.
- `config.load_accounts()` hata yolları (bilinmeyen tip, yinelenen ad, eksik env).

Ağ çağrısı yapan test yazma; IMAP/Graph'ı sahtele.

### 9. Ölü kod ve küçük temizlik

- `store.delete_account()` (satır 117-120) hiçbir yerden çağrılmıyor → ya `purge`
  komutu olarak CLI'ya bağla ya da sil.
- `store.query()`'nin `sender=` / `subject=` parametreleri CLI'da yok → `list`/`search`'e
  `--from` / `--subject` bayrağı olarak ekle (ucuz, faydalı).
- `.gitignore` `exports/` diyor ama export komutu yok → ya `export --json/--csv` ekle
  ya satırı kaldır.
- `config.py:56` yorumu (`# "gmail_imap" | "graph"`) `outlook_imap`'i atlıyor, güncelle.
- `list`/`search`/`stats`'a `--json` çıktısı ekle (başka programa boru ile verilebilsin).

### 10. (Opsiyonel, en sona) IMAP fetch verimliliği

`gmail_imap.py:162` her mesajın tamamını indiriyor (`BODY.PEEK[]`, ekler dahil) ama
saklanan tek şey 300 karakterlik snippet. Günlük artımlı hacimde önemsiz; sadece büyük
bir yeniden tarama yapılırsa acıtır — bu yüzden EN SON, ve ancak 1-9 bittiyse.

Yapılacaksa: `(FLAGS BODYSTRUCTURE BODY.PEEK[HEADER] BODY.PEEK[TEXT]<0.4096>)` ile
çek; ek tespiti `BODYSTRUCTURE`'dan gelsin (`_has_attachments`'ın tüm gövdeyi gezmesine
gerek kalmasın). Riskli değişiklik: mevcut ayrıştırma yolunu bozmadan yap ve testle.
İkincil: `store.save()` her mesaj için ayrı `SELECT 1` atıyor (satır 93-96) — tek
`INSERT ... ON CONFLICT` + `changes()` ile çözülebilir.

---

## Bitirme kontrolü

1. `python -m mailfetch check` — 12 hesabın hepsi hâlâ `[OK]`.
2. `python -m mailfetch fetch` — hatasız çalışıyor, `fetch.log` yazılmış.
3. `python -m mailfetch stats` — mevcut 572 mesaj duruyor (kayıp yok),
   `hotmail_junk` artık `folder='junkemail'`.
4. `pytest` — hepsi geçiyor.
5. `README.md` güncellendi: `--limit`'in yeni anlamı, `--since-days`'in artımlı durumda
   çalışmadığı, `--no-refresh`, `--json`, `MAILFETCH_HOME`. **`--limit 200` içeren
   mevcut örnek komutu kaldır veya düzelt** (veri kaybı üretiyordu).
6. Her madde ayrı commit, sonda push.

C:\Projects\self-mail'de yeni bir oturum açıp bunu yapıştırman yeterli. Bir not: madde 1-3
gerçek bug düzeltmesi, 4-6 davranış eklemesi, 7-9 altyapı — vaktin kısıtlıysa ilk üçle dur,
geri kalanı sprint sonrasına bırak.
