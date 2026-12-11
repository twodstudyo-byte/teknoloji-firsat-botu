"""
Merkezi yapılandırma ve küçük yardımcılar.

Tüm yollar bu dosyanın bulunduğu klasöre göre çözülür; böylece bot
hangi dizinden çalıştırılırsa çalıştırılsın doğru .env ve JSON dosyalarını
kullanır.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
ENV_DOSYASI = BASE_DIR / ".env"

# Proje .env dosyası, kabuktan miras kalan değişkenlerden önce gelir.
# (Aksi halde eski bir TELEGRAM_BOT_TOKEN yanlışlıkla kullanılabilir.)
load_dotenv(ENV_DOSYASI, override=True)

TAKIP_DOSYASI = BASE_DIR / "takip_listesi.json"
GECMIS_DOSYASI = BASE_DIR / "fiyat_gecmisi.json"
TREND_DURUM_DOSYASI = BASE_DIR / "trend_durumu.json"
ABONELER_DOSYASI = BASE_DIR / "aboneler.json"


def _metin(ad: str, varsayilan: str = "") -> str:
    return (os.getenv(ad, varsayilan) or varsayilan).strip()


def _sayi(ad: str, varsayilan: float) -> float:
    try:
        return float(_metin(ad, str(varsayilan)))
    except (TypeError, ValueError):
        return varsayilan


TELEGRAM_BOT_TOKEN = _metin("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = _metin("TELEGRAM_CHAT_ID")
GROQ_API_KEY = _metin("GROQ_API_KEY")
GROQ_MODEL = _metin("GROQ_MODEL", "llama-3.3-70b-versatile")
# Hesapta birinci model yoksa sırayla denenecek modeller.
GROQ_YEDEK_MODELLER = [
    m.strip()
    for m in _metin(
        "GROQ_YEDEK_MODELLER",
        "qwen/qwen3.8-27b,openai/gpt-oss-120b,openai/gpt-oss-20b",
    ).split(",")
    if m.strip()
]

# Gerçek indirim sayılması için gereken en düşük düşüş yüzdesi.
MIN_INDIRIM_ORANI = _sayi("MIN_INDIRIM_ORANI", 4.0)
# Aynı ürün için bildirimler arasında en az bu kadar saat olmalı.
BILDIRIM_SOGUMA_SAATI = _sayi("BILDIRIM_SOGUMA_SAATI", 6.0)
# Siteleri yormamak için rastgele bekleme aralığı (saniye).
TARAMA_BEKLEME_MIN = _sayi("TARAMA_BEKLEME_MIN", 1.2)
TARAMA_BEKLEME_MAX = _sayi("TARAMA_BEKLEME_MAX", 3.2)
# Bir kelime aramasında her siteden en fazla kaç aday alınacak.
SITE_BASINA_ADAY = int(_sayi("SITE_BASINA_ADAY", 8))

# --- Trend ürün takibi (Türkiye'de fiyatı düşen popüler ürünler) ---
# Trend listesi en fazla bu sıklıkta yenilenir (saat).
TREND_ARALIK_SAAT = _sayi("TREND_ARALIK_SAAT", 12.0)
# Günde en fazla kaç yeni trend ürün takibe alınır.
TREND_GUNLUK_EKLEME = int(_sayi("TREND_GUNLUK_EKLEME", 6))
# Trend kaynaklı toplam takip ürünü üst sınırı.
TREND_MAKS_TAKIP = int(_sayi("TREND_MAKS_TAKIP", 20))
# Trend taramasında gezinilecek kategori sayısı.
TREND_KATEGORI_SAYISI = int(_sayi("TREND_KATEGORI_SAYISI", 10))
# "Trend" sayılması için asgari fiyat düşüş oranı (%).
TREND_MIN_DUSUS = _sayi("TREND_MIN_DUSUS", 3.0)
# Trend cep telefonu modelleri: kontrol aralığı (saat), günlük ekleme, toplam sınır.
TREND_TELEFON_ARALIK_SAAT = _sayi("TREND_TELEFON_ARALIK_SAAT", 6.0)
TREND_TELEFON_GUNLUK_EKLEME = int(_sayi("TREND_TELEFON_GUNLUK_EKLEME", 3))
TREND_TELEFON_MAKS_TAKIP = int(_sayi("TREND_TELEFON_MAKS_TAKIP", 12))
# Bu yüzde ve üzeri düşüş "yüksek indirim" sayılır; özel alarm kartı gider.
YUKSEK_INDIRIM_ORANI = _sayi("YUKSEK_INDIRIM_ORANI", 20.0)
# İlk kez görülen ürün: aktif indirimliyse veya kategori ortalaması
# altındaki en ucuz fiyatsa ikinci düşüşü beklemeden tekli kart gider.
ILK_GORULEN_BILDIRIM = int(_sayi("ILK_GORULEN_BILDIRIM", 1)) == 1

# --- B2B Telefoncu Al-Sat radarı ---
# Piyasa ortalamasının en az bu yüzde altında olma şartı.
B2B_MIN_AVANTAJ_ORANI = _sayi("B2B_MIN_AVANTAJ_ORANI", 10.0)
# Ya da en az bu net TL kâr şartı (ikisi de olmasa kart gönderilmez).
B2B_MIN_KAR_TL = _sayi("B2B_MIN_KAR_TL", 1500.0)
# VIP kanal/grup sohbet kimliği; fırsat kartları abonelerle birlikte
# bu kanala da gönderilir (boşsa yalnızca aboneler + admin).
VIP_KANAL_ID = _metin("VIP_KANAL_ID")

# --- Canlı akış (tekli mesajlar, sürekli döngü) ---
# Tam turlar arası bekleme (saniye).
CANLI_TUR_ARASI_SN = _sayi("CANLI_TUR_ARASI_SN", 60.0)
# Kategori başına bir turda gönderilecek azami fırsat sayısı.
CANLI_KATEGORI_MAKS = int(_sayi("CANLI_KATEGORI_MAKS", 3))
# Tekli ürün mesajları arası bekleme aralığı (saniye, flood koruması).
BILDIRIM_ARASI_MIN = _sayi("BILDIRIM_ARASI_MIN", 1.5)
BILDIRIM_ARASI_MAX = _sayi("BILDIRIM_ARASI_MAX", 2.0)

# JSON dosyalarına aynı anda yazmayı engelleyen kilit.
VERI_KILIDI = threading.RLock()


def log(mesaj: str) -> None:
    """Zaman damgalı, Türkçe karakterlere uygun konsol günlüğü."""
    saat = datetime.now().strftime("%H:%M:%S")
    print(f"[{saat}] {mesaj}", flush=True)


def json_oku(yol: Path, varsayilan):
    """Bozuk/eksik JSON dosyasında varsayılanı döndürür."""
    with VERI_KILIDI:
        try:
            with yol.open("r", encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return varsayilan
        except (json.JSONDecodeError, OSError) as hata:
            log(f"UYARI: {yol.name} okunamadı ({hata}); varsayılan kullanılıyor.")
            return varsayilan


def json_yaz(yol: Path, veri) -> None:
    """Atomik yazma: yarım kalan dosya bırakmaz."""
    with VERI_KILIDI:
        gecici = yol.with_suffix(yol.suffix + ".tmp")
        with gecici.open("w", encoding="utf-8") as f:
            json.dump(veri, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(gecici, yol)


def takip_listesi_oku() -> list[dict]:
    veri = json_oku(TAKIP_DOSYASI, [])
    if isinstance(veri, dict):
        veri = veri.get("urunler", [])
    return veri if isinstance(veri, list) else []


def fiyat_gecmisi_oku() -> dict:
    veri = json_oku(GECMIS_DOSYASI, {})
    if not isinstance(veri, dict) or "urunler" not in veri:
        veri = {"son_guncelleme": None, "urunler": {}}
    if not isinstance(veri.get("urunler"), dict):
        veri["urunler"] = {}
    return veri


def tl_formatla(fiyat: float, kurus: bool = False) -> str:
    """12345.6 -> '12.345,60 TL' (Türk fiyat biçimi)."""
    if fiyat is None:
        return "-"
    if kurus:
        metin = f"{fiyat:,.2f}"
    else:
        metin = f"{fiyat:,.0f}"
    metin = metin.replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{metin} TL"
