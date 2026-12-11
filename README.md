# Teknoloji Fırsat Botu

Türkiye'deki e-ticaret sitelerini düzenli aralıklarla tarayan, gerçek fiyat
düşüşlerini ayıklayan ve Telegram'dan bildiren tam otonom fiyat takip sistemi.

**Taranan kaynaklar:** Akakçe, Cimri, Amazon TR, Hepsiburada, Trendyol, İtopya.

## Nasıl çalışır?

1. `takip_listesi.json` içindeki ürün URL'leri ve arama kelimeleri okunur.
2. Playwright/Chromium ve gerçekçi tarayıcı başlıklarıyla siteler taranır.
3. Başlığında kılıf, ekran koruyucu, boş kutu, teşhir, yenilenmiş, outlet,
   ikinci el, replika, uyumlu/yan sanayi gibi ifadeler geçen ilanlar elenir.
4. Groq `llama-3.3-70b-versatile` modeli adayları son kez denetler; AI'ya
   ulaşılamazsa yerel yasaklı kelime filtresi devreye girer.
5. En düşük gerçek ürün fiyatı, `fiyat_gecmisi.json` içindeki kendi geçmişiyle
   karşılaştırılır. Mağazanın şişirdiği "eski fiyat" değil, **geçmişin en
   düşük fiyatı** referans alınır.
6. `MIN_INDIRIM_ORANI` kadar yeni dip veya hedef fiyat altı yakalanırsa
   Telegram'a ürün, eski/yeni fiyat, indirim yüzdesi, mağaza ve doğrudan
   satın alma linki gönderilir.

## Kurulum

```bash
cd teknoloji-firsat-botu
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium
```

`.env.example` dosyasını `.env` olarak kopyalayıp doldurun:

```env
TELEGRAM_BOT_TOKEN=...
TELEGRAM_CHAT_ID=...
GROQ_API_KEY=...
```

> Not: Bir Telegram botu kullanıcıya ilk mesajı atamaz. Botla bir kez
> `/start` yazmanız gerekir; aksi halde Telegram "chat not found" döner.

## Kullanım

```bash
# Örnek tarama: ilk ürünü gerçek sitelerden tarar, terminale yazar
python fiyat_takip.py --test

# Tüm listeyi tarar ve Telegram'a bildirir
python fiyat_takip.py --cron

# Bildirim atmadan tüm listeyi tarar
python fiyat_takip.py --bildirim-yok

# Telegram uzaktan kumanda botu (açılışta canlı akış otomatik başlar)
python telegram_bot.py

# Canlı akışı açmadan sadece komut dinle
python telegram_bot.py --canlisiz

# Geniş kategori havuzuyla 7/24 canlı döngü (tek seferlik program)
python fiyat_takip.py --canli

# Canlı taramayı tek tur çalıştır (test)
python fiyat_takip.py --canli-tur
```

### Telegram komutları

| Komut | Açıklama |
|---|---|
| `/baslat` | Geniş canlı tarama akışını arka planda başlat (7/24) |
| `/durdur` | Canlı akışı duraklat |
| `/ekle <link, ürün adı veya kategori> [hedef fiyat]` | Ürün/kelime/kategori takibi |
| `/liste` | Takip listesi, son fiyatlar ve **ürün linkleri** |
| `/trend` | Türkiye'de trend olan teknoloji ürünlerini göster, yenilerini takibe al |
| `/sil <no>` | Listeden ürün çıkarır |
| `/tara` | Beklemeden hemen tara (fırsatlar tek tek gelir) |
| `/durum` | Takip sayısı, canlı akış durumu ve son güncelleme |
| `/yardim` | Komut listesi |

Örnekler:

```text
/ekle RTX 4070 ekran kartı
/ekle AirPods Pro 2 15000
/ekle https://www.trendyol.com/... 45000
/ekle Ekran Kartları
/ekle M.2 SSD
/ekle Amazon TR Günün Fırsatları
```

Komutsuz da yazabilirsiniz: `iPhone 16 Pro Max` göndermek ürünü,
`Ekran Kartları` göndermek kategoriyi takibe alır.

## Canlı tekli mesaj akışı

- Bot açıldığında geniş tarama **kendiliğinden başlar** ve `while True`
  döngüsüyle kategorileri/satıcıları sırayla gezer; `/durdur` duraklatır,
  `/baslat` sürdürür.
- Bulunan her fırsat **yakalandığı anda tek bir şık kart** olarak gider;
  toplu liste mesajı gönderilmez. Mesajlar arası **1,5-2 saniye** bekleme
  flood korumasını sağlar.
- Aynı ürün aynı fiyattan (veya daha yükseğinden) tekrar atılmaz; kayıt
  `fiyat_gecmisi.json` içindedir. Yalnızca ilk görülen fırsat veya
  bildirilen fiyattan daha düşük yeni fiyat tekli kart olarak gönderilir.
- Geniş havuz: Ekran Kartları, Gaming Laptoplar, Akıllı Telefonlar,
  Bluetooth Kulaklıklar, Oyun Konsolları, M.2 SSD, Akıllı Saatler,
  Akakçe İndirimli Ürünler ve Amazon TR Günün Fırsatları. Yeni kategori
  için `/ekle <kategori adı>` yeterlidir.
- **Trend telefon modelleri:** Fiyatı düşen telefon modelleri (Akıllı
  Telefonlar kategorisinden) 6 saatte bir, günde en fazla 3,
  toplamda en fazla 12 model olarak otomatik takibe alınır
  (`TREND_TELEFON_*` ayarları). Aynı modelin renk/depolama
  varyantları tek model sayılır.
- **Yüksek indirim alarmı:** `%YUKSEK_INDIRIM_ORANI` (varsayılan %20)
  ve üzeri düşüşlerde mesaj `🚨 YÜKSEK İNDİRİM ALARMI` kartı olarak
  özel biçimde gider; fiyat son bildirilenden daha da düştüyse
  soğuma süresi bu kart için uygulanmaz.

## B2B Telefoncu Al-Sat Radarı

Takip listesi yalnızca yüksek ticari değerli sıfır telefonlardan oluşur:
iPhone 13/14/15/15 Pro Max/16 Pro/16 Pro Max, Samsung Galaxy
S23/S24 Ultra/A55/A35, Xiaomi Redmi Note 13 Pro/14, Poco X7 Pro/F6.

- **Kâr kapısı:** Kart yalnızca dip fiyat piyasa ortalamasının en az
  %10 altında **veya** net 1.500 TL+ al-sat kârı bırakıyorsa gider
  (`B2B_MIN_AVANTAJ_ORANI`, `B2B_MIN_KAR_TL`).
- **Garanti rozeti:** Groq başlığı analiz edip rozet ekler:
  `✅ TR Distribütör Garantili (Sıfır)` veya `⚠️ İthalatçı Garantili`.
  Yenilenmiş/teşhir/outlet/yurt dışı/replika ilanlar elenir.
- **Abonelik:** Fırsat kartları admin + `VIP_KANAL_ID` kanalı +
  `aboneler.json` içindeki aktif abonelere aynı anda gider.
  Admin komutları: `/abone_ekle <telegram_id> <gun>`, `/abone_sil`,
  `/aboneler`. Not: Render'da `aboneler.json` kalıcı disk olmadığı
  için redeploy'da sıfırlanabilir; kalıcı kanal için `VIP_KANAL_ID`
  ortam değişkenini kullanın.
- **2. El & Takas Eksperi (`/hesapla`):** Abone cihaz bilgisini
  doğrudan yazar (örn. `iPhone 13 128GB pil 84 ekran değişen var`);
  bot takip geçmişindeki sıfır dip fiyattan esnaf alış / vitrin
  satış / net kâr tablosu ve kontrol listesi sunar.
- **İlan Üretici (`/ilan`):** `/ilan iPhone 14 Pro 256GB Mor pil 90
  kutulu hatasız TR 48.500 TL` komutu Sahibinden/Dolap başlığı +
  açıklaması ve Instagram/WhatsApp satış metni üretir.

Son token TL eki, ondalık ayraç veya 10.000+ değer taşıyorsa hedef fiyat
sayılır. Böylece "RTX 4070" gibi model numaraları yanlışlıkla hedef olmaz.

## Otomatik trend takibi

Bot, Türkiye'de fiyatı düşen popüler teknoloji ürünlerini kendisi bulur ve
**ürün linkiyle** takip listesine ekler (elle bir şey yazmanız gerekmez).

- **Kapsam:** ekran kartı, işlemci, cep telefonu, laptop, bluetooth kulaklık,
  tablet, akıllı saat, televizyon, monitör, SSD, RAM ve benzeri teknoloji
  kategorileri.
- **Kaynak:** Akakçe "Son Yakalanan İndirimler" akışı + kategori sayfalarındaki
  "Fiyatı Düşen ..." blokları. Ürünün Akakçe sayfası takibe alınır; fiyat ve
  satıcı bilgisi oradan, doğrudan satın alma linki ise en ucuz teklifin
  mağazasından gelir.
- **Sıklık:** En fazla `TREND_ARALIK_SAAT` (varsayılan 12 saat) aralıkla
  kontrol edilir, günde en fazla `TREND_GUNLUK_EKLEME` (6) yeni ürün eklenir,
  trend kaynaklı toplam ürün `TREND_MAKS_TAKIP` (20) ile sınırlıdır.
- **Çeşitlilik:** Aynı partide her kategoriden en fazla bir ürün eklenir.
- **Tekrar yok:** Daha önce eklenmiş veya sizin sildiğiniz bir trend ürün bir
  daha otomatik eklenmez (kayıt: `trend_durumu.json`).

```bash
# Trendleri hemen kontrol et ve yenilerini takibe al
python fiyat_takip.py --trend

# 12 saat beklemeden zorla kontrol et
python fiyat_takip.py --trend --trend-zorla

# Trend eklemeden sadece tara
python fiyat_takip.py --cron --trend-yok
```

`python fiyat_takip.py --cron` çalıştığında trend kontrolü kendiliğinden
yapılır; yeni ürün eklenirse Telegram'a linkiyle birlikte haber verilir.

## 7/24 ücretsiz bulut otomasyonu

`.github/workflows/fiyat_takip.yml` her 30 dakikada bir çalışır ve
`fiyat_gecmisi.json` dosyasını repoya geri commit eder.

**Önemli:** GitHub yalnızca **repo kökündeki** `.github/workflows/` klasörünü
okur. Bu projeyi ayrı bir repo yapın (klasörü repo kökü olarak kullanın) veya
workflow dosyasını repo köküne kopyalayın.

1. GitHub'da yeni bir repo oluşturup bu klasörü push edin.
2. **Settings → Secrets and variables → Actions** bölümüne ekleyin:
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`
   - `GROQ_API_KEY`
3. **Actions** sekmesinden workflow'u bir kez `Run workflow` ile çalıştırın.
4. Repo **Settings → Actions → General → Workflow permissions** kısmında
   "Read and write permissions" seçili olsun.

Zamanlanmış workflow'lar yalnızca varsayılan dalda çalışır; değişiklikleri
`main`/`master` dalına push edin.

## Render.com (ücretsiz Web Service) üzerinde 7/24 çalıştırma

`render_runner.py` Telegram botunu (komut dinleyici + canlı akış) bir
thread'de çalıştırır ve Render'ın istediği HTTP sunucusunu `PORT`
üzerinden sunar (`/` ve `/health` adresleri `Bot Aktif` döner).

1. [render.com](https://render.com) hesabınızla GitHub'ı bağlayın.
2. **New → Web Service** deyip bu repoyu (`teknoloji-firsat-botu`) seçin
   (veya **New → Blueprint** ile kökteki `render.yaml` dosyasını kullanın).
3. Ayarlar:
   - Build Command: `./render-build.sh`
   - Start Command: `python render_runner.py`
   - Plan: **Free**
4. **Environment** bölümüne ekleyin: `TELEGRAM_BOT_TOKEN`,
   `TELEGRAM_CHAT_ID`, `GROQ_API_KEY` (değerleri `.env` dosyasındaki gibi).
   `PORT` değişkenini Render otomatik atar, elle yazmayın.
5. Servis açılınca adres `https://<servis>.onrender.com/` olur;
   tarayıcıda `Bot Aktif` görmelisiniz.

> **Ücretsiz katman notu:** Render ücretsiz Web Service, 15 dakika
> hareketsizlikte uyur. Uyumaması için ücretsiz bir harici ping
> hizmetiyle (UptimeRobot gibi) her 5 dakikada bir kök adresi
> (`https://<servis>.onrender.com/`) çağırın. Chromium bellek kullanımı
> nedeniyle servis yeniden başlarsa bot döngüsü otomatik yeniden ayağa
> kalkar. Aynı anda yerel makinedeki botu da çalıştırmayın; aynı
> fırsat iki kez gelebilir.

## Dosyalar

| Dosya | Görev |
|---|---|
| `fiyat_takip.py` | Tarama motoru, indirim kararı, CLI |
| `magaza_tarayici.py` | Akakçe, Cimri, Amazon, Hepsiburada, Trendyol, İtopya adaptörleri |
| `ai_filtre.py` | Groq denetimi + yerel aldatıcı ilan filtresi |
| `trend_bulucu.py` | Türkiye'de trend ürünleri bulur ve otomatik takibe alır |
| `telegram_bot.py` | Uzaktan kumanda botu |
| `bildirim.py` | Telegram mesajları |
| `ayarlar.py` | `.env`, yollar, JSON okuma/yazma |
| `takip_listesi.json` | Takip edilen ürünler/kelimeler |
| `fiyat_gecmisi.json` | Fiyat geçmişi ve en düşük fiyat kayıtları |
| `trend_durumu.json` | Trend kontrol zamanı ve daha önce eklenen trend ürünler |
| `render_runner.py` | Render giriş noktası: bot thread'i + Flask sağlık sunucusu |
| `render-build.sh` | Render build komutu (pip + Playwright Chromium) |
| `render.yaml` | Render Blueprint tanımı (isteğe bağlı tek tık kurulum) |

## Notlar ve sınırlar

- Cimri ve Hepsiburada zaman zaman Cloudflare/güvenlik duvarı ile bot
  trafiğini engeller. Sistem bu durumda o siteyi atlar, diğerlerine devam
  eder; tarama durmaz.
- İtopya liste sayfası fiyatları JavaScript ile boş basar; sistem ürün
  sayfasındaki JSON-LD'den fiyat okumayı dener, stok dışı ürünü atlar.
- Siteleri yormamak için istekler arasında rastgele bekleme vardır.
  Kişisel/küçük ölçekli kullanım için tasarlanmıştır; sitelerin kullanım
  koşullarına ve robots kurallarına uymak kullanıcının sorumluluğundadır.
- İlk tarama yalnızca referans fiyat kaydeder; gerçek indirim bildirimi
  ikinci taramadan itibaren, geçmişe göre düşüş olduğunda gelir.
- `.env` asla commit edilmez; `.gitignore` bunu engeller.
