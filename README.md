# mail-fetcher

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
2. https://myaccount.google.com/apppasswords → bir isim yaz (örn. "mail-fetcher"),
   **Oluştur**'a bas → 16 haneli şifreyi kopyala.
3. `.env` dosyasında ilgili satıra yapıştır, örn:
   ```
   GMAIL_PERSONAL_APP_PASSWORD=abcdxxxxwxyzqrst
   ```
4. Aynısını `account2`, `account3`, `creative`, `account5` için tekrarla.

IMAP'in hesapta açık olduğundan emin ol: Gmail → Ayarlar (⚙) → **Tüm Ayarları
Gör** → **İleri Yönlendirme ve POP/IMAP** sekmesi → IMAP Erişimi: Etkin.

### Hotmail (Microsoft Graph, tek seferlik Azure kaydı)

1. https://portal.azure.com → **Microsoft Entra ID** → **App registrations** →
   **New registration**
   - Name: `mail-fetcher` (istediğin ad)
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

# ilk taramayı sınırla (örn. son 30 gün, hesap başına en fazla 200 mesaj)
.\.venv\Scripts\python -m mailfetch fetch --since-days 30 --limit 200

# tek hesabı baştan tara
.\.venv\Scripts\python -m mailfetch fetch --account hotmail --reset
```

Veriler `mail.db` (SQLite, gitignore'da) içine yazılır. Tekrar `fetch`
çalıştırdığında her hesap kaldığı yerden devam eder (Gmail: UID, Hotmail:
son alınan tarih) — aynı mesajı iki kez indirmez.

## 4) Sorgula

```powershell
.\.venv\Scripts\python -m mailfetch stats                       # hesap başına özet
.\.venv\Scripts\python -m mailfetch list --unread --limit 20    # okunmamışlar
.\.venv\Scripts\python -m mailfetch list --account creative
.\.venv\Scripts\python -m mailfetch search "invoice"             # konu/gövde/gönderende ara
```

`mail.db` düz SQLite — DB Browser for SQLite gibi bir araçla da açıp
sorgulayabilirsin.

## Yapı

```
mailfetch/
  config.py        # accounts.json + .env okuma, secret çözümleme
  models.py         # kaynaktan bağımsız Message modeli
  store.py           # SQLite: mesajlar + hesap başına senkron durumu (UID/tarih)
  runner.py          # hesapları paralel çeken thread havuzu
  sources/
    base.py           # Source arayüzü + ortak metin yardımcıları
    gmail_imap.py      # Gmail — IMAP + uygulama şifresi, UID tabanlı artımlı çekim
    graph.py            # Hotmail — Microsoft Graph, OAuth device-code + token cache
  __main__.py         # CLI (check / auth / fetch / list / search / stats)
accounts.json       # gerçek hesap listesi (gitignore'da)
accounts.example.json  # şablon
.env                 # gerçek gizli değerler (gitignore'da)
.env.example          # şablon
.tokens/             # Graph OAuth token cache'i (gitignore'da)
mail.db               # SQLite veritabanı (gitignore'da)
```

## Gmail API'ye ne zaman geçilir

IMAP; başlık/gövde/gönderen arama ve okundu durumu için yeterli. Etiket
yönetimi, `history.list` ile delta senkron, ya da push bildirimi (Pub/Sub
watch) gerekirse Gmail API'ye geçmek gerekir — o zaman tek Google Cloud
projesi + tek OAuth client yeter, 5 hesap için consent akışını ayrı ayrı
çalıştırıp 5 token dosyası saklanır. Not: consent screen "Testing"
durumundayken kısıtlı kapsamlarda refresh token 7 günde düşer; production'a
alınması gerekir. Bu yüzden şimdilik IMAP tercih edildi.
