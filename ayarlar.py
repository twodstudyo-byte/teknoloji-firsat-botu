"""
Kişisel Fırsat Avcısı - merkezi yapılandırma ve yardımcılar.
Tüm yollar bu dosyanın bulunduğu klasöre göre çözülür.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
ENV_DOSYASI = BASE_DIR / ".env"
load_dotenv(ENV_DOSYASI, override=True)

TAKIP_DOSYASI = BASE_DIR / "takip_listesi.json"
GONDERILEN_DOSYASI = BASE_DIR / "gonderilen_firsatlar.json"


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
GROQ_YEDEK_MODELLER = [
    m.strip()
    for m in _metin(
        "GROQ_YEDEK_MODELLER",
        "qwen/qwen3.8-27b,openai/gpt-oss-120b,openai/gpt-oss-20b",
    ).split(",")
    if m.strip()
]

# Canlı turlar arası bekleme (saniye).
TARAMA_ARALIK_SN = _sayi("TARAMA_ARALIK_SN", 300.0)
# Bir siteden alınacak en fazla aday sayısı.
SITE_BASINA_ADAY = int(_sayi("SITE_BASINA_ADAY", 8))
# İstekler arası rastgele bekleme aralığı (saniye).
TARAMA_BEKLEME_MIN = _sayi("TARAMA_BEKLEME_MIN", 1.2)
TARAMA_BEKLEME_MAX = _sayi("TARAMA_BEKLEME_MAX", 3.2)
# Groq yokken yerel kabul için asgari avantaj (%).
LOKAL_MIN_AVANTAJ = _sayi("LOKAL_MIN_AVANTAJ", 15.0)
# Tekli kartlar arası bekleme aralığı (saniye).
BILDIRIM_ARASI_MIN = _sayi("BILDIRIM_ARASI_MIN", 1.5)
BILDIRIM_ARASI_MAX = _sayi("BILDIRIM_ARASI_MAX", 2.0)

VERI_KILIDI = threading.RLock()


def log(mesaj: str) -> None:
    saat = datetime.now().strftime("%H:%M:%S")
    print(f"[{saat}] {mesaj}", flush=True)


def json_oku(yol, varsayilan):
    with VERI_KILIDI:
        try:
            with open(yol, "r", encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return varsayilan
        except (json.JSONDecodeError, OSError) as hata:
            log(f"UYARI: {yol} okunamadı ({hata}); varsayılan kullanılıyor.")
            return varsayilan


def json_yaz(yol, veri) -> None:
    with VERI_KILIDI:
        gecici = str(yol) + ".tmp"
        with open(gecici, "w", encoding="utf-8") as f:
            json.dump(veri, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(gecici, yol)


def takip_listesi_oku() -> list[dict]:
    veri = json_oku(TAKIP_DOSYASI, [])
    if isinstance(veri, dict):
        veri = veri.get("urunler", [])
    return veri if isinstance(veri, list) else []


def gonderilen_oku() -> dict:
    veri = json_oku(GONDERILEN_DOSYASI, {})
    if not isinstance(veri, dict) or not isinstance(veri.get("firsatlar"), dict):
        veri = {"son_guncelleme": None, "firsatlar": {}}
    return veri


def tl_formatla(fiyat: float, kurus: bool = False) -> str:
    if fiyat is None:
        return "-"
    metin = f"{fiyat:,.2f}" if kurus else f"{fiyat:,.0f}"
    metin = metin.replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{metin} TL"
