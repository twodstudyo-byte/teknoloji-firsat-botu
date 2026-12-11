"""
Türkiye'de trend olan teknoloji ürünlerini bulur ve otomatik takibe alır.

Kaynaklar (hepsi Akakçe üzerinden, tek istek katmanı):
  1. "Son Yakalanan İndirimler" akışı
     https://api6.akakce.com/home/lastDiscounts
  2. Teknoloji kategori sayfalarındaki "Fiyatı Düşen ..." blokları
     (ekran kartı, işlemci, telefon, laptop, kulaklık, tablet, saat,
     televizyon, monitör, SSD)

Bulunan ürünler **doğrudan ürün linkiyle** (tip="url") takip listesine
eklenir; böylece hem ürün bazında fiyat geçmişi tutulur hem de
bildirimlerde satın alma linki yer alır. Aynı ürün bir daha eklenmez;
günde en fazla TREND_GUNLUK_EKLEME kadar yeni trend ürün eklenir.
"""
from __future__ import annotations

import html
import random
import re
import time
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

import requests

from ayarlar import (
    BILDIRIM_SOGUMA_SAATI,  # noqa: F401  (ileride kullanılabilir)
    TAKIP_DOSYASI,
    TREND_ARALIK_SAAT,
    TREND_DURUM_DOSYASI,
    TREND_GUNLUK_EKLEME,
    TREND_KATEGORI_SAYISI,
    TREND_MAKS_TAKIP,
    TREND_MIN_DUSUS,
    TREND_TELEFON_ARALIK_SAAT,
    TREND_TELEFON_GUNLUK_EKLEME,
    TREND_TELEFON_MAKS_TAKIP,
    json_oku,
    json_yaz,
    log,
    takip_listesi_oku,
    tl_formatla,
)

API_SON_INDIRIMLER = "https://api6.akakce.com/home/lastDiscounts?v=v4"
KOK = "https://www.akakce.com"

BASLIKLAR = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.7",
}

# Trend taramasında gezinilen teknoloji kategorileri (slug, etiket).
ONCELIKLI_KATEGORILER = [
    ("ekran-karti", "Ekran Kartı"),
    ("islemci", "İşlemci"),
    ("cep-telefonu", "Cep Telefonu"),
    ("laptop-notebook", "Laptop"),
    ("bluetooth-kulaklik", "Bluetooth Kulaklık"),
    ("tablet", "Tablet"),
    ("akilli-saat", "Akıllı Saat"),
    ("televizyon", "Televizyon"),
    ("monitor", "Monitör"),
    ("ssd", "SSD"),
]

# Geniş çaplı canlı tarama havuzu: takip_listesi.json'a tip="kategori"
# olarak eklenir. filtre_kelimeler varsa başlık bunlardan birini içermeli.
GENIS_KATEGORILER = [
    {"slug": "ekran-karti", "etiket": "Ekran Kartları", "filtre_kelimeler": []},
    {
        "slug": "laptop-notebook",
        "etiket": "Gaming Laptoplar",
        "filtre_kelimeler": ["rtx", "oyuncu", "gaming", "legion", "rog", "predator", "omen"],
    },
    {"slug": "cep-telefonu", "etiket": "Akıllı Telefonlar", "filtre_kelimeler": []},
    {"slug": "bluetooth-kulaklik", "etiket": "Bluetooth Kulaklıklar", "filtre_kelimeler": []},
    {"slug": "oyun-konsolu", "etiket": "Oyun Konsolları", "filtre_kelimeler": []},
    {"slug": "ssd", "etiket": "M.2 SSD", "filtre_kelimeler": ["m.2", "nvme"]},
    {"slug": "akilli-saat", "etiket": "Akıllı Saatler", "filtre_kelimeler": []},
    {"slug": "islemci", "etiket": "İşlemciler", "filtre_kelimeler": []},
    {"slug": "tablet", "etiket": "Tabletler", "filtre_kelimeler": []},
    {"slug": "monitor", "etiket": "Monitörler", "filtre_kelimeler": []},
]

# Sıcak fırsat sayfaları: tip="indirim_sayfasi" olarak takip edilir.
OZEL_SAYFALAR = [
    {"deger": "akakce-son-indirimler", "etiket": "Akakçe İndirimli Ürünler"},
    {"deger": "amazon-gunun-firsatlari", "etiket": "Amazon TR Günün Fırsatları"},
]

_KATEGORI_TAKMA_ADLAR = {
    "ekran karti": "ekran-karti",
    "ekran kartlari": "ekran-karti",
    "gpu": "ekran-karti",
    "gaming laptop": "laptop-notebook",
    "gaming laptoplar": "laptop-notebook",
    "oyuncu laptop": "laptop-notebook",
    "oyuncu laptoplari": "laptop-notebook",
    "laptop": "laptop-notebook",
    "akilli telefon": "cep-telefonu",
    "akilli telefonlar": "cep-telefonu",
    "telefon": "cep-telefonu",
    "telefonlar": "cep-telefonu",
    "bluetooth kulaklik": "bluetooth-kulaklik",
    "bluetooth kulakliklar": "bluetooth-kulaklik",
    "kulaklik": "bluetooth-kulaklik",
    "oyun konsolu": "oyun-konsolu",
    "oyun konsollari": "oyun-konsolu",
    "konsol": "oyun-konsolu",
    "m2 ssd": "ssd",
    "m.2 ssd": "ssd",
    "ssd": "ssd",
    "akilli saat": "akilli-saat",
    "akilli saatler": "akilli-saat",
    "islemci": "islemci",
    "islemciler": "islemci",
    "tablet": "tablet",
    "tabletler": "tablet",
    "monitor": "monitor",
    "monitorler": "monitor",
    "akakce indirim": "ozel:akakce-son-indirimler",
    "akakce indirimli urunler": "ozel:akakce-son-indirimler",
    "akakce": "ozel:akakce-son-indirimler",
    "amazon firsat": "ozel:amazon-gunun-firsatlari",
    "amazon gunun firsatlari": "ozel:amazon-gunun-firsatlari",
    "amazon": "ozel:amazon-gunun-firsatlari",
}


def _norm_komut(metin: str) -> str:
    tablo = str.maketrans("çğıöşüâîû", "cgiosuaiu")
    metin = (metin or "").casefold().translate(tablo)
    metin = re.sub(r"[^a-z0-9. ]+", " ", metin)
    return re.sub(r"\s+", " ", metin).strip()


def genis_kaynak_bul(metin: str) -> dict | None:
    """
    Kullanıcının yazdığı kategori/sayfa adını takip öğesine çevirir.
    Eşleşmezse None döner (o zaman kelime olarak eklenir).
    """
    norm = _norm_komut(metin)
    if not norm:
        return None
    for kayit in GENIS_KATEGORILER:
        if norm in (kayit["slug"], _norm_komut(kayit["etiket"])):
            return {
                "tip": "kategori",
                "deger": kayit["slug"],
                "ad": kayit["etiket"],
                "filtre_kelimeler": list(kayit.get("filtre_kelimeler") or []),
            }
    hedef = _KATEGORI_TAKMA_ADLAR.get(norm)
    if hedef:
        for kayit in GENIS_KATEGORILER:
            if hedef == kayit["slug"]:
                return {
                    "tip": "kategori",
                    "deger": kayit["slug"],
                    "ad": kayit["etiket"],
                    "filtre_kelimeler": list(kayit.get("filtre_kelimeler") or []),
                }
        if hedef.startswith("ozel:"):
            deger = hedef[5:]
            for kayit in OZEL_SAYFALAR:
                if kayit["deger"] == deger:
                    return {"tip": "indirim_sayfasi", "deger": deger, "ad": kayit["etiket"]}
    for kayit in OZEL_SAYFALAR:
        if norm in (kayit["deger"].replace("-", " "), _norm_komut(kayit["etiket"])):
            return {"tip": "indirim_sayfasi", "deger": kayit["deger"], "ad": kayit["etiket"]}
    return None

# "Son indirimler" akışı tüm kategorileri karışık verir; yalnızca
# aşağıdaki teknoloji kategorilerindeki ürünler kabul edilir.
TEKNOLOJI_KATEGORILERI = {
    "ekran-karti": "Ekran Kartı",
    "islemci": "İşlemci",
    "anakart": "Anakart",
    "ram": "RAM",
    "ssd": "SSD",
    "hard-disk": "Hard Disk",
    "kasa": "Kasa",
    "guc-kaynagi": "Güç Kaynağı",
    "sivi-sogutma": "Sıvı Soğutma",
    "monitor": "Monitör",
    "laptop-notebook": "Laptop",
    "cep-telefonu": "Cep Telefonu",
    "tablet": "Tablet",
    "akilli-saat": "Akıllı Saat",
    "bluetooth-kulaklik": "Bluetooth Kulaklık",
    "kulaklik": "Kulaklık",
    "hoparlor": "Hoparlör",
    "klavye": "Klavye",
    "mouse": "Mouse",
    "televizyon": "Televizyon",
    "oyun-konsolu": "Oyun Konsolu",
    "ps5": "PlayStation 5",
    "fotograf-makinesi": "Fotoğraf Makinesi",
    "kamera": "Kamera",
    "drone": "Drone",
    "mikrofon": "Mikrofon",
    "yazici": "Yazıcı",
    "router": "Router",
    "usb-bellek": "USB Bellek",
    "projeksiyon": "Projeksiyon",
}

# Trend listesine girmemesi gereken ilan türleri.
YASAKLI_IFADELER = (
    "ikinci el",
    "2. el",
    "2.el",
    "yenilenmiş",
    "yenilenmis",
    "teşhir",
    "teshir",
    "outlet",
    "kutusuz",
    "hasarlı",
    "hasarli",
    "arizali",
    "arızalı",
)

_KOD = re.compile(r'"code":\[0,(\d+)\]')
_AD = re.compile(r'"name":\[0,"((?:[^"\\]|\\.)*)"\]')
_FIYAT = re.compile(r'"price":\[0,([\d.]+)\]')
_LINK = re.compile(r'"url":\[0,"([^"\\]+)"\]')
_DUSUS = re.compile(r'"dropRatio":\[0,(\d+)\]')
_ADET = re.compile(r'"countOfPrices":\[0,(\d+)\]')


def _saat_once(iso_tarih: str | None) -> float:
    if not iso_tarih:
        return 9999.0
    try:
        gecmis = datetime.fromisoformat(iso_tarih)
        if gecmis.tzinfo is None:
            gecmis = gecmis.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - gecmis).total_seconds() / 3600.0
    except (TypeError, ValueError):
        return 9999.0


def _simdi() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _istek(url: str, json_modu: bool = False, deneme: int = 2):
    son_hata: Exception | None = None
    for i in range(deneme):
        try:
            yanit = requests.get(url, headers=BASLIKLAR, timeout=30)
            if yanit.status_code == 200:
                if json_modu:
                    return yanit.json()
                if not yanit.encoding or yanit.encoding.lower() in (
                    "iso-8859-1",
                    "windows-1252",
                    "ascii",
                ):
                    return yanit.content.decode("utf-8", errors="replace")
                return yanit.text
            son_hata = RuntimeError(f"HTTP {yanit.status_code}")
        except Exception as hata:  # ağ hatası
            son_hata = hata
        if i == 0:
            time.sleep(random.uniform(0.8, 1.8))
    raise son_hata or RuntimeError(f"İstek başarısız: {url}")


def _temizle(ham: str) -> str:
    return re.sub(r"\s+", " ", (ham or "").replace("\\/", "/")).strip()


def _kategori_bul(link: str) -> str:
    """Ürün linkinin ilk yol parçasından kategori etiketi çıkarır."""
    try:
        parca = urlparse(link).path.strip("/").split("/")[0]
    except (AttributeError, IndexError):
        return ""
    return TEKNOLOJI_KATEGORILERI.get(parca, "")


def _uygun_mu(ad: str, fiyat: float, adet: int | None = None) -> bool:
    if not ad or not fiyat:
        return False
    if not (300 <= fiyat <= 2_000_000):
        return False
    kucuk = ad.casefold()
    if any(ifade in kucuk for ifade in YASAKLI_IFADELER):
        return False
    if adet is not None and adet < 2:
        # Tek satıcılı, stokta olmayan ilanlar trend sayılmaz.
        return False
    return True


def _kaydet(havuz: dict[str, dict], urun: dict) -> None:
    link = urun.get("link") or ""
    if not link:
        return
    anahtar = urlparse(link).path.rstrip("/").lower()
    eski = havuz.get(anahtar)
    if eski is None or urun.get("dusus", 0) > eski.get("dusus", 0):
        havuz[anahtar] = urun


def _son_indirimler() -> list[dict]:
    veri = _istek(API_SON_INDIRIMLER, json_modu=True)
    bloklar = ((veri or {}).get("result") or {}).get("data") or []
    urunler: list[dict] = []
    for blok in bloklar:
        for x in blok.get("productList") or []:
            link = str(x.get("url") or "")
            kategori = _kategori_bul(link)
            if not kategori:
                continue
            ad = _temizle(str(x.get("name") or x.get("mkName") or ""))
            fiyat = float(x.get("price") or 0)
            if not _uygun_mu(ad, fiyat, int(x.get("countOfPrices") or 0)):
                continue
            urunler.append(
                {
                    "ad": ad,
                    "link": urljoin(KOK, link),
                    "fiyat": fiyat,
                    "dusus": int(x.get("dropRatio") or 0),
                    "kategori": kategori,
                    "site": "Akakçe",
                    "magaza": "Akakçe (en düşük teklif)",
                    "kaynak": "Son indirimler",
                }
            )
    return urunler


def _kategori_urunleri(slug: str, etiket: str) -> list[dict]:
    # Akakçe kategori sayfası, ürün JSON'unu HTML kaçışlı olarak gömüyor.
    sayfa = html.unescape(_istek(f"{KOK}/{slug}.html"))
    urunler: list[dict] = []
    for m in _KOD.finditer(sayfa):
        parca = sayfa[m.start() : m.start() + 1900]
        ad_m = _AD.search(parca)
        fiyat_m = _FIYAT.search(parca)
        link_m = _LINK.search(parca)
        if not (ad_m and fiyat_m and link_m):
            continue
        ad = _temizle(ad_m.group(1))
        try:
            fiyat = float(fiyat_m.group(1))
        except ValueError:
            continue
        link = urljoin(KOK, link_m.group(1))
        if urlparse(link).path.strip("/").split("/")[0] != slug:
            continue
        adet_m = _ADET.search(parca)
        adet = int(adet_m.group(1)) if adet_m else None
        if not _uygun_mu(ad, fiyat, adet):
            continue
        dusus_m = _DUSUS.search(parca)
        urunler.append(
            {
                "ad": ad,
                "link": link,
                "fiyat": fiyat,
                "dusus": int(dusus_m.group(1)) if dusus_m else 0,
                "kategori": etiket,
                "site": "Akakçe",
                "magaza": "Akakçe (en düşük teklif)",
                "kaynak": f"Fiyatı düşen {etiket.lower()}",
            }
        )
    return urunler


def kategori_firsatlari(item: dict, maks: int = 3) -> list[dict]:
    """Kategori öğesinin fiyat düşüren ürünlerini döndürür (düşüşe göre sıralı)."""
    slug = str(item.get("deger") or "")
    etiket = str(item.get("ad") or slug)
    filtreler = [str(f).casefold() for f in (item.get("filtre_kelimeler") or [])]
    urunler = _kategori_urunleri(slug, etiket)
    if filtreler:
        urunler = [
            u for u in urunler if any(f in u["ad"].casefold() for f in filtreler)
        ]
    urunler = [u for u in urunler if (u.get("dusus") or 0) >= TREND_MIN_DUSUS]
    # Aynı ürün kategori sayfasında birden çok blokta geçebilir; tekilleştir.
    tekil: dict[str, dict] = {}
    for u in urunler:
        anahtar = urlparse(u.get("link") or "").path.rstrip("/").lower()
        if anahtar not in tekil or (u.get("dusus") or 0) > (tekil[anahtar].get("dusus") or 0):
            tekil[anahtar] = u
    urunler = list(tekil.values())
    urunler.sort(key=lambda u: u.get("dusus") or 0, reverse=True)
    return urunler[:maks]


def ozel_sayfa_firsatlari(item: dict, maks: int = 3, tarayici=None) -> list[dict]:
    """Sıcak fırsat sayfalarının ürünlerini döndürür."""
    deger = str(item.get("deger") or "")
    if deger == "akakce-son-indirimler":
        urunler = _son_indirimler()
        urunler.sort(key=lambda u: u.get("dusus") or 0, reverse=True)
        return urunler[:maks]
    if deger == "amazon-gunun-firsatlari":
        from magaza_tarayici import amazon_firsat_sayfasi

        return amazon_firsat_sayfasi(tarayici)[:maks]
    raise RuntimeError(f"Bilinmeyen fırsat sayfası: {deger}")


def trendleri_getir(
    maks: int = 24, kategori_sayisi: int | None = None
) -> list[dict]:
    """Türkiye'de fiyatı düşen / popüler teknoloji ürünlerini döndürür."""
    kategori_sayisi = kategori_sayisi or TREND_KATEGORI_SAYISI
    havuz: dict[str, dict] = {}

    try:
        for urun in _son_indirimler():
            _kaydet(havuz, urun)
    except Exception as hata:
        log(f"UYARI: Son indirimler alınamadı ({hata})")

    for slug, etiket in ONCELIKLI_KATEGORILER[:kategori_sayisi]:
        try:
            bulunan = _kategori_urunleri(slug, etiket)
            for urun in bulunan:
                _kaydet(havuz, urun)
            log(f"  ↳ Trend · {etiket}: {len(bulunan)} ürün")
        except Exception as hata:
            log(f"  ↳ Trend · {etiket}: atlandı ({str(hata)[:120]})")
        time.sleep(random.uniform(0.6, 1.6))

    secili = [u for u in havuz.values() if u["dusus"] >= TREND_MIN_DUSUS]
    if not secili:
        secili = list(havuz.values())
    secili.sort(key=lambda u: (u["dusus"], u.get("adet") or 0), reverse=True)
    return secili[:maks]


# ---------------------------------------------------------------------------
# Otomatik takip
# ---------------------------------------------------------------------------

def _durum_oku() -> dict:
    veri = json_oku(TREND_DURUM_DOSYASI, {})
    if not isinstance(veri, dict):
        veri = {}
    veri.setdefault("son_guncelleme", None)
    if not isinstance(veri.get("eklenenler"), dict):
        veri["eklenenler"] = {}
    return veri


def _bugun_eklenen(durum: dict) -> int:
    bugun = datetime.now(timezone.utc).date().isoformat()
    return sum(
        1
        for tarih in durum.get("eklenenler", {}).values()
        if str(tarih)[:10] == bugun
    )


def _norm(metin: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (metin or "").casefold()).strip()


def _zaten_var(liste: list[dict], urun: dict) -> bool:
    link = urlparse(urun["link"]).path.rstrip("/").lower()
    ad = _norm(urun["ad"])
    for item in liste:
        deger = str(item.get("deger") or "")
        if item.get("tip") == "url":
            if urlparse(deger).path.rstrip("/").lower() == link:
                return True
        mevcut = _norm(str(item.get("ad") or deger))
        if mevcut and (mevcut in ad or ad in mevcut) and len(mevcut) >= 6:
            return True
    return False


def trend_takibe_al(
    zorla: bool = False,
    bildir: bool = True,
    maks_ekleme: int | None = None,
    trendler: list[dict] | None = None,
) -> dict:
    """
    Trend ürünleri takip listesine ekler.

    Dönen sözlük: {"eklenen": [...], "atlandi": bool, "neden": str,
                   "trendler": [...], "trend_adet": int}
    """
    durum = _durum_oku()
    if not zorla and _saat_once(durum.get("son_guncelleme")) < TREND_ARALIK_SAAT:
        return {
            "eklenen": [],
            "atlandi": True,
            "neden": f"son trend güncellemesi {TREND_ARALIK_SAAT:g} saatten yeni",
            "trendler": [],
            "trend_adet": 0,
        }

    trendler = trendler if trendler is not None else trendleri_getir()
    durum["son_guncelleme"] = _simdi()

    liste = takip_listesi_oku()
    trend_adet = sum(1 for i in liste if i.get("kaynak") == "trend")
    kota = maks_ekleme if maks_ekleme is not None else TREND_GUNLUK_EKLEME
    kota = min(kota, max(0, TREND_GUNLUK_EKLEME - _bugun_eklenen(durum)))

    eklenen: list[dict] = []
    neden = ""
    if trend_adet >= TREND_MAKS_TAKIP:
        neden = f"trend ürün sınırı dolu ({TREND_MAKS_TAKIP})"
    elif kota <= 0:
        neden = "günlük trend ekleme kotası doldu"
    else:
        yeni_id = max((int(x.get("id", 0)) for x in liste), default=0) + 1
        secilen_kategoriler: set[str] = set()
        for urun in trendler:
            if len(eklenen) >= kota:
                break
            if urun["link"] in durum["eklenenler"]:
                continue
            if _zaten_var(liste, urun):
                continue
            # Aynı partide tek kategoriye yığılma olmasın (3 ürün = 3 farklı tür).
            kategori = str(urun.get("kategori") or "")
            if kategori and kategori in secilen_kategoriler:
                continue
            secilen_kategoriler.add(kategori)
            liste.append(
                {
                    "id": yeni_id,
                    "tip": "url",
                    "deger": urun["link"],
                    "ad": urun["ad"],
                    "kategori": urun.get("kategori", ""),
                    "kaynak": "trend",
                    "bulunan_dusus": urun.get("dusus") or 0,
                    "hedef_fiyat": None,
                    "eklenme": datetime.now().isoformat(timespec="seconds"),
                }
            )
            durum["eklenenler"][urun["link"]] = _simdi()
            eklenen.append({**urun, "id": yeni_id})
            yeni_id += 1

        if eklenen:
            json_yaz(TAKIP_DOSYASI, liste)
            log(f"Trend: {len(eklenen)} yeni ürün takibe alındı.")
        elif not neden:
            neden = "yeni trend ürün bulunamadı (hepsi zaten takipte)"

    json_yaz(TREND_DURUM_DOSYASI, durum)

    if eklenen and bildir:
        try:
            from bildirim import telegram_gonder

            telegram_gonder(trend_ekleme_mesaji(eklenen))
        except Exception as hata:
            log(f"UYARI: Trend bildirimi gönderilemedi ({hata})")

    return {
        "eklenen": eklenen,
        "atlandi": False,
        "neden": neden,
        "trendler": trendler,
        "trend_adet": trend_adet + len(eklenen),
    }


# ---------------------------------------------------------------------------
# Trend cep telefonu modelleri
# ---------------------------------------------------------------------------

_TELEFON_RENKLERI = {
    "siyah", "beyaz", "mavi", "mor", "kirmizi", "gri", "silver", "gold",
    "altin", "titanyum", "desert", "natural", "blue", "purple", "black",
    "white", "graphite", "yesil", "pembe", "turuncu", "sari", "bej",
}


def _telefon_imzasi(ad: str) -> str:
    """
    Telefon model imzası: marka + model. Depolama, renk ve 'Apple'
    öneki atılır; böylece aynı modelin renk varyantları tek sayılır
    ("iPhone 17 Pro" kelime takibiyle "Apple iPhone 17 Pro 256 GB ..."
    ilanı eşleşir, "Xiaomi 17T Pro Mavi/Mor" tek model olur).
    """
    metin = _norm_komut(ad)
    tokenlar = metin.split()
    parcalar: list[str] = []
    for i, token in enumerate(tokenlar):
        if token == "apple" or token in _TELEFON_RENKLERI or token in ("ve", "ile"):
            continue
        if token in ("gb", "tb", "mb") or re.fullmatch(r"\d+(gb|tb|mb)", token):
            continue
        # "256 GB" gibi ayrı yazılan depolama miktarını atla.
        sonraki = tokenlar[i + 1] if i + 1 < len(tokenlar) else ""
        if token.isdigit() and sonraki in ("gb", "tb", "mb"):
            continue
        parcalar.append(token)
        if len(parcalar) >= 4:
            break
    return " ".join(parcalar)


def _telefon_zaten_var(liste: list[dict], aday: dict, parti_imzalari: set[str]) -> bool:
    imza = _telefon_imzasi(str(aday.get("ad") or ""))
    if not imza or imza in parti_imzalari:
        return True
    for item in liste:
        metinler = [str(item.get("ad") or "")]
        if item.get("tip") == "kelime":
            metinler.append(str(item.get("deger") or ""))
        for metin in metinler:
            if metin and _telefon_imzasi(metin) == imza:
                return True
    return False


def trend_telefonlari_takibe_al(
    zorla: bool = False,
    adaylar: list[dict] | None = None,
) -> dict:
    """
    Türkiye'de fiyatı düşen trend telefon modellerini URL takibi olarak
    listeye ekler (kaynak="trend-telefon"). Günlük kota ve toplam sınır
    ayarlar.py'deki TREND_TELEFON_* değerleriyle sınırlıdır; silinen model
    trend_durumu.json kaydı sayesinde bir daha eklenmez.
    """
    durum = _durum_oku()
    if not isinstance(durum.get("telefon_eklenenler"), dict):
        durum["telefon_eklenenler"] = {}
    if (
        not zorla
        and _saat_once(durum.get("son_telefon_kontrol")) < TREND_TELEFON_ARALIK_SAAT
    ):
        return {
            "eklenen": [],
            "atlandi": True,
            "neden": f"son telefon trend kontrolü {TREND_TELEFON_ARALIK_SAAT:g} saatten yeni",
        }

    adaylar = (
        adaylar
        if adaylar is not None
        else kategori_firsatlari(
            {"deger": "cep-telefonu", "ad": "Akıllı Telefonlar"}, maks=8
        )
    )
    durum["son_telefon_kontrol"] = _simdi()

    liste = takip_listesi_oku()
    mevcut = sum(1 for i in liste if i.get("kaynak") == "trend-telefon")
    bugun = datetime.now(timezone.utc).date().isoformat()
    bugun_eklenen = sum(
        1
        for tarih in durum["telefon_eklenenler"].values()
        if str(tarih)[:10] == bugun
    )
    kota = min(
        max(0, TREND_TELEFON_GUNLUK_EKLEME - bugun_eklenen),
        max(0, TREND_TELEFON_MAKS_TAKIP - mevcut),
    )

    eklenen: list[dict] = []
    neden = ""
    if mevcut >= TREND_TELEFON_MAKS_TAKIP:
        neden = f"trend telefon sınırı dolu ({TREND_TELEFON_MAKS_TAKIP})"
    elif kota <= 0:
        neden = "günlük trend telefon ekleme kotası doldu"
    else:
        yeni_id = max((int(x.get("id", 0)) for x in liste), default=0) + 1
        parti_imzalari: set[str] = set()
        for aday in adaylar:
            if len(eklenen) >= kota:
                break
            link = str(aday.get("link") or "")
            if not link or link in durum.get("eklenenler", {}) or link in durum["telefon_eklenenler"]:
                continue
            if _telefon_zaten_var(liste, aday, parti_imzalari):
                continue
            parti_imzalari.add(_telefon_imzasi(str(aday.get("ad") or "")))
            kayit = {
                "id": yeni_id,
                "tip": "url",
                "deger": link,
                "ad": aday.get("ad"),
                "kategori": "Cep Telefonu",
                "kaynak": "trend-telefon",
                "bulunan_dusus": aday.get("dusus") or 0,
                "hedef_fiyat": None,
                "eklenme": datetime.now().isoformat(timespec="seconds"),
            }
            liste.append(kayit)
            durum["telefon_eklenenler"][link] = _simdi()
            durum["eklenenler"][link] = _simdi()
            eklenen.append({**aday, "id": yeni_id})
            yeni_id += 1
        if eklenen:
            json_yaz(TAKIP_DOSYASI, liste)
            log(f"Trend telefon: {len(eklenen)} yeni model takibe alındı.")
        elif not neden:
            neden = "yeni trend telefon modeli bulunamadı (hepsi zaten takipte)"

    json_yaz(TREND_DURUM_DOSYASI, durum)
    return {"eklenen": eklenen, "atlandi": False, "neden": neden}


# ---------------------------------------------------------------------------
# Mesajlar
# ---------------------------------------------------------------------------

def _kacis(metin) -> str:
    return html.escape(str(metin or ""), quote=True)


def trend_ekleme_mesaji(eklenen: list[dict]) -> str:
    satirlar = ["🆕 <b>Trend ürünler otomatik takibe alındı</b>", ""]
    for i, u in enumerate(eklenen, 1):
        dusus = f" · 📉 %{u['dusus']}" if u.get("dusus") else ""
        satirlar.append(f"<b>{i}.</b> {_kacis(u['ad'][:90])}")
        satirlar.append(
            f"   💰 {tl_formatla(u['fiyat'])}{dusus} · 🏷️ {_kacis(u.get('kategori') or 'Teknoloji')}"
        )
        satirlar.append(f'   🔗 <a href="{_kacis(u["link"])}">Ürüne git</a>')
    satirlar += [
        "",
        "Bu ürünlerin fiyatı düşünce ayrıca haber vereceğim.",
        "Liste: /liste · Çıkarmak için: /sil &lt;no&gt;",
    ]
    return "\n".join(satirlar)


def trend_mesaji(trendler: list[dict], sonuc: dict | None = None) -> str:
    if not trendler:
        return (
            "🔍 <b>Trend ürün bulunamadı</b>\n"
            "Akakçe verisi şu an okunamadı; biraz sonra tekrar dene."
        )
    satirlar = ["🔥 <b>TÜRKİYE'DE TREND TEKNOLOJİ ÜRÜNLERİ</b>", ""]
    for i, u in enumerate(trendler[:12], 1):
        dusus = f" · 📉 %{u['dusus']}" if u.get("dusus") else ""
        satirlar.append(f"<b>{i}.</b> {_kacis(u['ad'][:80])}")
        satirlar.append(
            f"   💰 <b>{tl_formatla(u['fiyat'])}</b>{dusus} · {_kacis(u.get('kategori') or '')}"
        )
        satirlar.append(f'   🔗 <a href="{_kacis(u["link"])}">Ürüne git</a>')
    satirlar.append("")
    if sonuc:
        if sonuc.get("eklenen"):
            satirlar.append(
                f"✅ {len(sonuc['eklenen'])} yeni ürün otomatik takibe alındı."
            )
        elif sonuc.get("neden"):
            satirlar.append(f"ℹ️ Yeni ekleme yok: {_kacis(sonuc['neden'])}.")
    satirlar.append("Takip listesi: /liste")
    return "\n".join(satirlar)
