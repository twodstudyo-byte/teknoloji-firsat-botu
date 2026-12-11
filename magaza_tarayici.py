"""
Türkiye'deki e-ticaret sitelerinden fiyat toplayan site adaptörleri.

Tasarım ilkeleri:
- Akakçe ve Amazon için hızlı HTTP; JS ile fiyat basan Trendyol, Cimri,
  Hepsiburada ve İtopya için gerçek Chromium (Playwright).
- Her site kendi hatasını yutar; biri engellendiğinde tarama durmaz.
- Siteleri yormamak için istekler arasında rastgele bekleme vardır.
- Satın alma linki mümkünse mağazanın kendi ürün sayfasıdır; Akakçe'de
  JSON-LD içindeki en düşük teklifin doğrudan linki kullanılır.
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

from ayarlar import (
    SITE_BASINA_ADAY,
    TARAMA_BEKLEME_MAX,
    TARAMA_BEKLEME_MIN,
    log,
)

USER_AGENTLAR = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
]


@dataclass
class Urun:
    site: str
    baslik: str
    fiyat: float
    link: str
    magaza: str = ""
    stok: bool = True
    garanti: str = ""
    piyasa_ort: float = 0.0

    def sozluk(self) -> dict:
        return {
            "site": self.site,
            "baslik": self.baslik,
            "fiyat": self.fiyat,
            "link": self.link,
            "magaza": self.magaza,
            "stok": self.stok,
        }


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
        # JSON-LD / düz sayı ("55860", "55860.00", "1,234.56").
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
            # "1,234" binlik; "1,23" ondalık.
            if len(parcalar) == 2 and len(parcalar[1]) == 3 and len(parcalar[0]) <= 3:
                ham = "".join(parcalar)
            else:
                ham = ham.replace(".", "").replace(",", ".")
        elif "." in ham:
            parcalar = ham.split(".")
            # 55.860 / 299.999 -> binlik ayraç; 1.5 -> ondalık.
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
    """İç içe JSON-LD içinden tüm Product nesnelerini üretir."""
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
            # Satıcı adı yoksa teklif linkindeki mağaza alan adını kullan.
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

    # AggregateOffer dışında tek fiyat alanı kalmış olabilir.
    if isinstance(offers, dict):
        fiyat = fiyat_ayikla(offers.get("lowPrice")) or fiyat_ayikla(offers.get("price"))
        if fiyat:
            return Urun(site, ad, fiyat, url, varsayilan_magaza)
    return None


class Tarayici:
    """Tek Chromium örneğini yeniden kullanan küçük Playwright sarmalayıcı."""

    def __init__(self) -> None:
        self._pw = None
        self._browser = None
        self._ctx = None

    def baslat(self) -> None:
        if self._browser is not None:
            return
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(
            headless=True,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--disable-infobars",
                "--no-first-run",
                "--no-default-browser-check",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--window-size=1366,900",
                "--lang=tr-TR",
            ],
        )
        self._ctx = self._browser.new_context(
            user_agent=_ua(),
            locale="tr-TR",
            timezone_id="Europe/Istanbul",
            viewport={"width": 1366, "height": 900},
            extra_http_headers={
                "Accept-Language": "tr-TR,tr;q=0.9,en;q=0.7",
                "DNT": "1",
            },
        )
        # Bot tespitini zayıflat: webdriver izini gizle, dil listesini
        # gerçek bir tr-TR Chrome ile tutarlı yap. Bulut IP'lerinden
        # gelen Akakçe/Epey isteklerinde 403'ü azaltmaya yardımcı olur.
        self._ctx.add_init_script(
            """
            Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
            Object.defineProperty(navigator, 'languages', {get: () => ['tr-TR', 'tr', 'en-US', 'en']});
            Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
            """
        )
        self._ctx.set_default_timeout(45_000)

    def html(
        self,
        url: str,
        bekle: int = 3500,
        secici: str | None = None,
        kaydir: bool = False,
    ) -> tuple[str, int, str]:
        self.baslat()
        assert self._ctx is not None
        sayfa = self._ctx.new_page()
        try:
            # Görsel/font indirmek taramayı yavaşlatır; fiyat için gerekmez.
            sayfa.route(
                "**/*",
                lambda route: route.abort()
                if route.request.resource_type in ("image", "media", "font")
                else route.continue_(),
            )
            yanit = sayfa.goto(url, wait_until="domcontentloaded", timeout=50_000)
            sayfa.wait_for_timeout(bekle)
            if secici:
                try:
                    sayfa.wait_for_selector(secici, timeout=8_000)
                except Exception:
                    pass
            if kaydir:
                for _ in range(3):
                    sayfa.mouse.wheel(0, 1400)
                    sayfa.wait_for_timeout(700)
            return sayfa.content(), (yanit.status if yanit else 0), sayfa.title()
        finally:
            sayfa.close()

    def kapat(self) -> None:
        try:
            if self._ctx:
                self._ctx.close()
            if self._browser:
                self._browser.close()
            if self._pw:
                self._pw.stop()
        except Exception:
            pass
        finally:
            self._ctx = self._browser = self._pw = None

    def __enter__(self):
        self.baslat()
        return self

    def __exit__(self, *_):
        self.kapat()


def istek(url: str, deneme: int = 2) -> str:
    """Basit, çerez tutmayan HTTP istemcisi. 200 dışını hata sayar."""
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
    """Kart metnindeki 'SEPETTE x TL' tutarını gerçek ödenecek fiyat sayar."""
    eslesme = re.search(r"sepette[^0-9]{0,12}([\d\.,]+)\s*TL", metin or "", re.I)
    if not eslesme:
        return None
    return fiyat_ayikla(eslesme.group(1) + " TL")


def _html_al(
    url: str,
    tarayici: Tarayici | None = None,
    bekle: int = 3500,
    secici: str | None = None,
) -> str:
    """
    Önce hafif HTTP dener; 403/blok gelirse Playwright tarayıcısıyla
    aynı adresi tekrar çeker. Bulut IP'lerinde Akakçe'nin HTTP 403
    vermesi bu yedek sayesinde taramayı düşürmez.
    """
    try:
        return istek(url)
    except Exception:
        if tarayici is not None:
            html, durum, _baslik = tarayici.html(url, bekle=bekle, secici=secici)
            if durum and durum >= 400:
                raise RuntimeError(f"Tarayıcıyla da alınamadı: HTTP {durum} {url}")
            return html
        with Tarayici() as gecici:
            html, durum, _baslik = gecici.html(url, bekle=bekle, secici=secici)
            if durum and durum >= 400:
                raise RuntimeError(f"Tarayıcıyla da alınamadı: HTTP {durum} {url}")
            return html


# ---------------------------------------------------------------------------
# Akakçe
# ---------------------------------------------------------------------------

def akakce_ara(sorgu: str, tarayici: Tarayici | None = None) -> list[Urun]:
    html = _html_al(
        "https://www.akakce.com/arama/?q=" + quote_plus(sorgu),
        tarayici,
        bekle=4000,
        secici="h3.pn_v8",
    )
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


def akakce_detay(url: str, tarayici: Tarayici | None = None) -> Urun:
    """Ürün sayfasındaki JSON-LD'den en düşük teklifin mağaza ve linkini alır."""
    html = _html_al(url, tarayici, bekle=4000)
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


def amazon_ara(sorgu: str, tarayici: Tarayici) -> list[Urun]:
    url = "https://www.amazon.com.tr/s?k=" + quote_plus(sorgu)

    # Önce hafif HTTP denemesi: Amazon bazen Playwright'a 503 verirken
    # normal isteği kabul ediyor.
    try:
        html = istek(url, deneme=1)
        if "api-services-support@amazon.com" not in html.lower():
            urunler = _amazon_liste_ayikla(html)
            if urunler:
                return urunler
    except Exception:
        pass

    html, durum, baslik = tarayici.html(
        url,
        bekle=4500,
        secici='[data-component-type="s-search-result"]',
    )
    alt = html.lower()
    if durum == 503 or "robot check" in baslik.lower() or "captcha" in alt:
        raise RuntimeError("Amazon bot koruması (503/CAPTCHA)")
    if "api-services-support@amazon.com" in alt:
        raise RuntimeError("Amazon isteği reddetti")

    return _amazon_liste_ayikla(html)


_AMAZON_TECH_ANAHTARLAR = (
    "telefon", "laptop", "notebook", "bilgisayar", "kulaklık", "kulaklik",
    "ekran kartı", "ekran karti", "ssd", "akıllı saat", "playstation",
    "xbox", "nintendo", "tablet", "monitör", "klavye", "mouse", "drone",
    "kamera", "iphone", "galaxy", "redmi", "poco", "ps5", "apple watch",
)


def _amazon_firsat_kartlari(html: str) -> list[Urun]:
    """Günün Fırsatları sayfasındaki .a-cardui / deal kartlarını çözer."""
    soup = BeautifulSoup(html, "html.parser")
    urunler: list[Urun] = []
    kartlar = soup.select('[id^="deal"], .a-cardui')
    for kart in kartlar:
        fiyat_el = kart.select_one(".a-price .a-offscreen") or kart.select_one(".a-offscreen")
        if not fiyat_el:
            continue
        fiyat = fiyat_ayikla(fiyat_el.get_text(" ", strip=True))
        if not fiyat:
            continue
        adaylar = [
            a for a in kart.select("a[href]") if "/dp/" in (a.get("href") or "")
        ]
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


def amazon_firsat_sayfasi(tarayici: Tarayici | None = None) -> list[dict]:
    """Amazon TR Günün Fırsatları sayfasını sözlük listesi olarak okur.

    Bot koruması varsa RuntimeError fırlatır; canlı döngü bunu loglayıp
    diğer kategorilerle devam eder.
    """
    url = "https://www.amazon.com.tr/gp/goldbox?ref_=nav_cs_gb"
    urunler: list[Urun] = []

    try:
        html = istek(url, deneme=1)
        if "api-services-support@amazon.com" not in html.lower():
            urunler = _amazon_liste_ayikla(html)
    except Exception:
        urunler = []

    if not urunler:
        if tarayici is None:
            raise RuntimeError("Amazon fırsat sayfası okunamadı (bot koruması)")
        html, durum, baslik = tarayici.html(
            url,
            bekle=4500,
            secici='[data-component-type="s-search-result"]',
        )
        alt = html.lower()
        if durum == 503 or "robot check" in baslik.lower() or "captcha" in alt:
            raise RuntimeError("Amazon bot koruması (503/CAPTCHA)")
        if "api-services-support@amazon.com" in alt:
            raise RuntimeError("Amazon isteği reddetti")
        urunler = _amazon_liste_ayikla(html)
        if not urunler:
            urunler = _amazon_firsat_kartlari(html)

    if not urunler:
        raise RuntimeError("Amazon fırsat sayfasında ürün kartı bulunamadı")

    # Bu bot teknoloji fırsatları içindir; sayfadaki her kategori değil,
    # yalnızca teknoloji başlıklı kartlar akışa girer.
    teknoloji = [
        u for u in urunler
        if any(k in u.baslik.casefold() for k in _AMAZON_TECH_ANAHTARLAR)
    ]
    if teknoloji:
        urunler = teknoloji

    return [
        {
            "ad": u.baslik,
            "link": u.link,
            "fiyat": u.fiyat,
            "dusus": 0,
            "kategori": "Amazon Fırsatları",
            "site": u.site,
            "magaza": u.magaza,
            "kaynak": "Günün Fırsatları",
        }
        for u in urunler
    ]


def amazon_urun(url: str, tarayici: Tarayici | None = None) -> Urun:
    html = ""
    soup = None
    try:
        html = istek(url)
        soup = BeautifulSoup(html, "html.parser")
        if "api-services-support@amazon.com" in html.lower():
            soup = None
    except Exception:
        soup = None
    if soup is None:
        if not tarayici:
            raise RuntimeError("Amazon ürün sayfasına erişilemedi")
        html, _, _ = tarayici.html(url, bekle=3500)
        soup = BeautifulSoup(html, "html.parser")

    baslik_el = soup.select_one("#productTitle") or soup.select_one("h1")
    fiyat_el = (
        soup.select_one("#corePrice_feature_div .a-offscreen")
        or soup.select_one("#corePriceDisplay_desktop_feature_div .a-offscreen")
        or soup.select_one(".a-price .a-offscreen")
    )
    fiyat = fiyat_ayikla(fiyat_el.get_text(" ", strip=True)) if fiyat_el else None
    if not baslik_el or not fiyat:
        raise RuntimeError("Amazon ürün fiyatı okunamadı")
    return Urun("Amazon TR", baslik_el.get_text(" ", strip=True), fiyat, url, "Amazon TR")


# ---------------------------------------------------------------------------
# Trendyol
# ---------------------------------------------------------------------------

def trendyol_ara(sorgu: str, tarayici: Tarayici) -> list[Urun]:
    html, _, _ = tarayici.html(
        "https://www.trendyol.com/sr?q=" + quote_plus(sorgu) + "&siralama=artanfiyat",
        bekle=4000,
        secici='[data-testid="product-card"]',
    )
    soup = BeautifulSoup(html, "html.parser")
    urunler: list[Urun] = []
    for kart in soup.select('[data-testid="product-card"]'):
        baslik_el = kart.select_one(".product-name") or kart.select_one("h2")
        fiyat_el = kart.select_one(".price-section")
        a = kart if kart.name == "a" else kart.select_one("a[href]")
        if not baslik_el or not fiyat_el or not a:
            continue
        fiyat = fiyat_ayikla(fiyat_el.get_text(" ", strip=True))
        if not fiyat:
            continue
        urunler.append(
            Urun(
                site="Trendyol",
                baslik=baslik_el.get_text(" ", strip=True),
                fiyat=fiyat,
                link=urljoin("https://www.trendyol.com", a.get("href", "")),
                magaza="Trendyol",
            )
        )
    return _tekille(urunler)[:SITE_BASINA_ADAY]


def trendyol_urun(url: str, tarayici: Tarayici | None = None) -> Urun:
    if not tarayici:
        raise RuntimeError("Trendyol için tarayıcı gerekli")
    html, _, _ = tarayici.html(url, bekle=3500)
    soup = BeautifulSoup(html, "html.parser")

    veri = jsonld_product(soup)
    if veri:
        urun = jsonld_den_urun(url, veri, "Trendyol", "Trendyol")
        if urun:
            return urun

    baslik_el = soup.select_one("h1")
    fiyat_el = (
        soup.select_one(".prc-dsc")
        or soup.select_one(".price-section")
        or soup.select_one('[data-testid="price-current-price"]')
    )
    fiyat = fiyat_ayikla(fiyat_el.get_text(" ", strip=True)) if fiyat_el else None
    if not baslik_el or not fiyat:
        raise RuntimeError("Trendyol ürün fiyatı okunamadı")
    return Urun("Trendyol", baslik_el.get_text(" ", strip=True), fiyat, url, "Trendyol")


# ---------------------------------------------------------------------------
# Hepsiburada
# ---------------------------------------------------------------------------

def hepsiburada_ara(sorgu: str, tarayici: Tarayici) -> list[Urun]:
    html, durum, baslik = tarayici.html(
        "https://www.hepsiburada.com/ara?q=" + quote_plus(sorgu) + "&siralama=artanfiyat",
        bekle=4500,
        secici='[data-test-id="product-card"]',
    )
    alt = html.lower()
    if durum == 403 or "güvenlik" in baslik.lower() or "guvenlik" in alt:
        raise RuntimeError("Hepsiburada güvenlik duvarı (403)")

    soup = BeautifulSoup(html, "html.parser")
    urunler: list[Urun] = []
    kartlar = soup.select('[data-test-id="product-card"]')
    if not kartlar:
        kartlar = soup.select('li[class*="productListContent"]')
    for kart in kartlar:
        baslik_el = kart.select_one('[data-test-id="product-card-title"]') or kart.select_one(
            '[class*="productName"]'
        )
        fiyat_el = kart.select_one('[data-test-id="price-current-price"]') or kart.select_one(
            '[class*="price"]'
        )
        a = kart.select_one("a[href]")
        if not baslik_el or not fiyat_el or not a:
            continue
        fiyat = fiyat_ayikla(fiyat_el.get_text(" ", strip=True))
        if not fiyat:
            continue
        urunler.append(
            Urun(
                site="Hepsiburada",
                baslik=baslik_el.get_text(" ", strip=True),
                fiyat=fiyat,
                link=urljoin("https://www.hepsiburada.com", a.get("href", "")),
                magaza="Hepsiburada",
            )
        )
    return _tekille(urunler)[:SITE_BASINA_ADAY]


def hepsiburada_urun(url: str, tarayici: Tarayici | None = None) -> Urun:
    if not tarayici:
        raise RuntimeError("Hepsiburada için tarayıcı gerekli")
    html, durum, baslik = tarayici.html(url, bekle=3500)
    if durum == 403 or "güvenlik" in baslik.lower():
        raise RuntimeError("Hepsiburada güvenlik duvarı (403)")
    soup = BeautifulSoup(html, "html.parser")

    veri = jsonld_product(soup)
    if veri:
        urun = jsonld_den_urun(url, veri, "Hepsiburada", "Hepsiburada")
        if urun:
            return urun

    baslik_el = soup.select_one("h1")
    fiyat_el = soup.select_one('[data-test-id="price-current-price"]')
    fiyat = fiyat_ayikla(fiyat_el.get_text(" ", strip=True)) if fiyat_el else None
    if not baslik_el or not fiyat:
        raise RuntimeError("Hepsiburada ürün fiyatı okunamadı")
    return Urun("Hepsiburada", baslik_el.get_text(" ", strip=True), fiyat, url, "Hepsiburada")


# ---------------------------------------------------------------------------
# Cimri
# ---------------------------------------------------------------------------

def cimri_ara(sorgu: str, tarayici: Tarayici) -> list[Urun]:
    html, durum, baslik = tarayici.html(
        "https://www.cimri.com/arama?q=" + quote_plus(sorgu),
        bekle=5000,
    )
    alt = html.lower()
    if "cloudflare" in alt or "attention required" in baslik.lower() or durum == 403:
        raise RuntimeError("Cimri Cloudflare koruması (403)")

    soup = BeautifulSoup(html, "html.parser")
    urunler: list[Urun] = []

    # Cimri ürün sayfaları genelde "...-fiyatlari" ile biter.
    for a in soup.select('a[href*="-fiyatlari"]'):
        metin = a.get_text(" ", strip=True)
        if len(metin) < 8:
            continue
        kapsayici = a
        fiyat = None
        for _ in range(4):
            kapsayici = kapsayici.parent
            if kapsayici is None:
                break
            fiyat = fiyat_ayikla(kapsayici.get_text(" ", strip=True)[:500])
            if fiyat:
                break
        if not fiyat:
            continue
        urunler.append(
            Urun(
                site="Cimri",
                baslik=metin[:220],
                fiyat=fiyat,
                link=urljoin("https://www.cimri.com", a.get("href", "")),
                magaza="Cimri (en düşük teklif)",
            )
        )
    return _tekille(urunler)[:SITE_BASINA_ADAY]


def cimri_urun(url: str, tarayici: Tarayici | None = None) -> Urun:
    if not tarayici:
        raise RuntimeError("Cimri için tarayıcı gerekli")
    html, durum, _ = tarayici.html(url, bekle=4000)
    if durum == 403:
        raise RuntimeError("Cimri Cloudflare koruması (403)")
    soup = BeautifulSoup(html, "html.parser")

    veri = jsonld_product(soup)
    if veri:
        urun = jsonld_den_urun(url, veri, "Cimri", "Cimri")
        if urun:
            return urun

    baslik_el = soup.select_one("h1")
    fiyat_el = soup.select_one('[class*="price"]')
    fiyat = fiyat_ayikla(fiyat_el.get_text(" ", strip=True)) if fiyat_el else None
    if not baslik_el or not fiyat:
        raise RuntimeError("Cimri ürün fiyatı okunamadı")
    return Urun("Cimri", baslik_el.get_text(" ", strip=True), fiyat, url, "Cimri")


# ---------------------------------------------------------------------------
# İtopya
# ---------------------------------------------------------------------------

def itopya_ara(sorgu: str, tarayici: Tarayici) -> list[Urun]:
    html, _, _ = tarayici.html(
        "https://www.itopya.com/ara?bul=" + quote_plus(sorgu),
        bekle=3000,
        secici=".product",
    )
    soup = BeautifulSoup(html, "html.parser")
    adaylar: list[Urun] = []
    for kart in soup.select(".product")[:8]:
        a = kart.select_one("a.title") or kart.select_one(".product-image a")
        if not a:
            continue
        baslik = a.get_text(" ", strip=True) or a.get("title", "")
        if not baslik:
            continue
        link = urljoin("https://www.itopya.com", a.get("href", ""))
        adaylar.append(Urun("İtopya", baslik, 0.0, link, "İtopya"))

    # Liste sayfası fiyatları JS ile boş geliyor; ilk adayların ürün
    # sayfasındaki JSON-LD'sinden fiyat çekiyoruz.
    urunler: list[Urun] = []
    for aday in adaylar[:4]:
        try:
            detay_html = istek(aday.link)
            veri = jsonld_product(BeautifulSoup(detay_html, "html.parser"))
            if not veri:
                continue
            urun = jsonld_den_urun(aday.link, veri, "İtopya", "İtopya")
            if urun and urun.fiyat > 0:
                urunler.append(urun)
        except Exception:
            continue
        time.sleep(random.uniform(0.6, 1.1))
    return _tekille(urunler)[:SITE_BASINA_ADAY]


def itopya_urun(url: str) -> Urun:
    html = istek(url)
    soup = BeautifulSoup(html, "html.parser")
    veri = jsonld_product(soup)
    if veri:
        urun = jsonld_den_urun(url, veri, "İtopya", "İtopya")
        if urun and urun.fiyat > 0:
            return urun
    raise RuntimeError("İtopya ürün fiyatı bulunamadı (stok dışı olabilir)")


# ---------------------------------------------------------------------------
# Epey, N11, Pazarama (yedek/paralel kaynaklar)
# ---------------------------------------------------------------------------

def epey_ara(sorgu: str, tarayici: Tarayici) -> list[Urun]:
    """Epey arama sonuçları (Cloudflare nedeniyle yalnızca tarayıcıyla)."""
    html, durum, _baslik = tarayici.html(
        "https://www.epey.com/ara/?ara=" + quote_plus(sorgu),
        bekle=4500,
        secici="a.cell",
    )
    if durum == 403:
        raise RuntimeError("Epey Cloudflare koruması (403)")
    if durum >= 400:
        raise RuntimeError(f"Epey HTTP {durum}")

    soup = BeautifulSoup(html, "html.parser")
    urunler: list[Urun] = []
    for a in soup.select("a.cell"):
        href = a.get("href") or ""
        metin = a.get_text(" ", strip=True)
        fiyat = fiyat_ayikla(metin)
        if not fiyat or not href:
            continue
        baslik = re.sub(r"\s*\d[\d\.,]*\s*TL.*$", "", metin).strip()
        baslik = re.sub(r"^Kategori Dışı Ürün\s+", "", baslik)
        if not baslik:
            continue
        site_esles = re.search(r"(\d+)\s+site", metin)
        magaza = f"Epey ({site_esles.group(1)} site)" if site_esles else "Epey"
        urunler.append(
            Urun("Epey", baslik, fiyat, urljoin("https://www.epey.com", href), magaza)
        )
    return _tekille(urunler)[:SITE_BASINA_ADAY]


def n11_ara(sorgu: str, tarayici: Tarayici) -> list[Urun]:
    html = _html_al(
        "https://www.n11.com/arama?q=" + quote_plus(sorgu),
        tarayici,
        bekle=4000,
        secici="a.product-item",
    )
    soup = BeautifulSoup(html, "html.parser")
    urunler: list[Urun] = []
    for kart in soup.select("a.product-item"):
        href = kart.get("href") or ""
        # Başlık görsel kapsayıcısının title özniteliğinde taşınıyor
        # (bazı kartlarda img alt="SQUARE" gibi yer tutucu olabiliyor).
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


def pazarama_ara(sorgu: str, tarayici: Tarayici) -> list[Urun]:
    html = _html_al(
        "https://www.pazarama.com/arama?q=" + quote_plus(sorgu),
        tarayici,
        bekle=4500,
        secici=".product-card",
    )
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


def _sayfadan_urun(url: str, site: str, tarayici: Tarayici | None = None) -> Urun:
    """Ürün sayfasından: önce JSON-LD, olmazsa h1 + ilk TL fiyatı."""
    html = _html_al(url, tarayici, bekle=4000)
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


def epey_urun(url: str, tarayici: Tarayici | None = None) -> Urun:
    return _sayfadan_urun(url, "Epey", tarayici)


def n11_urun(url: str, tarayici: Tarayici | None = None) -> Urun:
    return _sayfadan_urun(url, "N11", tarayici)


def pazarama_urun(url: str, tarayici: Tarayici | None = None) -> Urun:
    return _sayfadan_urun(url, "Pazarama", tarayici)


# ---------------------------------------------------------------------------
# Doğrudan URL yönlendirici
# ---------------------------------------------------------------------------

def url_tara(url: str, tarayici: Tarayici | None = None) -> Urun:
    host = urlparse(url).netloc.lower()
    if "akakce.com" in host:
        return akakce_detay(url)
    if "trendyol.com" in host:
        return trendyol_urun(url, tarayici)
    if "amazon." in host:
        return amazon_urun(url, tarayici)
    if "hepsiburada.com" in host:
        return hepsiburada_urun(url, tarayici)
    if "cimri.com" in host:
        return cimri_urun(url, tarayici)
    if "itopya.com" in host:
        return itopya_urun(url)
    if "epey.com" in host:
        return epey_urun(url, tarayici)
    if "n11.com" in host:
        return n11_urun(url, tarayici)
    if "pazarama.com" in host:
        return pazarama_urun(url, tarayici)

    # Bilinmeyen mağaza: JSON-LD, olmazsa h1 + ilk TL fiyatı.
    html = istek(url)
    soup = BeautifulSoup(html, "html.parser")
    veri = jsonld_product(soup)
    if veri:
        urun = jsonld_den_urun(url, veri, host, host)
        if urun:
            return urun
    baslik_el = soup.select_one("h1")
    metin = soup.get_text(" ", strip=True)[:4000]
    fiyat = fiyat_ayikla(metin)
    if not baslik_el or not fiyat:
        raise RuntimeError("Bu siteden fiyat okunamadı")
    return Urun(host, baslik_el.get_text(" ", strip=True), fiyat, url, host)


# ---------------------------------------------------------------------------
# Arama motorları ve alaka filtresi
# ---------------------------------------------------------------------------

ARAMA_FONKSIYONLARI = [
    ("Akakçe", akakce_ara),
    ("Trendyol", trendyol_ara),
    ("Amazon TR", amazon_ara),
    ("Hepsiburada", hepsiburada_ara),
    ("Cimri", cimri_ara),
    ("İtopya", itopya_ara),
    ("Epey", epey_ara),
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
    """Arama sonucunun gerçekten aranan ürünle ilgili olup olmadığını ölçer."""
    istenen = _tokenler(sorgu)
    if not istenen:
        return True
    baslik_norm = _norm(baslik)
    baslik_tokenleri = set(baslik_norm.split())

    # Model numaraları (4070, 5, 128gb) mutlaka başlıkta olmalı.
    sayisal = [t for t in istenen if any(c.isdigit() for c in t)]
    for t in sayisal:
        if t not in baslik_tokenleri:
            return False

    eslesen = sum(1 for t in istenen if t in baslik_tokenleri)
    return eslesen >= max(1, int(len(istenen) * 0.5 + 0.999))
