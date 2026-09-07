# self-mail

![test](https://github.com/Eren-Ozcan/self-mail/actions/workflows/test.yml/badge.svg)

5 Gmail + 1 Hotmail hesabını tek yerel SQLite veritabanına çeken CLI araç. Gmail
IMAP + uygulama şifresiyle, Hotmail Microsoft Graph API + OAuth (device-code)
ile bağlanır — Microsoft kişisel hesaplarda basic-auth/IMAP kapalı olduğu için
Hotmail'de OAuth zorunlu.

## Kurulum

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
```

## 1) Gizli bilgileri doldur

`.env` dosyası zaten oluşturuldu (gitignore'da, commit edilmiyor). Doldurulacak
alanlar:

### Gmail uygulama şifreleri (5 hesap)

Her hesap için ayrı ayrı:

1. https://myaccount.google.com/security → **2 Adımlı Doğrulama**'yı aç (kapalıysa
   uygulama şifresi seçeneği görünmez).
2. https://myaccount.google.com/apppasswords → bir isim yaz (örn. "self-mail"),
   **Oluştur**'a bas → 16 haneli şifreyi kopyala.
3. `.env` dosyasında ilgili satıra yapıştır, örn:
   ```
   GMAIL_PERSONAL_APP_PASSWORD=abcdxxxxwxyzqrst
   ```
4. Aynısını `accounts.json`'daki diğer Gmail hesapların için tekrarla.

IMAP'in hesapta açık olduğundan emin ol: Gmail → Ayarlar (⚙) → **Tüm Ayarları
Gör** → **İleri Yönlendirme ve POP/IMAP** sekmesi → IMAP Erişimi: Etkin.

### Hotmail (Microsoft Graph, tek seferlik Azure kaydı)

1. https://portal.azure.com → **Microsoft Entra ID** → **App registrations** →
   **New registration**
   - Name: `self-mail` (istediğin ad)
   - Supported account types: **Personal Microsoft accounts only**
   - Redirect URI: boş bırakabilirsin (device-code flow kullanıyoruz)
2. Kayıt oluşunca üstteki **Application (client) ID**'yi kopyala →
   `.env` içinde `MS_CLIENT_ID=` satırına yapıştır.
3. Sol menü → **Authentication** → **Advanced settings** → **Allow public
   client flows** → **Yes** → Save.
4. Sol menü → **API permissions** → **Add a permission** → **Microsoft Graph**
   → **Delegated permissions** → `Mail.Read` ekle (`offline_access` ve
   `User.Read` zaten varsayılan olarak eklidir, kalabilir).

Sonra bir kerelik tarayıcı yetkilendirmesi:

```powershell
.\.venv\Scripts\python -m mailfetch auth hotmail
```

Ekrana çıkan kodu ve linki (microsoft.com/devicelogin) tarayıcıda aç, kodu gir,
`your-account@hotmail.com` ile giriş yap. Token `.tokens\hotmail.json` içine
kaydedilir (gitignore'da) — bir daha bu adımı tekrarlamana gerek yok, sessizce
yenilenir.

## 2) Bağlantıyı doğrula

```powershell
.\.venv\Scripts\python -m mailfetch check
```

Her hesap için `[OK]` ya da neyin eksik olduğunu söyleyen bir `[FAIL]` satırı
görürsün.

## 3) Mailleri çek

```powershell
# tüm hesapları artımlı çek (ilk seferde hepsini, sonra sadece yeni gelenleri)
.\.venv\Scripts\python -m mailfetch fetch

# ilk taramayı sınırla (henüz hiç artımlı durum yoksa çalışır — bkz. aşağıdaki not)
.\.venv\Scripts\python -m mailfetch fetch --since-days 30

# tek hesabı baştan tara
.\.venv\Scripts\python -m mailfetch fetch --account hotmail --reset

# ekleri de indir (varsayılan kapalı — Graph'ta mesaj başına ekstra çağrı gerektirir)
.\.venv\Scripts\python -m mailfetch fetch --with-attachments
```

Veriler `mail.db` (SQLite, gitignore'da) içine yazılır. Tekrar `fetch`
çalıştırdığında her hesap kaldığı yerden devam eder (Gmail: UID, Hotmail:
son alınan tarih) — aynı mesajı iki kez indirmez. Her `fetch` sonunda ayrıca
son 14 günün okundu/okunmadı durumu ve o pencerede sunucudan silinmiş/taşınmış
mailler otomatik tazelenir (`--no-refresh` ile kapatılabilir).

Her mesajın tam gövdesi de `mail.db`'ye yazılır (sadece snippet değil) — bu
`mail.db`'nin boyutunu artırır ama `body`'yi çevrimdışı okunabilir ve
`search`'ü tam metinde (sadece ilk ~300 karakterde değil) arayabilir kılar.
Bu değişiklikten önce çekilmiş eski mesajlar geriye dolgulanmaz; `body`'leri
boş kalır, `body <id>` komutu onlar için hâlâ sunucuya bağlanır.

**`--limit`'in anlamı:** "bu çalıştırmada en fazla N mesaj işle" demektir,
"en yeni N'i getir" değil. Bekleyen mesaj sayısı `limit`'i aşarsa kalanı
**sonraki** `fetch` çalıştırması devralır — art arda birkaç kez çalıştırmak
gerekebilir. Bunu önceki bir tasarımda tam tersi yapıyordu (en yeni N'i alıp
`last_uid`'i en tepeye zıplatıyordu) ve aradaki mesajları kalıcı olarak
atlıyordu; o yüzden `--limit` özellikle büyük bir ilk taramada dikkatli
kullanılmalı.

**`--since-days` sadece hiç artımlı durum yokken çalışır** (yeni bir hesap,
ya da `--reset` sonrası). Artımlı durum varken verilirse yok sayılır ve
`[UYARI]` basılır — o durumda `--reset` kullan.

## 4) Günlük otomatik çekim

```powershell
.\.venv\Scripts\python -m mailfetch daily              # çek + digest yaz + bildirim
.\.venv\Scripts\python -m mailfetch daily --no-toast   # bildirimsiz
.\.venv\Scripts\python -m mailfetch daily --backup-to "D:\OneDrive\self-mail-yedek"
```

`--backup-to <klasör>` verilirse çekim sonunda `mail.db`'nin tutarlı, gzip'li
bir kopyası o klasöre yazılır (bulut-senkron klasörü olabilir — off-site
yedek). Best-effort: yedekleme hatası `daily`'nin exit kodunu etkilemez,
sadece uyarı basar. Şifreleme kod içinde yapılmıyor — yedek klasörünü zaten
şifreli bir diskte ya da OneDrive Personal Vault gibi bir yerde tutmak
kullanıcıya bırakılmış.

`daily`, `fetch`ten farklı olarak çıktıyı arşive ve masaüstü bildirimine yönlendirir:

1. Tüm etkin hesapları çeker (artımlı, `fetch` ile aynı mantık),
2. `digests/YYYY-MM-DD.md` dosyasına o çalıştırmanın özetini **ekler** (aynı gün
   içinde birkaç kez çalışırsa önceki bölümler korunur): hesap başına yeni mesaj
   sayısı, yeni mesajların gönderen/konu listesi, başarısız hesapların hatası,
   yetkisi düşen hesaplar (ayrı ve en üstte — bkz. aşağıdaki not),
3. Windows toast bildirimi gösterir ("N yeni mesaj, M okunmamış").

`digests/` gitignore'da — mail konusu ve gönderen bilgisi içerir, commit edilmez.
Digest'teki saatler yereldir; veritabanı UTC saklamaya devam eder.

### Yetki düşmesi

Bir hesabın yetkisi düşerse (Hotmail'de Graph token'ının süresi dolar, Gmail'de
uygulama şifresi iptal edilirse) bu, geçici ağ hatalarından ayrı raporlanır:
CLI'da `[YETKİ]` etiketi, digest'te en üstte kendi bölümü, bildirimde ise ikinci
satırın tamamı. Ayrımın sebebi kendiliğinden düzelmemesi — sen bir şey yapana
kadar o hesaptan tek mail gelmez.

Hotmail'de çözüm `python -m mailfetch auth hotmail`, Gmail'de yeni bir uygulama
şifresi üretip `.env`'i güncellemek. Microsoft kişisel hesaplarda refresh token
süreli olduğu için bu adım hotmail'de zaman zaman tekrarlanır; Gmail
uygulama şifreleri kendiliğinden düşmez.

### Zamanlanmış görev (her gece 02:00)

Windows Task Scheduler'a şu görev kayıtlı:

```powershell
Get-ScheduledTaskInfo -TaskName "self-mail daily fetch"    # son/sonraki çalışma
Start-ScheduledTask   -TaskName "self-mail daily fetch"    # elle tetikle
Unregister-ScheduledTask -TaskName "self-mail daily fetch" # kaldır
```

Kurulumdaki tercihler ve nedenleri:

- **`pythonw.exe`** — gece konsol penceresi açılıp odak çalmasın diye.
- **Sadece kullanıcı oturum açıkken** — toast bildiriminin görünebilmesi için bir
  oturum gerekir; "logon olmadan da çalıştır" seçilseydi bildirim sessizce düşerdi.
- **`-StartWhenAvailable`** — makine 02:00'de kapalıysa görev atlanmaz, açılışta
  ilk fırsatta çalışır.
- **`-WakeToRun`** — uyku modundaki makineyi çekim için uyandırır.

Görevin çıkış kodu, herhangi bir hesap başarısız olduğunda 1'dir (Task
Scheduler'da `LastTaskResult: 1`), böylece bir hesabın token'ı düştüğünde
zamanlanmış görev listesinden fark edilir.

## 5) Sorgula

```powershell
.\.venv\Scripts\python -m mailfetch stats                       # hesap başına özet
.\.venv\Scripts\python -m mailfetch list --unread --limit 20    # okunmamışlar
.\.venv\Scripts\python -m mailfetch list --account personal
.\.venv\Scripts\python -m mailfetch list --from "google" --subject "güvenlik"
.\.venv\Scripts\python -m mailfetch search "invoice"             # konu/gövde/gönderende ara
.\.venv\Scripts\python -m mailfetch stats --json                # boru hattına vermek için
.\.venv\Scripts\python -m mailfetch list --dedup                # aynı mail birden fazla hesaba düşmüşse tekilleştir
```

### Dışa aktarma (mbox)

```powershell
.\.venv\Scripts\python -m mailfetch export --account personal          # exports/personal.mbox yazar
.\.venv\Scripts\python -m mailfetch export --account personal --out yedek.mbox
```

`exports/` gitignore'da. Üretilen `.mbox` standart mailbox istemcileriyle
(Thunderbird, `mailbox` modülü) açılabilir.

### Tam gövdeyi okuma

`list` ve `search` çıktısının ilk sütunu mesaj numarasıdır; `body` o mesajın
tam metnini getirir:

```powershell
.\.venv\Scripts\python -m mailfetch search "Wonderlic"
.\.venv\Scripts\python -m mailfetch body 58          # başlıklar + tam gövde
.\.venv\Scripts\python -m mailfetch body 58 --json   # gövde dâhil JSON
```

Veritabanı gövdeleri saklamaz — `snippet` sütunu ilk ~300 karakteri tutar — bu
yüzden `body` ilgili hesaba (Gmail'de IMAP, Hotmail'de Graph) yeniden bağlanıp
mesajı o an çeker. Yani `body` çevrimdışı çalışmaz ve mesaj sunucudan silinmişse
hata verir. HTML mailler okunabilir düz metne çevrilir; `text/plain` parçası
varsa o tercih edilir.

Sunucudan silinmiş/taşınmış mailler varsayılan olarak gizlenir (tombstone —
hiçbir zaman sert silinmez); `list`/`search`'e `--include-deleted` ekleyerek
görebilirsin. Bir hesabın tüm yerel geçmişini kalıcı olarak silmek için
(geri alınamaz): `mailfetch purge <hesap-adı>`.

`mail.db` düz SQLite — DB Browser for SQLite gibi bir araçla da açıp
sorgulayabilirsin.

## Ortam değişkenleri

- `MAILFETCH_HOME` — `accounts.json`/`.env`/`.tokens/`/`mail.db`/`fetch.log`/
  `attachments/` dosyalarının arandığı klasörü değiştirir. Tanımlanmazsa repo
  kökü kullanılır (mevcut davranış, kırıcı değişiklik yok).

## Geliştirme

```powershell
.\.venv\Scripts\pip install -e ".[dev]"
.\.venv\Scripts\python -m pytest
```

## Yapı

```
mailfetch/
  config.py        # accounts.json + .env okuma, secret çözümleme, MAILFETCH_HOME
  models.py         # kaynaktan bağımsız Message modeli
  store.py           # SQLite: mesajlar, migration, senkron durumu, reconcile()
  runner.py          # hesapları paralel çeken thread havuzu
  digest.py           # günlük özet markdown'ı üretir ve digests/ altına yazar
  notify.py           # Windows toast bildirimi (ek bağımlılık yok, best-effort)
  export.py           # mbox'a dışa aktarma
  backup.py           # mail.db'nin tutarlı, gzip'li kopyasını başka klasöre yazar
  sources/
    base.py           # Source arayüzü + ortak metin yardımcıları
    gmail_imap.py      # Gmail — IMAP + uygulama şifresi, UID tabanlı artımlı çekim
    outlook_imap.py    # Outlook/Hotmail IMAP denemesi (Microsoft artık kapattı, çalışmıyor)
    graph.py            # Hotmail — Microsoft Graph, OAuth device-code + token cache
  __main__.py         # CLI (check / auth / fetch / daily / list / search / body / stats / export / purge)
tests/                # pytest — ağ çağrısı yok, IMAP sahtelenmiş
.github/workflows/    # push/PR'da pytest çalıştıran CI
pyproject.toml       # paket tanımı + `mailfetch` konsol komutu
accounts.json       # gerçek hesap listesi (gitignore'da)
accounts.example.json  # şablon
.env                 # gerçek gizli değerler (gitignore'da)
.env.example          # şablon
.tokens/             # Graph OAuth token cache'i (gitignore'da)
mail.db               # SQLite veritabanı — artık tam gövde de dahil (gitignore'da)
fetch.log             # her fetch çalıştırmasının hesap başına sonucu (gitignore'da)
digests/             # günlük özetler, gün başına bir .md (gitignore'da)
exports/             # export komutunun ürettiği .mbox dosyaları (gitignore'da)
attachments/         # --with-attachments ile indirilen ekler (gitignore'da)
```

## Sorun giderme

**`AADSTS70000: the grant is expired`** — Microsoft hesabının şifresi değişmiş
(ya da güvenlik olayı sonrası oturumlar iptal edilmiş) olabilir; bu tüm refresh
token'ları geçersiz kılar. Çözüm tek seferlik yeniden yetkilendirme:
`python -m mailfetch auth hotmail`. `hotmail` ve `hotmail_junk` aynı token
dosyasını paylaştığı için tek komut ikisini de düzeltir.

**`fetch.log`'da `PermissionError`** — `fetch`/`daily` çıktısını `>> fetch.log`
ile yönlendirme; program zaten aynı dosyayı kendi log handler'ıyla açıyor ve
Windows'ta ikinci açılış çakışıyor. Komutu yönlendirmeden çalıştırman yeterli.

## Gmail API'ye ne zaman geçilir

IMAP; başlık/gövde/gönderen arama ve okundu durumu için yeterli. Etiket
yönetimi, `history.list` ile delta senkron, ya da push bildirimi (Pub/Sub
watch) gerekirse Gmail API'ye geçmek gerekir — o zaman tek Google Cloud
projesi + tek OAuth client yeter, 5 hesap için consent akışını ayrı ayrı
çalıştırıp 5 token dosyası saklanır. Not: consent screen "Testing"
durumundayken kısıtlı kapsamlarda refresh token 7 günde düşer; production'a
alınması gerekir. Bu yüzden şimdilik IMAP tercih edildi.
