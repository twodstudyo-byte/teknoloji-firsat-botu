"""
Kişisel Fırsat Avcısı - hafif, tarayıcısız fırsat motoru.

Kaynaklar: DonanımHaber Sıcak Fırsatlar (forum + RSS), Akakçe fiyat
düşenler, Amazon TR günün fırsatları ve /ekle ile eklenen özel
kelimeler. Her aday Groq kalite denetiminden geçer; onaylanan
fırsatlar tekli kart olarak Telegram'a atılır ve
gonderilen_firsatlar.json hafızasında saklanır (tekrar yok).

Kullanım:
    python firsat_avcisi.py --tur     # tek tur tara ve gönder
    python firsat_avcisi.py --canli   # sürekli döngü
    python firsat_avcisi.py           # varsayılan: tek tur
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import statistics
import sys
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urljoin

import feedparser
from bs4 import BeautifulSoup

from ayarlar import (
    BILDIRIM_ARASI_MAX,
    BILDIRIM_ARASI_MIN,
    GONDERILEN_DOSYASI,
    GROQ_API_KEY,
    GROQ_MODEL,
    GROQ_YEDEK_MODELLER,
    LOKAL_MIN_AVANTAJ,
    TAKIP_DOSYASI,
    TARAMA_ARALIK_SN,
    gonderilen_oku,
    json_yaz,
    log,
    takip_listesi_oku,
    tl_formatla,
)
from bildirim import firsat_karti, telegram_gonder
from magaza_tarayici import _norm as _magaza_norm
from magaza_tarayici import (
    Urun,
    akakce_son_indirimler,
    amazon_firsatlari,
    fiyat_ayikla,
    istek,
    kelime_ara,
    url_tara,
)

TARAMA_KILIDI = threading.Lock()

# Açık aksesuar/ıvır zıvır ve sahte ilan ifadeleri (yerel ön eleme).
SUPHELI_KELIMELER = [
    "kılıf", "kilif", "ekran koruyucu", "ekran filmi", "cam filmi",
    "kablo", "şarj kablosu", "sarj kablosu", "silikon uç", "temizleme",
    "stand", "tutucu", "tripod", "boyun askısı", "telefon askısı",
    "boş kutu", "bos kutu", "sadece kutu", "teşhir", "teshir",
    "yenilenmiş", "yenilenmis", "outlet", "replika", "yurt dışı",
    "yurt disi", "ikinci el", "2. el", "pullu", "sticker",
    "magnetik şarj", "kablosuz şarj pedi",
]

DH_FORUM_URL = "https://forum.donanimhaber.com/sicak-firsatlar--f193"
DH_RSS_URL = "https://www.donanimhaber.com/rss/tum/"


def simdi() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _supheli_mi(baslik: str) -> bool:
    metin = " " + re.sub(r"\s+", " ", (baslik or "").casefold()) + " "
    return any(k in metin for k in SUPHELI_KELIMELER)


_IMZA_ATLA = {"geforce", "oc", "edition", "gddr7", "gddr6", "bit", "ekran", "kartı", "kart"}


def _model_imzasi(baslik: str) -> str:
    """Model imzası: ilk anlamlı tokenlar (boyut/bit/gb atlanır, Ti korunur)."""
    parcalar: list[str] = []
    for token in _magaza_norm(baslik).split():
        if token in _IMZA_ATLA or re.fullmatch(r"\d+(gb|tb|bit|mhz)", token):
            continue
        parcalar.append(token)
        if len(parcalar) >= 5:
            break
    return " ".join(parcalar)


def _baslik_anahtari(baslik: str) -> str:
    tablo = str.maketrans("çğıöşüâîû", "cgiosuaiu")
    norm = re.sub(r"[^a-z0-9]+", " ", (baslik or "").casefold().translate(tablo)).strip()
    return hashlib.md5(norm.encode("utf-8")).hexdigest()[:12]


# ---------------------------------------------------------------------------
# Kaynaklar
# ---------------------------------------------------------------------------

def dh_forum_firsatlari() -> list[Urun]:
    html = istek(DH_FORUM_URL)
    soup = BeautifulSoup(html, "html.parser")
    urunler: list[Urun] = []
    gorulen: set[str] = set()
    for a in soup.select('a[href^="/"]'):
        href = a.get("href") or ""
        if not re.search(r"--\d+$", href):
            continue
        baslik = re.sub(r"\s+", " ", a.get_text(" ", strip=True)).strip()
        if len(baslik) < 25 or href in gorulen:
            continue
        gorulen.add(href)
        if "TL" not in baslik.upper() and "₺" not in baslik:
            continue
        fiyat = fiyat_ayikla(baslik)
        if not fiyat:
            continue
        urunler.append(
            Urun(
                site="DonanımHaber",
                baslik=baslik,
                fiyat=fiyat,
                link=urljoin("https://forum.donanimhaber.com", href),
                magaza="DH Sıcak Fırsatlar",
            )
        )
        if len(urunler) >= 30:
            break
    return urunler


def dh_rss_firsatlari() -> list[Urun]:
    feed = feedparser.parse(istek(DH_RSS_URL))
    urunler: list[Urun] = []
    for kayit in feed.entries:
        baslik = re.sub(r"\s+", " ", str(kayit.get("title") or "")).strip()
        ozet = re.sub(r"<[^>]+>", " ", str(kayit.get("summary") or ""))
        if "TL" not in (baslik + ozet).upper() and "₺" not in (baslik + ozet):
            continue
        fiyat = fiyat_ayikla(f"{baslik} {ozet}")
        if not baslik or not fiyat:
            continue
        urunler.append(
            Urun(
                site="DonanımHaber",
                baslik=baslik,
                fiyat=fiyat,
                link=str(kayit.get("link") or ""),
                magaza="DH Haber",
            )
        )
    return urunler


def _kaynak_adi(fn) -> str:
    return fn.__name__.replace("_", " ")


# ---------------------------------------------------------------------------
# Groq kalite denetimi
# ---------------------------------------------------------------------------

def _json_ayikla(metin: str) -> dict | None:
    metin = re.sub(r"^```(?:json)?\s*", "", (metin or "").strip())
    metin = re.sub(r"\s*```$", "", metin)
    try:
        return json.loads(metin)
    except (json.JSONDecodeError, TypeError):
        pass
    bas, son = metin.find("{"), metin.rfind("}")
    if bas != -1 and son > bas:
        try:
            return json.loads(metin[bas : son + 1])
        except (json.JSONDecodeError, TypeError):
            return None
    return None


def _yerel_onay(adaylar: list[Urun]) -> list[tuple[Urun, str]]:
    onayli: list[tuple[Urun, str]] = []
    for u in adaylar:
        if u.piyasa_ort and u.piyasa_ort > u.fiyat:
            avantaj = (u.piyasa_ort - u.fiyat) / u.piyasa_ort * 100.0
            if avantaj >= LOKAL_MIN_AVANTAJ:
                onayli.append(
                    (
                        u,
                        f"Piyasa ortalaması ~{tl_formatla(u.piyasa_ort)} iken "
                        f"{tl_formatla(u.fiyat)}; %{avantaj:.0f} avantaj var.",
                    )
                )
    return onayli


def _avantaj(u: Urun) -> float:
    if u.piyasa_ort and u.piyasa_ort > u.fiyat:
        return (u.piyasa_ort - u.fiyat) / u.piyasa_ort * 100.0
    return 0.0


def _ai_denetle(adaylar: list[Urun]) -> list[tuple[Urun, str]]:
    """Groq ile kalite denetimi; AI yoksa yerel eşik devreye girer."""
    if not adaylar:
        return []
    if not GROQ_API_KEY:
        return _yerel_onay(adaylar)

    liste = [
        {
            "i": i,
            "baslik": u.baslik[:160],
            "fiyat": round(u.fiyat, 2),
            "piyasa_ort": round(u.piyasa_ort, 2) if u.piyasa_ort else 0,
            "kaynak": u.site,
        }
        for i, u in enumerate(adaylar)
    ]
    istem = (
        "Sen Türkiye'de gerçekten alınmaya değer teknoloji fırsatlarını "
        "seçen titiz bir denetçisin. Kullanıcının aradığı şey: gerçekten "
        "indirimli, fiyat/performans oranı yüksek, kişisel alışveriş için "
        "alınmaya değer ürünler.\n\n"
        "SADECE şu koşullara uyanları onayla:\n"
        "- Gerçek ürün (kılıf, ekran koruyucu, kablo, aksesuar, ıvır zıvır DEĞİL)\n"
        "- Sahte indirim değil: önce bindirip sonra indirme yok; fiyat, "
        "piyasa_ort değerinin gerçekten altında olmalı (piyasa_ort 0 ise "
        "kendi model bilginle gerçek piyasa fiyatını tahmin et; emin "
        "değilsen onaylama)\n"
        "- Avantaj belirgin olmalı (kabaca %10+ altı ya da bariz kaçırılmayacak fırsat)\n"
        "- Başlıkla fiyat tutarlı; yemleme/aldatıcı ilan değil\n\n"
        "Adaylar (JSON):\n"
        + json.dumps(liste, ensure_ascii=False)
        + "\n\nYanıtı SADECE şu JSON biçiminde ver:\n"
        '{"onaylanan":[0,2],"nedenler":{"0":"tek kısa cümle alınma nedeni"}}\n'
        "Her onaylanan için nedenler içinde tek cümlelik gerekçe yaz."
    )

    try:
        from groq import Groq

        istemci = Groq(api_key=GROQ_API_KEY, timeout=40.0)
        modeller = [GROQ_MODEL] + [m for m in GROQ_YEDEK_MODELLER if m and m != GROQ_MODEL]
        veri: dict | None = None
        son_hata: Exception | None = None
        for model in modeller:
            for json_modu in (True, False):
                try:
                    parametreler = {
                        "model": model,
                        "messages": [
                            {"role": "system", "content": "Yalnızca geçerli JSON döndürürsün."},
                            {"role": "user", "content": istem},
                        ],
                        "temperature": 0,
                        "max_tokens": 1200,
                    }
                    if json_modu:
                        parametreler["response_format"] = {"type": "json_object"}
                    yanit = istemci.chat.completions.create(**parametreler)
                    ham = (yanit.choices[0].message.content or "").strip()
                    veri = _json_ayikla(ham) if ham else None
                    if veri is not None:
                        break
                except Exception as hata:
                    son_hata = hata
                    metin_h = str(hata).lower()
                    if any(x in metin_h for x in ("invalid api key", "unauthorized", "401")):
                        raise
                    if json_modu and ("json" in metin_h or "response_format" in metin_h):
                        continue
                    log(f"Groq {model} hatası: {str(hata)[:140]}")
                    break
            if veri is not None:
                break
        if veri is None:
            raise son_hata or ValueError("AI boş yanıt döndü")

        nedenler = veri.get("nedenler") or {}
        if not isinstance(nedenler, dict):
            nedenler = {}
        indeksler = veri.get("onaylanan") or []
        if isinstance(indeksler, int):
            indeksler = [indeksler]
        sonuc: list[tuple[Urun, str]] = []
        for i in indeksler:
            try:
                i = int(i)
            except (TypeError, ValueError):
                continue
            if not (0 <= i < len(adaylar)):
                continue
            u = adaylar[i]
            if _supheli_mi(u.baslik):
                continue
            # Piyasa ortalaması biliniyorsa en az %5 avantaj şartı (sahte indirim kalkanı).
            if u.piyasa_ort and u.piyasa_ort > u.fiyat and _avantaj(u) < 5:
                continue
            if u.piyasa_ort and u.piyasa_ort <= u.fiyat:
                continue
            neden = str(nedenler.get(str(i)) or nedenler.get(i) or "").strip()
            if not neden:
                neden = "Piyasa ortalamasının belirgin altında, alınmaya değer bir fiyat."
            if u not in [x[0] for x in sonuc]:
                sonuc.append((u, neden[:200]))
        sonuc.sort(key=lambda p: p[0].fiyat)
        return sonuc
    except Exception as hata:
        log(f"UYARI: Groq denetimi yapılamadı ({hata}); yerel filtre devrede.")
        return _yerel_onay(adaylar)


# ---------------------------------------------------------------------------
# Tarama turu
# ---------------------------------------------------------------------------

def _adaylari_topla() -> list[Urun]:
    adaylar: list[Urun] = []

    for fn, etiket in [
        (dh_forum_firsatlari, "DH Sıcak Fırsatlar"),
        (dh_rss_firsatlari, "DH RSS"),
        (akakce_son_indirimler, "Akakçe düşenler"),
        (amazon_firsatlari, "Amazon günün fırsatları"),
    ]:
        try:
            bulunan = fn()
            log(f"  ↳ {etiket}: {len(bulunan)} aday")
            adaylar.extend(bulunan)
        except Exception as hata:
            log(f"  ↳ {etiket}: atlandı ({str(hata)[:130]})")
        time.sleep(random.uniform(0.5, 1.2))

    # Özel takip kelimeleri / linkleri
    takip = takip_listesi_oku()
    degisti = False
    for item in takip:
        deger = str(item.get("deger") or "")
        try:
            if item.get("tip") == "url":
                u = url_tara(deger)
                adaylar.append(u)
                if item.get("son_fiyat") != u.fiyat:
                    item["son_fiyat"] = u.fiyat
                    item["son_magaza"] = u.magaza
                    item["son_link"] = u.link
                    degisti = True
                log(f"  ↳ Takip linki okundu: {tl_formatla(u.fiyat)} · {deger[:60]}")
            else:
                bulunan = kelime_ara(deger)
                if bulunan:
                    # Piyasa medyanı model imzasına göre: Ti/Ultra gibi
                    # üst modeller normal modelin medyanını şişirmesin.
                    gruplar: dict[str, list[Urun]] = {}
                    for x in bulunan:
                        gruplar.setdefault(_model_imzasi(x.baslik), []).append(x)
                    for grup in gruplar.values():
                        if len(grup) >= 2:
                            medyan = statistics.median([x.fiyat for x in grup])
                            for x in grup:
                                if not x.piyasa_ort:
                                    x.piyasa_ort = medyan
                    adaylar.extend(bulunan)
                    en_ucuz = bulunan[0]
                    if item.get("son_fiyat") != en_ucuz.fiyat:
                        item["son_fiyat"] = en_ucuz.fiyat
                        item["son_magaza"] = en_ucuz.magaza
                        item["son_link"] = en_ucuz.link
                        degisti = True
        except Exception as hata:
            log(f"  ↳ Takip öğesi atlandı ({deger[:50]}): {str(hata)[:120]}")
    if degisti:
        json_yaz(TAKIP_DOSYASI, takip)

    # Ön eleme: şüpheli başlıklar + fiyat aralığı + tekilleştirme
    temiz: list[Urun] = []
    gorulen: set[str] = set()
    for u in adaylar:
        if _supheli_mi(u.baslik):
            continue
        if not u.fiyat or not (200 <= u.fiyat <= 2_000_000) or not u.link:
            continue
        anahtar = u.link.rstrip("/").lower()
        if anahtar in gorulen:
            continue
        gorulen.add(anahtar)
        temiz.append(u)
    # Avantajı büyük ve ucuz olanlar önce (AI kotası için sırala).
    temiz.sort(key=lambda u: (-_avantaj(u), u.fiyat))
    return temiz[:25]


def tarama_turu(bildir: bool = True) -> dict:
    log("▶ Fırsat taraması başladı.")
    adaylar = _adaylari_topla()
    log(f"  Adaylar (ön eleme sonrası): {len(adaylar)}")

    onayli = _ai_denetle(adaylar)
    log(f"  AI onayı: {len(onayli)} fırsat")

    gonderilen = gonderilen_oku()
    kayitlar = gonderilen.setdefault("firsatlar", {})
    giden = 0
    gonderilen_imzalar: set[str] = set()
    for urun, neden in onayli:
        if giden >= 10:
            log("  ↳ Turluk kart limiti (10) doldu; kalanlar sonraki tura bırakıldı.")
            break
        anahtar = _baslik_anahtari(urun.baslik)
        onceki = kayitlar.get(anahtar)
        if onceki and urun.fiyat >= float(onceki.get("fiyat") or 0) * 0.95:
            continue
        # Aynı modelin farklı satıcı/bişimdeki ilanları bu turda tek kart.
        imza = _model_imzasi(urun.baslik)
        if imza and imza in gonderilen_imzalar:
            log(f"  ↳ Aynı model atlandı (bu turda gönderildi): {urun.baslik[:60]}")
            continue
        if bildir:
            kart = firsat_karti(urun, urun.piyasa_ort, neden)
            markup = {"inline_keyboard": [[{"text": "🛒 Hemen Satın Al", "url": urun.link}]]}
            if telegram_gonder(kart, reply_markup=markup):
                kayitlar[anahtar] = {
                    "ad": urun.baslik,
                    "fiyat": urun.fiyat,
                    "link": urun.link,
                    "tarih": simdi(),
                }
                giden += 1
                if imza:
                    gonderilen_imzalar.add(imza)
                log(f"  📨 Fırsat gönderildi: {urun.baslik[:60]} ({tl_formatla(urun.fiyat)})")
                time.sleep(random.uniform(BILDIRIM_ARASI_MIN, BILDIRIM_ARASI_MAX))
            else:
                log(f"  ✗ Fırsat gönderilemedi: {urun.baslik[:60]}")

    gonderilen["son_guncelleme"] = simdi()
    json_yaz(GONDERILEN_DOSYASI, gonderilen)
    log(f"■ Tur bitti: {len(onayli)} onay, {giden} gönderim.")
    return {"aday": len(adaylar), "onay": len(onayli), "gonderilen": giden}


def tur_calistir(bildir: bool = True) -> dict:
    with TARAMA_KILIDI:
        return tarama_turu(bildir=bildir)


def canli_dongu(bildir: bool = True) -> None:
    log("▶ Kişisel Fırsat Avcısı canlı döngüsü başladı (7/24).")
    while True:
        try:
            tur_calistir(bildir=bildir)
        except Exception as hata:
            log(f"UYARI: Tarama turu hatası ({hata}); döngü devam ediyor.")
        kalan = float(TARAMA_ARALIK_SN)
        while kalan > 0:
            bekle = min(5.0, kalan)
            time.sleep(bekle)
            kalan -= bekle


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Kişisel Fırsat Avcısı")
    parser.add_argument("--tur", action="store_true", help="Tek tur tara ve gönder")
    parser.add_argument("--canli", action="store_true", help="Sürekli döngü")
    parser.add_argument("--bildirim-yok", action="store_true", help="Telegram'a göndermeden tara")
    args = parser.parse_args()

    if args.canli:
        try:
            canli_dongu(bildir=not args.bildirim_yok)
        except KeyboardInterrupt:
            print("\nFırsat Avcısı kapatıldı.")
        return 0

    sonuc = tur_calistir(bildir=not args.bildirim_yok)
    print(f"Tur sonucu: {sonuc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
