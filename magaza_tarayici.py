"""
Kişisel Fırsat Avcısı için hafif mağaza tarayıcıları.

Tüm kaynaklar yalnızca `requests` ile çekilir; tarayıcı motoru yoktur.
Bir kaynak engellenirse (403/CAPTCHA) hata fırlatır, çağıran taraf
kaynağı atlayıp diğerleriyle devam eder.
"""
from __future__ import annotations

import json
import random
import re
import time
from dataclasses import dataclass
from urllib.parse import quote_plus, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from ayarlar import SITE_BASINA_ADAY, TARAMA_BEKLEME_MAX, TARAMA_BEKLEME_MIN, log

USER_AGENTLAR = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
]


@dataclass
class Urun:
    site: str
    baslik: str
    fiyat: float
    link: str
    magaza: str = ""
    stok: bool = True
    piyasa_ort: float = 0.0


def rastgele_bekle() -> None:
    time.sleep(random.uniform(TARAMA_BEKLEME_MIN, TARAMA_BEKLEME_MAX))


def _ua() -> str:
    return random.choice(USER_AGENTLAR)


def fiyat_ayikla(metin) -> float | None:
    """
    '55.860 ,00 TL', '1.285,80 TL', '299.999,99 TL', '55860.00',
    '1,234.56' gibi biçimleri güvenli biçimde float'a çevirir.
    """
    if metin is None:
        return None
    s = str(metin).replace("\xa0", " ").replace("₺", " TL ").replace("TRY", " TL ")
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\s*([.,])\s*", r"\1", s)

    desen = re.compile(
        r"(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?"
        r"|\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?"
        r"|\d+,\d{1,2}|\d+(?:\.\d{1,2})?)\s*TL",
        re.I,
    )
    m = desen.search(s)
    ham = m.group(1) if m else None

    if not ham:
        m2 = re.search(
            r"(?<![\d.])(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?"
            r"|\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?"
            r"|\d+[.,]\d{1,2}|\d+)(?![\d.])",
            s,
        )
        ham = m2.group(1) if m2 else None
    if not ham:
        return None

    try:
        if "," in ham and "." in ham:
            if ham.rfind(",") > ham.rfind("."):
                ham = ham.replace(".", "").replace(",", ".")
            else:
                ham = ham.replace(",", "")
        elif "," in ham:
            parcalar = ham.split(",")
            if len(parcalar) == 2 and len(parcalar[1]) == 3 and len(parcalar[0]) <= 3:
                ham = "".join(parcalar)
            else:
                ham = ham.replace(".", "").replace(",", ".")
        elif "." in ham:
            parcalar = ham.split(".")
            if len(parcalar) > 1 and all(
                len(p) == 3 for p in parcalar[1:] if p != ""
            ):
                ham = "".join(parcalar)
        deger = float(ham)
    except (TypeError, ValueError):
        return None

    if deger <= 0 or deger > 10_000_000:
        return None
    return round(deger, 2)


def _tekille(urunler: list[Urun]) -> list[Urun]:
    sonuc: dict[str, Urun] = {}
    for u in urunler:
        anahtar = (u.link or u.baslik).rstrip("/").lower()
        if anahtar not in sonuc or u.fiyat < sonuc[anahtar].fiyat:
            sonuc[anahtar] = u
    return list(sonuc.values())


def _jsonld_urunler(veri):
    if isinstance(veri, dict):
        tip = veri.get("@type")
        if tip == "Product" or (isinstance(tip, list) and "Product" in tip):
            yield veri
        for deger in veri.values():
            yield from _jsonld_urunler(deger)
    elif isinstance(veri, list):
        for eleman in veri:
            yield from _jsonld_urunler(eleman)


def jsonld_product(soup: BeautifulSoup) -> dict | None:
    for script in soup.select('script[type="application/ld+json"]'):
        ham = script.string or script.get_text()
        if not ham:
            continue
        try:
            veri = json.loads(ham)
        except (json.JSONDecodeError, TypeError):
            continue
        for urun in _jsonld_urunler(veri):
            return urun
    return None


def jsonld_den_urun(url: str, veri: dict, site: str, varsayilan_magaza: str) -> Urun | None:
    ad = (veri.get("name") or "").strip()
    if not ad:
        return None

    offers = veri.get("offers")
    if isinstance(offers, dict):
        ic = offers.get("offers")
        aday_teklifler = ic if isinstance(ic, list) else [offers]
    elif isinstance(offers, list):
        aday_teklifler = offers
    else:
        aday_teklifler = []

    gecerli: list[tuple[float, str, str]] = []
    for teklif in aday_teklifler:
        if not isinstance(teklif, dict):
            continue
        kosul = str(teklif.get("itemCondition") or "")
        if kosul and "NewCondition" not in kosul:
            continue
        stok = str(teklif.get("availability") or "")
        if stok and "InStock" not in stok and "PreOrder" not in stok:
            continue
        fiyat = fiyat_ayikla(teklif.get("price"))
        if fiyat is None:
            fiyat = fiyat_ayikla(teklif.get("lowPrice"))
        if fiyat is None:
            continue
        satici = teklif.get("seller") or {}
        satici_adi = satici.get("name", "") if isinstance(satici, dict) else ""
        teklif_link = teklif.get("url") or veri.get("url") or url
        gecerli.append((fiyat, str(satici_adi or ""), str(teklif_link)))

    if gecerli:
        fiyat, satici, link = min(gecerli, key=lambda x: x[0])
        tam_link = urljoin(url, link)
        if not satici:
            alan = urlparse(tam_link).netloc.lower().removeprefix("www.")
            satici = alan.split(".")[0] if alan else varsayilan_magaza
        return Urun(
            site=site,
            baslik=ad,
            fiyat=fiyat,
            link=tam_link,
            magaza=satici or varsayilan_magaza,
            stok=True,
            piyasa_ort=sum(g[0] for g in gecerli) / len(gecerli),
        )

    if isinstance(offers, dict):
        fiyat = fiyat_ayikla(offers.get("lowPrice")) or fiyat_ayikla(offers.get("price"))
        if fiyat:
            return Urun(site, ad, fiyat, url, varsayilan_magaza)
    return None


def istek(url: str, deneme: int = 2) -> str:
    """Basit HTTP istemcisi. 200 dışını hata sayar."""
    son_hata = "bilinmeyen hata"
    for i in range(deneme):
        try:
            yanit = requests.get(
                url,
                headers={
                    "User-Agent": _ua(),
                    "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.7",
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Cache-Control": "no-cache",
                },
                timeout=30,
                allow_redirects=True,
            )
            if yanit.status_code == 200 and len(yanit.content) > 500:
                kodlama = (yanit.encoding or "").lower()
                if not kodlama or kodlama in ("iso-8859-1", "windows-1252", "ascii"):
                    try:
                        return yanit.content.decode("utf-8")
                    except UnicodeDecodeError:
                        return yanit.content.decode("windows-1254", errors="replace")
                return yanit.text
            son_hata = f"HTTP {yanit.status_code}"
        except requests.RequestException as hata:
            son_hata = str(hata)
        if i < deneme - 1:
            time.sleep(random.uniform(1.0, 2.0))
    raise RuntimeError(f"İstek başarısız: {url} ({son_hata})")


def _sepette_fiyat(metin: str) -> float | None:
    eslesme = re.search(r"sepette[^0-9]{0,12}([\d\.,]+)\s*TL", metin or "", re.I)
    if not eslesme:
        return None
    return fiyat_ayikla(eslesme.group(1) + " TL")


# ---------------------------------------------------------------------------
# Akakçe
# ---------------------------------------------------------------------------

def akakce_ara(sorgu: str) -> list[Urun]:
    html = istek("https://www.akakce.com/arama/?q=" + quote_plus(sorgu))
    soup = BeautifulSoup(html, "html.parser")
    urunler: list[Urun] = []
    for li in soup.find_all("li"):
        h3 = li.select_one("h3.pn_v8")
        if not h3:
            continue
        a = li.select_one("a.pn_v8") or li.select_one("a.iC")
        fiyat_el = li.select_one("span.pt_v9") or li.select_one("span.pt_v8")
        if not a or not fiyat_el:
            continue
        fiyat = fiyat_ayikla(fiyat_el.get_text(" ", strip=True))
        if not fiyat:
            continue
        urunler.append(
            Urun(
                site="Akakçe",
                baslik=h3.get_text(" ", strip=True),
                fiyat=fiyat,
                link=urljoin("https://www.akakce.com", a.get("href", "")),
                magaza="Akakçe (en düşük teklif)",
            )
        )
    return _tekille(urunler)[:SITE_BASINA_ADAY]


def akakce_detay(url: str) -> Urun:
    html = istek(url)
    soup = BeautifulSoup(html, "html.parser")
    veri = jsonld_product(soup)
    if veri:
        urun = jsonld_den_urun(url, veri, "Akakçe", "Akakçe")
        if urun and urun.fiyat > 0:
            return urun
    baslik_el = soup.select_one("h1")
    fiyat_el = soup.select_one("span.pb_v8") or soup.select_one("span.pt_v8")
    fiyat = fiyat_ayikla(fiyat_el.get_text(" ", strip=True)) if fiyat_el else None
    satici = ""
    satici_el = soup.select_one("span.v_v8")
    if satici_el:
        satici = re.sub(r"^Satıcı:\s*", "", satici_el.get_text(" ", strip=True))
        satici = satici.lstrip("/").strip()
    if not baslik_el or not fiyat:
        raise RuntimeError("Akakçe ürün sayfasında fiyat bulunamadı")
    return Urun("Akakçe", baslik_el.get_text(" ", strip=True), fiyat, url, satici or "Akakçe")


def akakce_son_indirimler() -> list[Urun]:
    """Akakçe 'Son Yakalanan İndirimler' akışı (api6)."""
    yanit = requests.get(
        "https://api6.akakce.com/home/lastDiscounts?v=v4",
        headers={
            "User-Agent": _ua(),
            "Accept-Language": "tr-TR,tr;q=0.9",
            "Accept": "application/json",
            "Origin": "https://www.akakce.com",
            "Referer": "https://www.akakce.com/",
        },
        timeout=30,
    )
    if yanit.status_code != 200:
        raise RuntimeError(f"Akakçe indirim akışı HTTP {yanit.status_code}")
    bloklar = ((yanit.json() or {}).get("result") or {}).get("data") or []
    urunler: list[Urun] = []
    for blok in bloklar:
        for x in blok.get("productList") or []:
            link = str(x.get("url") or "")
            ad = re.sub(r"\s+", " ", str(x.get("name") or "")).strip()
            fiyat = float(x.get("price") or 0)
            if not ad or not link or fiyat < 200:
                continue
            dusus = float(x.get("dropRatio") or 0)
            piyasa = fiyat / (1.0 - dusus / 100.0) if 0 < dusus < 100 else fiyat
            urunler.append(
                Urun(
                    site="Akakçe",
                    baslik=ad,
                    fiyat=fiyat,
                    link=urljoin("https://www.akakce.com", link),
                    magaza="Akakçe (en düşük teklif)",
                    piyasa_ort=piyasa,
                )
            )
    return _tekille(urunler)


# ---------------------------------------------------------------------------
# Amazon TR
# ---------------------------------------------------------------------------

def _amazon_liste_ayikla(html: str) -> list[Urun]:
    soup = BeautifulSoup(html, "html.parser")
    urunler: list[Urun] = []
    for kart in soup.select('[data-component-type="s-search-result"]'):
        h2 = kart.select_one("h2")
        fiyat_el = kart.select_one(".a-price .a-offscreen") or kart.select_one(
            "#corePrice_feature_div .a-offscreen"
        )
        if not h2 or not fiyat_el:
            continue
        fiyat = fiyat_ayikla(fiyat_el.get_text(" ", strip=True))
        if not fiyat:
            continue
        a = kart.select_one("a.a-link-normal[href]") or h2.select_one("a[href]")
        if not a:
            continue
        urunler.append(
            Urun(
                site="Amazon TR",
                baslik=h2.get_text(" ", strip=True),
                fiyat=fiyat,
                link=urljoin("https://www.amazon.com.tr", a.get("href", "")),
                magaza="Amazon TR",
            )
        )
    return _tekille(urunler)[:SITE_BASINA_ADAY]


def _amazon_firsat_kartlari(html: str) -> list[Urun]:
    soup = BeautifulSoup(html, "html.parser")
    urunler: list[Urun] = []
    for kart in soup.select('[id^="deal"], .a-cardui'):
        fiyat_el = kart.select_one(".a-price .a-offscreen") or kart.select_one(".a-offscreen")
        if not fiyat_el:
            continue
        fiyat = fiyat_ayikla(fiyat_el.get_text(" ", strip=True))
        if not fiyat:
            continue
        adaylar = [a for a in kart.select("a[href]") if "/dp/" in (a.get("href") or "")]
        if not adaylar:
            continue
        a = max(adaylar, key=lambda x: len(x.get_text(strip=True)))
        baslik = a.get_text(" ", strip=True)
        if len(baslik) < 8:
            continue
        urunler.append(
            Urun(
                site="Amazon TR",
                baslik=baslik,
                fiyat=fiyat,
                link=urljoin("https://www.amazon.com.tr", a.get("href", "")),
                magaza="Amazon TR",
            )
        )
    return _tekille(urunler)


def amazon_ara(sorgu: str) -> list[Urun]:
    html = istek("https://www.amazon.com.tr/s?k=" + quote_plus(sorgu))
    alt = html.lower()
    if "api-services-support@amazon.com" in alt or "captcha" in alt:
        raise RuntimeError("Amazon isteği reddetti (CAPTCHA)")
    urunler = _amazon_liste_ayikla(html)
    if not urunler:
        raise RuntimeError("Amazon arama sonuçları okunamadı")
    return urunler


def amazon_firsatlari() -> list[Urun]:
    """Amazon TR Günün Fırsatları sayfası (requests)."""
    html = istek("https://www.amazon.com.tr/gp/goldbox?ref_=nav_cs_gb", deneme=1)
    alt = html.lower()
    if "api-services-support@amazon.com" in alt or "robot check" in alt:
        raise RuntimeError("Amazon fırsat sayfası bot koruması")
    urunler = _amazon_liste_ayikla(html) or _amazon_firsat_kartlari(html)
    if not urunler:
        raise RuntimeError("Amazon fırsat sayfasında ürün kartı bulunamadı")
    return urunler


# ---------------------------------------------------------------------------
# Trendyol (requests ile JSON-LD denemesi; bot koruması genelde atlatır)
# ---------------------------------------------------------------------------

def trendyol_ara(sorgu: str) -> list[Urun]:
    html = istek(
        "https://www.trendyol.com/sr?q=" + quote_plus(sorgu) + "&qt=" + quote_plus(sorgu)
    )
    soup = BeautifulSoup(html, "html.parser")
    urunler: list[Urun] = []
    for script in soup.select('script[type="application/ld+json"]'):
        ham = script.string or script.get_text()
        if not ham:
            continue
        try:
            veri = json.loads(ham)
        except (json.JSONDecodeError, TypeError):
            continue
        for prod in _jsonld_urunler(veri):
            u = jsonld_den_urun("https://www.trendyol.com", prod, "Trendyol", "Trendyol")
            if u and u.fiyat > 0:
                urunler.append(u)
    if not urunler:
        raise RuntimeError("Trendyol ürünleri okunamadı (bot koruması)")
    return _tekille(urunler)[:SITE_BASINA_ADAY]


# ---------------------------------------------------------------------------
# N11 ve Pazarama (requests ile sunucu tarafı HTML)
# ---------------------------------------------------------------------------

def n11_ara(sorgu: str) -> list[Urun]:
    html = istek("https://www.n11.com/arama?q=" + quote_plus(sorgu))
    soup = BeautifulSoup(html, "html.parser")
    urunler: list[Urun] = []
    for kart in soup.select("a.product-item"):
        href = kart.get("href") or ""
        baslik = ""
        for el in kart.select("[title]"):
            aday = (el.get("title") or "").strip()
            if len(aday) > 20:
                baslik = aday
                break
        if not baslik:
            img = kart.select_one("img.listing-items-image, img[alt]")
            alt = (img.get("alt") or "").strip() if img else ""
            if len(alt) > 20 and alt.upper() != "SQUARE":
                baslik = alt
        baslik_el = kart.select_one("h3, .productName, .prodnm")
        if not baslik and baslik_el:
            baslik = baslik_el.get_text(" ", strip=True)
        if not baslik:
            alan = kart.select_one(".product-text-area")
            if not alan:
                continue
            baslik = re.split(r"\s+\(\d+\)\s+", alan.get_text(" ", strip=True))[0].strip()
        fiyat_el = kart.select_one(".priceInfo, .newPrice, ins")
        kart_metni = kart.get_text(" ", strip=True)
        fiyat = _sepette_fiyat(kart_metni) or fiyat_ayikla(
            fiyat_el.get_text(" ", strip=True) if fiyat_el else kart_metni
        )
        if not baslik or not fiyat or not href:
            continue
        satici_el = kart.select_one(".seller, .storeName")
        magaza = satici_el.get_text(" ", strip=True) if satici_el else "n11"
        urunler.append(
            Urun("N11", baslik, fiyat, urljoin("https://www.n11.com", href), magaza)
        )
    return _tekille(urunler)[:SITE_BASINA_ADAY]


def pazarama_ara(sorgu: str) -> list[Urun]:
    html = istek("https://www.pazarama.com/arama?q=" + quote_plus(sorgu))
    soup = BeautifulSoup(html, "html.parser")
    urunler: list[Urun] = []
    for kart in soup.select(".product-card"):
        linkler = [a for a in kart.select("a[href]") if a.get_text(strip=True)]
        if not linkler:
            continue
        a = max(linkler, key=lambda x: len(x.get_text(strip=True)))
        baslik = re.split(r"\s*\d[\d\.,]*\s*TL", a.get_text(" ", strip=True))[0].strip()
        fiyat_el = kart.select_one(".product-card__price")
        fiyat_metni = (
            fiyat_el.get_text(" ", strip=True)
            if fiyat_el
            else kart.get_text(" ", strip=True)
        )
        fiyat = _sepette_fiyat(fiyat_metni) or fiyat_ayikla(fiyat_metni)
        if not baslik or not fiyat:
            continue
        urunler.append(
            Urun(
                "Pazarama",
                baslik,
                fiyat,
                urljoin("https://www.pazarama.com", a.get("href", "")),
                "Pazarama",
            )
        )
    return _tekille(urunler)[:SITE_BASINA_ADAY]


# ---------------------------------------------------------------------------
# Doğrudan ürün sayfası
# ---------------------------------------------------------------------------

def _sayfadan_urun(url: str, site: str) -> Urun:
    html = istek(url)
    soup = BeautifulSoup(html, "html.parser")
    veri = jsonld_product(soup)
    if veri:
        urun = jsonld_den_urun(url, veri, site, site)
        if urun and urun.fiyat > 0:
            return urun
    baslik_el = soup.select_one("h1")
    fiyat = fiyat_ayikla(soup.get_text(" ", strip=True)[:5000])
    if not baslik_el or not fiyat:
        raise RuntimeError(f"{site} ürün fiyatı bulunamadı")
    return Urun(site, baslik_el.get_text(" ", strip=True), fiyat, url, site)


def url_tara(url: str) -> Urun:
    host = urlparse(url).netloc.lower()
    if "akakce.com" in host:
        return akakce_detay(url)
    if "amazon." in host:
        return _sayfadan_urun(url, "Amazon TR")
    if "n11.com" in host:
        return _sayfadan_urun(url, "N11")
    if "pazarama.com" in host:
        return _sayfadan_urun(url, "Pazarama")
    if "trendyol.com" in host:
        return _sayfadan_urun(url, "Trendyol")
    return _sayfadan_urun(url, host)


# ---------------------------------------------------------------------------
# Kelime arama birleştirici ve alaka filtresi
# ---------------------------------------------------------------------------

ARAMA_FONKSIYONLARI = [
    ("Akakçe", akakce_ara),
    ("Trendyol", trendyol_ara),
    ("Amazon TR", amazon_ara),
    ("N11", n11_ara),
    ("Pazarama", pazarama_ara),
]

_TR_HARF = str.maketrans("çğıöşüâîû", "cgiosuaiu")
_DURAKLAR = {
    "ve", "ile", "icin", "için", "en", "ucuz", "fiyat", "fiyati", "fiyatı",
    "urun", "ürün", "urunu", "ürünü", "orijinal", "sifir", "sıfır",
}


def _norm(metin: str) -> str:
    metin = (metin or "").casefold().translate(_TR_HARF)
    metin = re.sub(r"(?<=\D)(?=\d)|(?<=\d)(?=\D)", " ", metin)
    return re.sub(r"\s+", " ", metin).strip()


def _tokenler(metin: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", _norm(metin)) if t not in _DURAKLAR]


def sorguya_uygun(baslik: str, sorgu: str) -> bool:
    istenen = _tokenler(sorgu)
    if not istenen:
        return True
    baslik_tokenleri = set(_norm(baslik).split())
    sayisal = [t for t in istenen if any(c.isdigit() for c in t)]
    for t in sayisal:
        if t not in baslik_tokenleri:
            return False
    eslesen = sum(1 for t in istenen if t in baslik_tokenleri)
    return eslesen >= max(1, int(len(istenen) * 0.5 + 0.999))


def kelime_ara(sorgu: str) -> list[Urun]:
    """Tüm hafif kaynaklarda kelime arar; uygun adayları fiyata göre döndürür."""
    adaylar: list[Urun] = []
    for etiket, fonksiyon in ARAMA_FONKSIYONLARI:
        try:
            bulunan = fonksiyon(sorgu)
            uygun = [u for u in bulunan if sorguya_uygun(u.baslik, sorgu)]
            if uygun:
                adaylar.extend(uygun)
                log(f"  ↳ {etiket}: {len(uygun)} uygun aday (en düşük {min(u.fiyat for u in uygun):,.0f} TL)")
            else:
                log(f"  ↳ {etiket}: uygun aday yok ({len(bulunan)} ham sonuç)")
        except Exception as hata:
            log(f"  ↳ {etiket}: atlandı ({str(hata)[:120]})")
        rastgele_bekle()
    return sorted(_tekille(adaylar), key=lambda u: u.fiyat)
