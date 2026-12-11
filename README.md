# Kişisel Fırsat Avcısı 🎯

Kişisel alışveriş için gerçekten almayı hak eden indirimleri yakalayan,
hafif ve kararlı fırsat botu. Tarayıcı motoru kullanmaz; yalnızca
`requests` ile çalışır, Render'ın 512 MB sınırında rahatça koşar.

## Nasıl çalışır?

1. **Kaynaklar:** DonanımHaber Sıcak Fırsatlar (forum + RSS), Akakçe
   fiyat düşenler, Amazon TR günün fırsatları ve `/ekle` ile eklediğin
   özel ürün kelimeleri (Akakçe, Trendyol, Amazon, N11, Pazarama'da aranır).
2. **Yerel ön eleme:** Kılıf, ekran koruyucu, kablo gibi aksesuar ve
   ıvır zıvır başlıklar, yenilenmiş/teşhir/outlet ve yurt dışı ilanlar elenir.
3. **Groq kalite denetimi:** `llama-3.3-70b-versatile` (yedek modeller
   otomatik denenir) her adayı denetler; sahte indirimleri ("önce bindir
   sonra indir") eleyip yalnızca piyasa ortalamasının gerçekten altında,
   fiyat/performans oranı yüksek fırsatları onaylar ve neden alınması
   gerektiğini tek cümleyle özetler. AI kapalıyken yerel eşik devreye girer.
4. **Tekli kart:** Onaylanan her fırsat anında tek kart olarak gider;
   aynı ürün aynı fiyattan tekrar atılmaz (`gonderilen_firsatlar.json`).

```
🔥 ALINMASI GEREKEN FIRSAT!
📦 Ürün: ...
💰 Fiyat: ... TL (Piyasa Ortalaması: ~... TL)
💡 Neden Alınır?: ...
🛒 Satın Al: <doğrudan link + inline buton>
```

## Telegram komutları

Yalnızca `TELEGRAM_CHAT_ID` hesabından komut kabul edilir:

| Komut | Açıklama |
|---|---|
| `/ekle <ürün adı>` | Özellikle takip etmek istediğin ürünü ekle (örn. `/ekle RTX 5070`, `/ekle Samsung A57`) |
| `/liste` | Özel takip listen ve son fiyatlar |
| `/sil <no>` | Listeden ürün sil |
| `/tara` | Beklemeden hemen taze fırsatları tara |
| `/sifirla` | Gönderilen fırsat hafızasını temizle |

## Kurulum

```bash
pip install -r requirements.txt
cp .env.example .env   # TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, GROQ_API_KEY
python telegram_bot.py          # bot + canlı fırsat döngüsü
python firsat_avcisi.py --tur   # tek seferlik tarama turu
python firsat_avcisi.py --canli # sürekli döngü (komutsuz çalıştırma)
```

> Telegram botu kullanıcıya ilk mesajı atamaz; botla bir kez `/start`
> yazman gerekir.

## Render.com (ücretsiz Web Service)

`render_runner.py` botu thread'de çalıştırır ve `PORT` üzerinden
Flask sağlık sunucusu sunar (`/` → `Bot Aktif`).

- Build Command: `./render-build.sh` (yalnızca pip kurulumu)
- Start Command: `python render_runner.py`
- Environment: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `GROQ_API_KEY`
  (`PORT` Render tarafından otomatik atanır)

Ücretsiz katman 15 dakika hareketsizlikte uyur; uyanık tutmak için
harici bir ping hizmetiyle kök adresi 5 dakikada bir çağırın.

## GitHub Actions

`.github/workflows/fiyat_takip.yml` her 30 dakikada bir tek tur
çalıştırır ve `gonderilen_firsatlar.json` + `takip_listesi.json`
dosyalarını repoya geri commit eder. Secret'lar:
`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `GROQ_API_KEY`.

## Dosyalar

| Dosya | Görev |
|---|---|
| `firsat_avcisi.py` | Tarama motoru, Groq denetimi, dedup, canlı döngü |
| `magaza_tarayici.py` | Requests tabanlı hafif kaynak adaptörleri |
| `telegram_bot.py` | Komut dinleyici + canlı döngü başlangıcı |
| `bildirim.py` | Telegram gönderimi ve fırsat kartı |
| `ayarlar.py` | `.env`, yollar, JSON yardımcıları |
| `render_runner.py` | Render giriş noktası (bot thread + Flask) |
| `render-build.sh` | Render build adımı (pip kurulumu) |
| `takip_listesi.json` | `/ekle` ile eklenen ürünler |
| `gonderilen_firsatlar.json` | Gönderilmiş fırsat hafızası (tekrar engeli) |
