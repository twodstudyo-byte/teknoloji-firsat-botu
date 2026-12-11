"""
Telegram uzaktan kumanda botu.

Sadece TELEGRAM_CHAT_ID ile eşleşen sohbetten gelen komutları kabul eder:
    /baslat                    canlı geniş tarama akışını başlat (7/24)
    /durdur                    canlı akışı duraklat
    /ekle <link, ürün adı veya kategori> [hedef fiyat]
    /liste
    /sil <no>
    /tara
    /durum
    /yardim

Çalıştırma:
    python telegram_bot.py            # sadece komutları dinler
    python telegram_bot.py --dongu    # ayrıca 30 dakikada bir kendi tarar
"""
from __future__ import annotations

import argparse
import html
import re
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

import requests

from ayarlar import (
    ABONELER_DOSYASI,
    BILDIRIM_SOGUMA_SAATI,
    GECMIS_DOSYASI,
    MIN_INDIRIM_ORANI,
    TAKIP_DOSYASI,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_ID,
    TREND_DURUM_DOSYASI,
    fiyat_gecmisi_oku,
    json_oku,
    json_yaz,
    log,
    takip_listesi_oku,
    tl_formatla,
)
from bildirim import aktif_abone_idleri, aboneleri_oku, telegram_gonder
from fiyat_takip import canli_dongu, tara_ve_bildir
from magaza_tarayici import fiyat_ayikla
from trend_bulucu import genis_kaynak_bul, trend_mesaji, trend_takibe_al, trendleri_getir

API = "https://api.telegram.org/bot{token}/{metot}"
TARAMA_KILIDI = threading.Lock()


def _kacis(metin) -> str:
    return html.escape(str(metin or ""), quote=True)


def yardim_metni() -> str:
    return (
        "🤖 <b>Teknoloji Fırsat Botu</b>\n\n"
        "<b>Komutlar</b>\n"
        "• <code>/baslat</code> — geniş canlı tarama akışını başlat (7/24)\n"
        "• <code>/durdur</code> — canlı akışı duraklat\n"
        "• <code>/ekle RTX 4070 ekran kartı</code> — kelimeyi takibe al\n"
        "• <code>/ekle &lt;ürün linki&gt;</code> — doğrudan ürünü takibe al\n"
        "• <code>/ekle AirPods Pro 2 15000</code> — hedef fiyatla ekle\n"
        "• <code>/ekle Ekran Kartları</code> — kategori havuzuna ekle\n"
        "• <code>/ekle M.2 SSD</code> · <code>/ekle Amazon Günün Fırsatları</code>\n"
        "• <code>/liste</code> — takip listesi, fiyatlar ve ürün linkleri\n"
        "• <code>/trend</code> — Türkiye'de trend olan ürünleri göster / takibe al\n"
        "• <code>/sil 2</code> — listeden 2 numaralı ürünü çıkar\n"
        "• <code>/tara</code> — beklemeden hemen tara (fırsatlar tek tek gelir)\n"
        "• <code>/sifirla</code> — bot hafızasını sıfırla ve tüm listeyi baştan tara\n"
        "• <code>/abone_ekle &lt;telegram_id&gt; &lt;gun&gt;</code> — telefoncu abonesi ekle (admin)\n"
        "• <code>/abone_sil &lt;telegram_id&gt;</code> — abone erişimini kapat (admin)\n"
        "• <code>/aboneler</code> — aktif aboneler ve kalan günler (admin)\n"
        "• <code>/hesapla iPhone 13 128GB pil 84 ekran değişen var</code> — 2. el/takas fiyatı (aboneler)\n"
        "• <code>/ilan iPhone 14 Pro 256GB pil 90 hatasız TR 48.500 TL</code> — hazır ilan metinleri (aboneler)\n"
        "• <code>/durum</code> — bot ve canlı akış durumu\n\n"
        "📬 Bulunan her fırsat, liste beklemeden <b>tek tek</b> mesaj olarak gelir "
        "(aynı ürün aynı fiyattan tekrar atılmaz).\n\n"
        "💬 Komut yazmadan ürün adı da gönderebilirsin: "
        "<code>iPhone 16 Pro Max</code> yazman yeterli, otomatik takibe alınır. "
        "Birden çok ürünü alt alta yazabilirsin.\n\n"
        f"⚙️ Gerçek indirim eşiği: %{MIN_INDIRIM_ORANI:g} düşüş · "
        f"bildirim soğuması: {BILDIRIM_SOGUMA_SAATI:g} saat\n"
        "🔒 Yalnızca yetkili sohbet komut verebilir."
    )


def hedef_fiyat_ayikla(metin: str) -> tuple[str, float | None]:
    """
    Son token'ı hedef fiyat olarak ayıklar. 'RTX 4070' gibi model
    numaralarını yanlışlıkla hedef sanmamak için TL eki, ondalık ayraç
    veya 10.000+ değer aranır.
    """
    metin = metin.strip()
    m = re.search(
        r"\s+(?:hedef(?:i)?\s*[:=]?\s*)?"
        r"(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+)\s*(tl|₺)?\s*$",
        metin,
        re.I,
    )
    if not m:
        return metin, None
    ham, ek = m.group(1), m.group(2)
    deger = fiyat_ayikla(ham)
    fiyat_gibi = bool(
        ek
        or "," in ham
        or "." in ham
        or (deger is not None and deger >= 10_000)
    )
    temiz = metin[: m.start()].strip()
    if not fiyat_gibi or not temiz or not deger:
        return metin, None
    return temiz, float(deger)


def _link_mi(deger: str) -> bool:
    alt = deger.lower().strip()
    return alt.startswith("http://") or alt.startswith("https://") or alt.startswith("www.")


def _link_normalize(deger: str) -> str:
    deger = deger.strip()
    if deger.lower().startswith("www."):
        return "https://" + deger
    return deger


def komut_ekle(metin: str) -> str:
    # Birden çok satır gönderildiyse her satırı ayrı ürün say.
    satirlar = [s.strip() for s in metin.splitlines() if s.strip()]
    if len(satirlar) > 1:
        parcalar = [komut_ekle(s) for s in satirlar]
        eklenen = sum(1 for p in parcalar if p.startswith("✅"))
        baslik = f"📥 <b>{len(satirlar)} satır işlendi · {eklenen} yeni ürün</b>\n\n"
        return baslik + "\n".join(parcalar)

    deger, hedef = hedef_fiyat_ayikla(metin)
    if not deger:
        return "❌ Kullanım: <code>/ekle &lt;link, ürün adı veya kategori&gt; [hedef fiyat]</code>"

    # Kategori / fırsat sayfası adı yazıldıysa geniş tarama havuzuna ekle.
    genis = None if _link_mi(deger) else genis_kaynak_bul(deger)
    ad = None
    filtre_kelimeler: list[str] = []
    if genis:
        tip = genis["tip"]
        deger = genis["deger"]
        ad = genis["ad"]
        filtre_kelimeler = genis.get("filtre_kelimeler") or []
        hedef = None
    elif _link_mi(deger):
        tip = "url"
        deger = _link_normalize(deger)
    else:
        tip = "kelime"

    liste = takip_listesi_oku()
    for mevcut in liste:
        if str(mevcut.get("deger", "")).strip().lower() == deger.lower() and (
            mevcut.get("tip") == tip or tip == "kelime"
        ):
            return "ℹ️ Bu ürün/kategori zaten takip listesinde."

    yeni_id = max((int(x.get("id", 0)) for x in liste), default=0) + 1
    yeni = {
        "id": yeni_id,
        "tip": tip,
        "deger": deger,
        "hedef_fiyat": hedef,
        "eklenme": datetime.now().isoformat(timespec="seconds"),
    }
    if ad:
        yeni["ad"] = ad
    if filtre_kelimeler:
        yeni["filtre_kelimeler"] = filtre_kelimeler
    if tip in ("kategori", "indirim_sayfasi"):
        yeni["kaynak"] = "genis_tarama"
    liste.append(yeni)
    json_yaz(TAKIP_DOSYASI, liste)

    hedef_satiri = f"\n🎯 Hedef fiyat: <b>{tl_formatla(hedef)}</b>" if hedef else ""
    if tip == "url":
        urun_satiri = f'📦 <b><a href="{_kacis(deger)}">Ürün linki</a></b>'
        alt_bilgi = "İlk fiyatı görmek için <code>/tara</code> yazabilirsin."
    elif tip == "kategori":
        urun_satiri = f"📂 <b>{_kacis(ad or deger)}</b> kategorisi"
        alt_bilgi = (
            "Bu kategorideki her gerçek fırsat tek tek mesaj olarak gelecek. "
            "Canlı akış: <code>/baslat</code>"
        )
    elif tip == "indirim_sayfasi":
        urun_satiri = f"🔥 <b>{_kacis(ad or deger)}</b> fırsat sayfası"
        alt_bilgi = (
            "Sayfadaki yeni fırsatlar tek tek mesaj olarak gelecek. "
            "Canlı akış: <code>/baslat</code>"
        )
    else:
        urun_satiri = f"📦 <b>{_kacis(deger[:120])}</b>"
        alt_bilgi = "İlk fiyatı görmek için <code>/tara</code> yazabilirsin."
    return (
        f"✅ Takibe alındı (#{yeni_id})\n"
        f"{urun_satiri}{hedef_satiri}\n\n"
        f"{alt_bilgi}"
    )


def komut_liste() -> str:
    liste = takip_listesi_oku()
    if not liste:
        return "📋 Takip listesi boş. <code>/ekle ürün adı</code> ile başla."

    gecmis = fiyat_gecmisi_oku().get("urunler", {})
    satirlar = [f"📋 <b>TAKİP LİSTESİ ({len(liste)})</b>", ""]
    for i, item in enumerate(liste, 1):
        kayit = gecmis.get(str(item.get("id")), {})
        fiyat = kayit.get("son_fiyat") or kayit.get("en_dusuk_fiyat")
        magaza = kayit.get("son_magaza") or kayit.get("en_dusuk_magaza") or "-"
        hedef = item.get("hedef_fiyat")
        ad = str(item.get("ad") or item.get("deger") or "")
        link = kayit.get("son_link") or kayit.get("en_dusuk_link") or ""
        if not link and item.get("tip") == "url":
            link = str(item.get("deger") or "")
        isim = _kacis(ad[:80])
        if link:
            satirlar.append(f'<b>{i}.</b> <a href="{_kacis(link)}">{isim}</a>')
        else:
            satirlar.append(f"<b>{i}.</b> {isim}")
        if fiyat:
            satirlar.append(
                f"   💰 Son: <b>{tl_formatla(float(fiyat))}</b> · 🏪 {_kacis(magaza)[:40]}"
            )
        else:
            satirlar.append("   💰 Henüz taranmadı")
        if item.get("kaynak") == "trend":
            satirlar.append("   🔥 Trend ürün (otomatik eklendi)")
        if item.get("kaynak") == "trend-telefon":
            satirlar.append("   📱 Trend telefon modeli (otomatik eklendi)")
        if item.get("tip") == "kategori":
            satirlar.append("   📂 Kategori havuzu — fırsatlar tek tek gelecek")
        if item.get("tip") == "indirim_sayfasi":
            satirlar.append("   🔥 Fırsat sayfası — yenilikler tek tek gelecek")
        if hedef:
            durum = "✅ altında" if fiyat and float(fiyat) <= float(hedef) else ""
            satirlar.append(f"   🎯 Hedef: {tl_formatla(float(hedef))} {durum}")
        # Ürün adı zaten linkli; ayrıca "Ürüne git" satırı listeyi şişiriyordu.
    satirlar.append("")
    satirlar.append("Silme: <code>/sil &lt;no&gt;</code>")
    return "\n".join(satirlar)


def komut_trend() -> str:
    """Trendleri arka planda toplar; komut hemen yanıtlanır."""
    if not TARAMA_KILIDI.acquire(blocking=False):
        return "⏳ Zaten bir tarama/trend güncellemesi sürüyor. Birazdan tekrar dene."

    def isi_yap() -> None:
        try:
            trendler = trendleri_getir()
            sonuc = trend_takibe_al(zorla=True, bildir=False, trendler=trendler)
            telegram_gonder(trend_mesaji(trendler, sonuc))
        except Exception as hata:
            log(f"Trend hatası: {hata}")
            telegram_gonder(f"❌ Trend listesi alınamadı: {_kacis(str(hata)[:250])}")
        finally:
            TARAMA_KILIDI.release()

    threading.Thread(target=isi_yap, daemon=True).start()
    return "🔍 Türkiye'deki trend teknoloji ürünleri toplanıyor, birkaç saniye…"


def komut_sil(metin: str) -> str:
    try:
        no = int(metin.strip().split()[0])
    except (IndexError, ValueError):
        return "❌ Kullanım: <code>/sil &lt;no&gt;</code> (numarayı /liste'den al)"
    liste = takip_listesi_oku()
    if no < 1 or no > len(liste):
        return f"❌ Geçersiz numara. Listede {len(liste)} ürün var."
    cikarilan = liste.pop(no - 1)
    json_yaz(TAKIP_DOSYASI, liste)

    gecmis = fiyat_gecmisi_oku()
    gecmis.get("urunler", {}).pop(str(cikarilan.get("id")), None)
    gecmis["son_guncelleme"] = datetime.now().isoformat(timespec="seconds")
    json_yaz(GECMIS_DOSYASI, gecmis)
    return f"🗑️ Silindi: <b>{_kacis(str(cikarilan.get('deger'))[:120])}</b>"


# --- Canlı akış durumu (/baslat - /durdur) ---
_AKIS_KILIDI = threading.Lock()
_AKIS = {"aktif": False, "thread": None}


def _akis_aktif_mi() -> bool:
    with _AKIS_KILIDI:
        return bool(_AKIS["aktif"])


def _canli_isi() -> None:
    try:
        canli_dongu(devam_mi=_akis_aktif_mi, kilid=TARAMA_KILIDI)
    except Exception as hata:
        log(f"Canlı akış hatası: {hata}")
    finally:
        with _AKIS_KILIDI:
            _AKIS["aktif"] = False
            _AKIS["thread"] = None


def _akis_baslat() -> bool:
    """Canlı akış thread'ini başlatır; zaten çalışıyorsa False döner."""
    with _AKIS_KILIDI:
        thread = _AKIS.get("thread")
        if _AKIS["aktif"] and thread is not None and thread.is_alive():
            return False
        _AKIS["aktif"] = True
        thread = threading.Thread(target=_canli_isi, daemon=True, name="canli-akis")
        _AKIS["thread"] = thread
        thread.start()
        return True


def komut_baslat() -> str:
    if _akis_baslat():
        log("Canlı akış /baslat ile başlatıldı.")
        return (
            "▶️ <b>Canlı geniş tarama başlatıldı.</b>\n\n"
            "Kategoriler ve fırsat sayfaları sırayla geziliyor; bulunan her "
            "fırsat <b>tek tek</b> mesaj olarak buraya gelecek.\n"
            "Durdurmak için: <code>/durdur</code>"
        )
    return "▶️ Canlı akış zaten çalışıyor.\nDurdurmak için: <code>/durdur</code>"


def komut_durdur() -> str:
    with _AKIS_KILIDI:
        aktifti = bool(_AKIS["aktif"])
        _AKIS["aktif"] = False
    if aktifti:
        log("Canlı akış /durdur ile durduruldu.")
        return "⏸️ <b>Canlı akış durduruldu.</b>\nDevam etmek için: <code>/baslat</code>"
    return "⏸️ Canlı akış zaten durgun.\nBaşlatmak için: <code>/baslat</code>"


def _abone_bitis_parse(deger) -> datetime | None:
    try:
        tarih = datetime.fromisoformat(str(deger or ""))
    except ValueError:
        return None
    if tarih.tzinfo is None:
        tarih = tarih.replace(tzinfo=timezone.utc)
    return tarih


def komut_abone_ekle(metin: str) -> str:
    parcalar = metin.strip().split()
    if len(parcalar) < 2:
        return "❌ Kullanım: <code>/abone_ekle &lt;telegram_id&gt; &lt;gun&gt;</code>"
    telegram_id = parcalar[0].strip()
    try:
        gun = float(parcalar[1])
    except ValueError:
        return "❌ Gün sayı olmalı. Örnek: <code>/abone_ekle 123456789 30</code>"
    if gun <= 0:
        return "❌ Gün 0'dan büyük olmalı."

    liste = aboneleri_oku()
    simdi_dt = datetime.now(timezone.utc)
    for abone in liste:
        if str(abone.get("telegram_id")) == telegram_id:
            bitis = _abone_bitis_parse(abone.get("bitis"))
            baslangic = max(simdi_dt, bitis) if bitis else simdi_dt
            yeni_bitis = baslangic + timedelta(days=gun)
            abone["bitis"] = yeni_bitis.isoformat(timespec="seconds")
            abone["gun"] = gun
            json_yaz(ABONELER_DOSYASI, liste)
            kalan = (yeni_bitis - simdi_dt).total_seconds() / 86400
            return (
                f"✅ Abone uzatıldı: <code>{_kacis(telegram_id)}</code>\n"
                f"📅 Kalan: ~{kalan:.0f} gün · Bitiş: {_kacis(str(yeni_bitis.date()))}"
            )

    yeni_bitis = simdi_dt + timedelta(days=gun)
    liste.append(
        {
            "telegram_id": telegram_id,
            "eklenme": datetime.now().isoformat(timespec="seconds"),
            "gun": gun,
            "bitis": yeni_bitis.isoformat(timespec="seconds"),
        }
    )
    json_yaz(ABONELER_DOSYASI, liste)
    telegram_gonder(
        "👋 <b>EsnafCep Pro'ya hoş geldiniz!</b>\n\n"
        "📱 Sıfır cihaz al-sat fırsatları anında burada olacak.\n"
        "🧮 2. el / takas için cihaz bilgisini doğrudan yazın "
        "(örn. <i>iPhone 13 128GB pil 84 ekran değişen var</i>) "
        "veya <code>/hesapla ...</code> kullanın.\n"
        "📣 İlan için: <code>/ilan iPhone 14 Pro 256GB pil 90 hatasız TR 48.500 TL</code>\n"
        f"📅 Abonelik bitiş: {_kacis(str(yeni_bitis.date()))}",
        chat_id=telegram_id,
    )
    return (
        f"✅ Abone eklendi: <code>{_kacis(telegram_id)}</code>\n"
        f"📅 Süre: {gun:g} gün · Bitiş: {_kacis(str(yeni_bitis.date()))}"
    )


def komut_abone_sil(metin: str) -> str:
    parcalar = metin.strip().split()
    if not parcalar:
        return "❌ Kullanım: <code>/abone_sil &lt;telegram_id&gt;</code>"
    telegram_id = parcalar[0].strip()
    liste = aboneleri_oku()
    yeni = [a for a in liste if str(a.get("telegram_id")) != telegram_id]
    if len(yeni) == len(liste):
        return f"ℹ️ Abone bulunamadı: <code>{_kacis(telegram_id)}</code>"
    json_yaz(ABONELER_DOSYASI, yeni)
    return f"🗑️ Abone silindi: <code>{_kacis(telegram_id)}</code>"


def komut_aboneler() -> str:
    liste = aboneleri_oku()
    if not liste:
        return "👥 Abone yok.\nEklemek için: <code>/abone_ekle &lt;telegram_id&gt; &lt;gun&gt;</code>"
    simdi_dt = datetime.now(timezone.utc)
    satirlar = [f"👥 <b>ABONELER ({len(liste)})</b>", ""]
    aktif_sayisi = 0
    for abone in liste:
        bitis = _abone_bitis_parse(abone.get("bitis"))
        telegram_id = _kacis(str(abone.get("telegram_id")))
        if bitis and bitis > simdi_dt:
            aktif_sayisi += 1
            kalan = (bitis - simdi_dt).total_seconds() / 86400
            satirlar.append(
                f"✅ <code>{telegram_id}</code> · ~{kalan:.0f} gün kaldı "
                f"(bitiş {_kacis(str(bitis.date()))})"
            )
        else:
            satirlar.append(f"⌛ <code>{telegram_id}</code> · süresi doldu")
    satirlar += ["", f"Aktif abone: <b>{aktif_sayisi}</b>"]
    return "\n".join(satirlar)


def _tel_norm(metin: str) -> str:
    tablo = str.maketrans("çğıöşüâîû", "cgiosuaiu")
    metin = (metin or "").casefold().translate(tablo)
    metin = re.sub(r"[^a-z0-9]+", " ", metin)
    return re.sub(r"\s+", " ", metin).strip()


def _model_eslestir(metin: str) -> tuple[str | None, float]:
    """Serbest metindeki modeli takip listesindeki kelimeyle eşleştirir."""
    norm = " " + _tel_norm(metin).replace(" galaxy ", " ") + " "
    tokenler = set(norm.split())
    en_iyi: dict | None = None
    en_iyi_uzunluk = 0
    for item in takip_listesi_oku():
        if item.get("tip") != "kelime":
            continue
        deger_norm = _tel_norm(str(item.get("deger") or "")).replace("galaxy", "").strip()
        deger_tokenler = [t for t in deger_norm.split() if t]
        if not deger_tokenler:
            continue
        if all(t in tokenler for t in deger_tokenler) and len(deger_norm) > en_iyi_uzunluk:
            en_iyi = item
            en_iyi_uzunluk = len(deger_norm)
    if not en_iyi:
        return None, 0.0
    kayit = fiyat_gecmisi_oku().get("urunler", {}).get(str(en_iyi.get("id")), {})
    referans = kayit.get("son_fiyat") or kayit.get("en_dusuk_fiyat") or 0
    return str(en_iyi.get("deger")), float(referans)


def _model_ismi(metin: str) -> str:
    """Takip listesinde eşleşme yoksa metinden model adını ayıklar."""
    kelimeler = str(metin or "").split()
    secilen: list[str] = []
    for kelime in kelimeler:
        alt = kelime.casefold().strip(".,")
        if re.fullmatch(r"\d+(gb|tb)", alt) or alt in ("pil", "tr"):
            break
        secilen.append(kelime)
        if len(secilen) >= 5:
            break
    return " ".join(secilen) or "Cihaz"


def _gorunen_model(metin: str, model: str | None) -> str:
    """Eşleşen takip modelini korur; metindeki daha ayrıntılı adı (Pro/Ultra) tercih eder."""
    ayiklanan = _model_ismi(metin)
    if model and ayiklanan.casefold().startswith(model.casefold()) and len(ayiklanan) > len(model):
        return ayiklanan
    return model or ayiklanan


def _cihaz_cozumle(metin: str) -> dict:
    kn = _tel_norm(metin)
    tokenler = kn.split()
    depolama = None
    m = re.search(r"(\d+)\s*(tb|gb)\b", kn)
    if m:
        depolama = int(m.group(1)) * (1024 if m.group(2) == "tb" else 1)
    pil = None
    for desen in (r"pil\s*(?:%|yuzde)?\s*(\d{2,3})", r"(\d{2,3})\s*(?:%|)\s*pil"):
        pm = re.search(desen, kn)
        if pm and 30 <= int(pm.group(1)) <= 100:
            pil = int(pm.group(1))
            break
    renkler = {
        "mor": "Mor", "siyah": "Siyah", "beyaz": "Beyaz", "mavi": "Mavi",
        "gri": "Gri", "yesil": "Yeşil", "kirmizi": "Kırmızı",
        "turuncu": "Turuncu", "titanyum": "Titanyum", "altin": "Altın",
        "gold": "Gold", "silver": "Silver", "pembe": "Pembe",
    }
    renk = next((renkler[t] for t in tokenler if t in renkler), None)
    return {
        "depolama": depolama,
        "pil": pil,
        "renk": renk,
        "ekran_degisen": "ekran degis" in kn or "ekran catlak" in kn,
        "cizik_kirik": any(k in kn for k in ("cizik", "kirik", "catlak")),
        "hatasiz": "hatasiz" in kn or "sorunsuz" in kn,
        "kutulu": "kutu" in kn,
        "ithalatci": "ithalat" in kn,
        "tr_garantili": "turkiye garantili" in kn or "tr" in tokenler,
    }


def _hesapla_kritik(metin: str, coz: dict, ozet: str) -> tuple[str, list[str]]:
    """Kritik kontrol listesi: varsa Groq, yoksa duruma göre sezgisel liste."""
    kritik = [
        "Face ID / parmak izi ve True Tone çalışıyor mu?",
        "Ekran orijinal mi, titreme/ölü piksel var mı?",
        "IMEI eşleşmesi, iCloud/kilit durumu ve servis geçmişi",
        "Şarj soketi, hoparlör, mikrofon ve kamera (titreşim) kontrolü",
    ]
    if coz.get("pil") is not None and coz["pil"] < 85:
        kritik.insert(0, f"Pil sağlığı %{coz['pil']}: değişim maliyeti alım fiyatına yansıtıldı mı?")
    if coz.get("ekran_degisen"):
        kritik.insert(0, "Değişen ekran: orijinallik (True Tone/otomatik parlaklık) mutlaka denetlensin")
    try:
        from ayarlar import GROQ_API_KEY, GROQ_MODEL, GROQ_YEDEK_MODELLER
        from ai_filtre import _json_ayikla

        if GROQ_API_KEY:
            from groq import Groq

            istemci = Groq(api_key=GROQ_API_KEY, timeout=25.0)
            istem = (
                "Sen ikinci el telefon alım satımında uzman bir esnaf danışmanısın. "
                f"Cihaz bilgisi: \"{metin}\"\n"
                "Şu JSON'u döndür: {\"ozet\":\"cihazın kısa durum özeti\","
                "\"kritik\":[\"dükkanda kontrol edilmesi gereken en fazla 6 kritik madde\"]}\n"
                "Kritik maddeler bu cihaza özel olsun (pil, ekran değişeni, Face ID, IMEI vb.)."
            )
            for model in [GROQ_MODEL] + [m for m in GROQ_YEDEK_MODELLER if m != GROQ_MODEL]:
                try:
                    yanit = istemci.chat.completions.create(
                        model=model,
                        messages=[{"role": "user", "content": istem}],
                        temperature=0,
                        max_tokens=500,
                        response_format={"type": "json_object"},
                    )
                    veri = _json_ayikla((yanit.choices[0].message.content or "").strip())
                    if veri and isinstance(veri.get("kritik"), list) and len(veri["kritik"]) >= 2:
                        yeni_ozet = str(veri.get("ozet") or ozet).strip()[:160]
                        yeni_kritik = [str(x).strip()[:140] for x in veri["kritik"] if str(x).strip()][:6]
                        return yeni_ozet or ozet, yeni_kritik
                except Exception:
                    continue
    except Exception:
        pass
    return ozet, kritik


def hesapla_karti(metin: str) -> str:
    """2. el & takas fiyat tablosu üretir (deterministik fiyat + AI kontrol listesi)."""
    coz = _cihaz_cozumle(metin)
    model, referans = _model_eslestir(metin)
    ad = _gorunen_model(metin, model)
    parcalar: list[str] = []
    if coz["depolama"]:
        parcalar.append(f"{coz['depolama']} GB")
    if coz["renk"]:
        parcalar.append(coz["renk"])
    if coz["pil"] is not None:
        parcalar.append(f"Pil %{coz['pil']}")
    if coz["ekran_degisen"]:
        parcalar.append("Ekran değişen")
    if coz["hatasiz"]:
        parcalar.append("Hatasız")
    if coz["kutulu"]:
        parcalar.append("Kutulu")
    if coz["ithalatci"]:
        parcalar.append("İthalatçı garantili")
    elif coz["tr_garantili"]:
        parcalar.append("TR garantili")
    ozet = ad + (f" · {' · '.join(parcalar)}" if parcalar else "")
    ozet, kritik = _hesapla_kritik(metin, coz, ozet)

    if referans > 0:
        vitrin = referans
        if coz["depolama"] and coz["depolama"] >= 512:
            vitrin *= 1.10
        elif coz["depolama"] and coz["depolama"] >= 256:
            vitrin *= 1.05
        pil = coz["pil"]
        if pil is None:
            vitrin *= 0.95
        elif pil >= 90:
            vitrin *= 0.94
        elif pil >= 85:
            vitrin *= 0.88
        elif pil >= 80:
            vitrin *= 0.80
        else:
            vitrin *= 0.72
        if coz["ekran_degisen"]:
            vitrin *= 0.78
        elif coz["cizik_kirik"]:
            vitrin *= 0.90
        elif coz["hatasiz"]:
            vitrin *= 0.97
        if coz["kutulu"]:
            vitrin *= 1.02
        vitrin = float(int(round(vitrin / 250.0) * 250))
        alim = float(int(round(vitrin * 0.82 / 250.0) * 250))
        kar = vitrin - alim
        alim_metni = tl_formatla(alim)
        vitrin_metni = tl_formatla(vitrin)
        kar_metni = tl_formatla(kar)
        referans_notu = f"📈 Sıfır dip referans: {tl_formatla(referans)}"
    else:
        alim_metni = vitrin_metni = kar_metni = "—"
        referans_notu = "📈 Bu modelin güncel sıfır fiyatı takip geçmişinde yok"

    satirlar = [
        "🧮 <b>2. EL &amp; TAKAS FİYAT ANALİZİ</b>",
        "",
        f"🏷️ <b>Cihaz &amp; Kozmetik/Parça Özeti:</b> {_kacis(ozet)}",
        referans_notu,
        f"📉 <b>Önerilen Maksimum Alım Fiyatı (Esnaf Alış):</b> {alim_metni}",
        f"📈 <b>Önerilen Vitrin Satış Fiyatı:</b> {vitrin_metni}",
        f"💰 <b>Tahmini Net Kâr Marjı:</b> {('+' + kar_metni) if kar_metni != '—' else kar_metni}",
        "⚠️ <b>Dükkanda Kontrol Edilmesi Gereken Kritik Noktalar:</b>",
    ]
    satirlar += [f"• {_kacis(madde)}" for madde in kritik]
    satirlar.append("<i>Fiyatlar takip geçmişindeki sıfır dip fiyata göre tahmini hesaplanır; son kararı ekspertiz belirler.</i>")
    return "\n".join(satirlar)


def komut_hesapla(metin: str, chat_id: str | None = None) -> str:
    if not metin.strip():
        return "❌ Kullanım: <code>/hesapla iPhone 13 128GB pil 84 ekran değişen var</code>\nYa da cihaz bilgisini doğrudan yazman yeterli."
    if chat_id:
        def isi_yap() -> None:
            try:
                telegram_gonder(hesapla_karti(metin), chat_id=chat_id)
            except Exception as hata:
                log(f"Hesapla hatası: {hata}")
                telegram_gonder(f"❌ Hesaplama yapılamadı: {_kacis(str(hata)[:250])}", chat_id=chat_id)

        threading.Thread(target=isi_yap, daemon=True, name="hesapla").start()
        return "⏳ <b>2. el fiyat analizi hazırlanıyor…</b>"
    return hesapla_karti(metin)


def ilan_karti(metin: str) -> str:
    """Sahibinden/Dolap + Instagram/WhatsApp ilan metinleri üretir."""
    coz = _cihaz_cozumle(metin)
    model, _ref = _model_eslestir(metin)
    fiyat = fiyat_ayikla(metin)
    ad = _gorunen_model(metin, model)
    ozellikler: list[str] = []
    if coz["depolama"]:
        ozellikler.append(f"{coz['depolama']} GB")
    if coz["renk"]:
        ozellikler.append(coz["renk"])
    if coz["pil"] is not None:
        ozellikler.append(f"Pil %{coz['pil']}")
    if coz["hatasiz"]:
        ozellikler.append("Hatasız")
    if coz["ekran_degisen"]:
        ozellikler.append("Ekran değişen (belirtildi)")
    if coz["kutulu"]:
        ozellikler.append("Kutulu")
    garanti_metni = (
        "İthalatçı Garantili"
        if coz["ithalatci"]
        else ("TR Garantili" if coz["tr_garantili"] else "Garanti durumu için sorunuz")
    )
    ozellik_metni = " · ".join(ozellikler)
    fiyat_metni = tl_formatla(fiyat) if fiyat else "Fiyat için sorunuz"
    baslik = f"{ad} {ozellik_metni} | {garanti_metni} | {fiyat_metni}".strip()
    return (
        "📣 <b>İLAN METİNLERİ HAZIR — kopyala yapıştır!</b>\n\n"
        "<b>1) Sahibinden / Dolap</b>\n"
        f"<b>Başlık:</b> {_kacis(baslik[:120])}\n\n"
        "<b>Açıklama:</b>\n"
        f"{_kacis(ad)} ({_kacis(ozellik_metni or 'özellikler için sorunuz')}) satılıktır.\n"
        f"• Garanti: {_kacis(garanti_metni)}\n"
        f"• Durum: {_kacis('Hatasız, ilk sahibinden' if coz['hatasiz'] else 'İlanda belirtildiği gibidir')}\n"
        f"• Fiyat: <b>{_kacis(fiyat_metni)}</b>\n"
        "Ciddi alıcılar mesaj atabilir, takas değerlendirilir.\n\n"
        "<b>2) Instagram Hikâye / WhatsApp Durum</b>\n"
        f"📱 {_kacis((ad + ' ' + ozellik_metni).strip())}\n"
        f"💵 <b>{_kacis(fiyat_metni)}</b> — {_kacis(garanti_metni)}\n"
        "📩 Bilgi ve sipariş için DM / mesaj atın! 🔥"
    )


def komut_ilan(metin: str) -> str:
    if not metin.strip():
        return "❌ Kullanım: <code>/ilan iPhone 14 Pro 256GB Mor pil 90 kutulu hatasız TR 48.500 TL</code>"
    return ilan_karti(metin)


def komut_sifirla() -> str:
    """
    Yalnızca yetkili sohbetten kabul edilir (ana döngü chat kontrolü yapar).
    Fiyat geçmişi ve trend durumu sıfırlanır; takip listesi korunur.
    Sıfırlama ve taze tarama kilit alındıktan sonra yapılır; böylece
    sürmekte olan turun kayıtları sıfırlamanın üstüne yazılamaz.
    """

    def isi_yap() -> None:
        TARAMA_KILIDI.acquire()
        try:
            json_yaz(GECMIS_DOSYASI, {"son_guncelleme": None, "urunler": {}})
            json_yaz(
                TREND_DURUM_DOSYASI,
                {
                    "son_guncelleme": None,
                    "eklenenler": {},
                    "telefon_eklenenler": {},
                    "son_telefon_kontrol": None,
                },
            )
            log("Bot hafızası sıfırlandı; tüm liste sıfırdan taranıyor.")
            tara_ve_bildir(bildir=True)
        except Exception as hata:
            log(f"Sıfırlama/tarama hatası: {hata}")
            telegram_gonder(f"❌ Sıfırlama sonrası taramada hata: {_kacis(str(hata)[:300])}")
        finally:
            TARAMA_KILIDI.release()

    threading.Thread(target=isi_yap, daemon=True, name="sifirla-tarama").start()
    return "♻️ Bot hafızası sıfırlandı! Tüm liste sıfırdan taranıyor..."


def komut_tara() -> str:
    if not TARAMA_KILIDI.acquire(blocking=False):
        return "⏳ Zaten bir tarama sürüyor. Bitince /liste ile sonuçları görebilirsin."

    def isi_yap() -> None:
        try:
            telegram_gonder("⏳ <b>Tarama başladı…</b>\nTüm siteler kontrol ediliyor, birkaç dakika sürebilir.")
            # Toplu özet mesajı yok: fırsatlar tarama sırasında tek tek gider.
            tara_ve_bildir(bildir=True)
        except Exception as hata:
            log(f"Tarama hatası: {hata}")
            telegram_gonder(f"❌ Tarama sırasında hata: {_kacis(str(hata)[:300])}")
        finally:
            TARAMA_KILIDI.release()

    threading.Thread(target=isi_yap, daemon=True).start()
    return "✅ Tarama arka planda başladı. Sonuçlar birazdan gelecek."


def komut_durum() -> str:
    liste = takip_listesi_oku()
    gecmis = fiyat_gecmisi_oku()
    son = gecmis.get("son_guncelleme") or "hiç"
    trend_durum = json_oku(TREND_DURUM_DOSYASI, {}) or {}
    trend_adet = sum(1 for i in liste if i.get("kaynak") == "trend")
    trend_son = str(trend_durum.get("son_guncelleme") or "hiç")
    kategori_adet = sum(
        1 for i in liste if i.get("tip") in ("kategori", "indirim_sayfasi")
    )
    canli = "▶️ açık" if _akis_aktif_mi() else "⏸️ kapalı (/baslat)"
    return (
        "⚙️ <b>Durum</b>\n"
        f"📋 Takip: {len(liste)} öğe\n"
        f"📂 Geniş havuz: {kategori_adet} kategori/sayfa · canlı akış {canli}\n"
        f"🔥 Trend takibi: {trend_adet} ürün · son kontrol {_kacis(trend_son)}\n"
        f"👥 Aktif abone: {len(aktif_abone_idleri())}\n"
        f"🕒 Son güncelleme: {_kacis(str(son))}\n"
        f"🎯 İndirim eşiği: %{MIN_INDIRIM_ORANI:g}\n"
        f"⏱️ Bildirim soğuması: {BILDIRIM_SOGUMA_SAATI:g} saat\n"
        "☁️ Bulut taraması: GitHub Actions (30 dk)"
    )


def _komut_ayikla(metin: str) -> tuple[str, str]:
    metin = metin.strip()
    if not metin.startswith("/"):
        return "", metin
    parca = metin.split(maxsplit=1)
    komut = parca[0].split("@", 1)[0].lower()
    kalan = parca[1] if len(parca) > 1 else ""
    return komut, kalan


_SELAMLAR = {
    "merhaba", "selam", "selamlar", "sa", "slm", "hey", "hi", "hello",
    "test", "deneme", "naber", "nasilsin", "nasılsın", "gunaydin", "günaydın",
    "iyi aksamlar", "iyi akşamlar", "tesekkurler", "teşekkürler", "sagol", "sağol",
}


def _selam_mi(metin: str) -> bool:
    kucuk = " ".join((metin or "").casefold().split())
    return kucuk in _SELAMLAR or kucuk.endswith("?") or len(kucuk) > 160


def komutu_isle(
    metin: str,
    admin: bool = True,
    abone: bool = False,
    chat_id: str | None = None,
) -> str | None:
    komut, kalan = _komut_ayikla(metin)
    if komut in ("/start", "/yardim", "/help"):
        return yardim_metni()
    # Abone özellikleri (admin + aktif aboneler)
    if komut == "/hesapla":
        return komut_hesapla(kalan, chat_id=chat_id)
    if komut == "/ilan":
        return komut_ilan(kalan)
    if komut and not admin:
        return "⛔ Bu komut yalnızca yönetici içindir.\nSize açık olanlar: <code>/hesapla</code> ve <code>/ilan</code> (cihaz bilgisini doğrudan da yazabilirsiniz)."
    if komut == "/baslat":
        return komut_baslat()
    if komut == "/durdur":
        return komut_durdur()
    if komut == "/ekle":
        return komut_ekle(kalan)
    if komut == "/liste":
        return komut_liste()
    if komut == "/trend":
        return komut_trend()
    if komut == "/sil":
        return komut_sil(kalan)
    if komut == "/tara":
        return komut_tara()
    if komut == "/sifirla":
        return komut_sifirla()
    if komut == "/abone_ekle":
        return komut_abone_ekle(kalan)
    if komut == "/abone_sil":
        return komut_abone_sil(kalan)
    if komut == "/aboneler":
        return komut_aboneler()
    if komut == "/durum":
        return komut_durum()
    if komut:
        return f"❓ Bilinmeyen komut: {_kacis(komut)}\n\n{yardim_metni()}"
    # Serbest metin: admine ürün ekleme, aboneye 2. el hesaplayıcı.
    if metin.strip():
        if _selam_mi(metin):
            return yardim_metni()
        if admin:
            return komut_ekle(metin)
        return komut_hesapla(metin, chat_id=chat_id)
    return None


def _get_me() -> str | None:
    try:
        yanit = requests.get(API.format(token=TELEGRAM_BOT_TOKEN, metot="getMe"), timeout=20)
        veri = yanit.json()
        if veri.get("ok"):
            return veri["result"].get("username", "")
        log(f"Bot doğrulanamadı: HTTP {yanit.status_code}")
    except Exception as hata:
        log(f"Telegram getMe hatası: {hata}")
    return None


def _komutlari_kur() -> None:
    komutlar = [
        {"command": "baslat", "description": "Canlı geniş taramayı başlat"},
        {"command": "durdur", "description": "Canlı taramayı durdur"},
        {"command": "ekle", "description": "Yeni ürün, link veya kategori takip et"},
        {"command": "liste", "description": "Takip listesini göster"},
        {"command": "trend", "description": "Türkiye'de trend ürünleri göster"},
        {"command": "sil", "description": "Listeden ürün çıkar"},
        {"command": "tara", "description": "Hemen tara"},
        {"command": "sifirla", "description": "Bot hafızasını sıfırla ve baştan tara"},
        {"command": "abone_ekle", "description": "Telefoncu abonesi ekle (admin)"},
        {"command": "abone_sil", "description": "Abone erişimini kapat (admin)"},
        {"command": "aboneler", "description": "Aktif aboneler ve kalan günler (admin)"},
        {"command": "hesapla", "description": "2. el/takas fiyat analizi (aboneler)"},
        {"command": "ilan", "description": "Sahibinden + Instagram ilan metni üret (aboneler)"},
        {"command": "durum", "description": "Bot durumunu göster"},
        {"command": "yardim", "description": "Yardım"},
    ]
    try:
        requests.post(
            API.format(token=TELEGRAM_BOT_TOKEN, metot="setMyCommands"),
            json={"commands": komutlar},
            timeout=20,
        )
    except Exception:
        pass


def _birikmis_mesajlari_temizle() -> None:
    """
    Bot açılırken eski birikmiş update'leri sıfırlar. Webhook takılı
    kalmışsa onu da kaldırır; aksi halde getUpdates 409 verir.
    """
    try:
        yanit = requests.post(
            API.format(token=TELEGRAM_BOT_TOKEN, metot="deleteWebhook"),
            json={"drop_pending_updates": True},
            timeout=20,
        )
        if yanit.json().get("ok"):
            log("Eski birikmiş Telegram mesajları sıfırlandı.")
        else:
            log(f"Webhook temizleme yanıtı: {yanit.text[:200]}")
    except Exception as hata:
        log(f"Eski mesajlar temizlenemedi: {hata}")

    # Ek güvence: webhook'suz getUpdates çağrısında da bekleyenleri at.
    try:
        requests.get(
            API.format(token=TELEGRAM_BOT_TOKEN, metot="getUpdates"),
            params={"timeout": 0, "drop_pending_updates": "true"},
            timeout=20,
        )
    except Exception:
        pass


def periyodik_tarama(bekle_dakika: int = 30) -> None:
    while True:
        time.sleep(max(5, bekle_dakika) * 60)
        if not TARAMA_KILIDI.acquire(blocking=False):
            continue
        try:
            # Trend ürünler 12 saatte bir kendiliğinden takibe alınır.
            # (Toplu liste mesajı yok; fırsatlar taramada tekli gider.)
            try:
                trend_takibe_al(bildir=False)
            except Exception as hata:
                log(f"Trend kontrolü atlandı: {hata}")
            log("Periyodik tarama başladı.")
            tara_ve_bildir(bildir=True)
        except Exception as hata:
            log(f"Periyodik tarama hatası: {hata}")
        finally:
            TARAMA_KILIDI.release()


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Telegram fiyat botu")
    parser.add_argument(
        "--dongu",
        action="store_true",
        help="Geriye dönük uyumluluk: canlı akışı aç (artık varsayılan davranış)",
    )
    parser.add_argument(
        "--canlisiz",
        action="store_true",
        help="Açılışta canlı akışı otomatik başlatma; /baslat ile başlatılır",
    )
    args = parser.parse_args()

    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("❌ TELEGRAM_BOT_TOKEN ve TELEGRAM_CHAT_ID .env içinde tanımlı olmalı.")
        return 1

    kullanici = _get_me()
    if kullanici is None:
        print("❌ Bot token doğrulanamadı. Token'ı kontrol et.")
        return 1

    _komutlari_kur()
    _birikmis_mesajlari_temizle()
    print(f"🤖 @{kullanici} çalışıyor. Yetkili sohbet: {TELEGRAM_CHAT_ID}")
    print("   Komutlar: /baslat /durdur /ekle /liste /sil /tara /durum /yardim")

    # Bot açıldığında canlı geniş tarama kendiliğinden başlar (7/24 while True).
    # /durdur ile duraklatılır, /baslat ile kaldığı yerden devam eder.
    if not args.canlisiz:
        if _akis_baslat():
            print("   ▶ Canlı geniş tarama akışı başladı (7/24).")

    offset: int | None = None
    while True:
        try:
            parametreler = {"timeout": 30, "allowed_updates": '["message"]'}
            if offset is not None:
                parametreler["offset"] = offset
            yanit = requests.get(
                API.format(token=TELEGRAM_BOT_TOKEN, metot="getUpdates"),
                params=parametreler,
                timeout=40,
            )
            if yanit.status_code == 401:
                log("HATA: Bot token geçersiz (401).")
                return 1
            if yanit.status_code == 409:
                log("HATA: Aynı token başka bir yerde çalışıyor (409).")
                time.sleep(10)
                continue
            veri = yanit.json()
            if not veri.get("ok"):
                log(f"getUpdates hatası: {veri}")
                time.sleep(5)
                continue
            for guncelleme in veri.get("result", []):
                offset = int(guncelleme["update_id"]) + 1
                mesaj = guncelleme.get("message")
                if not mesaj:
                    continue
                sohbet_id = str(mesaj.get("chat", {}).get("id", ""))
                admin_mi = sohbet_id == str(TELEGRAM_CHAT_ID)
                abone_mi = (not admin_mi) and sohbet_id in aktif_abone_idleri()
                if not admin_mi and not abone_mi:
                    # Yetkisiz sohbetler tamamen yok sayılır.
                    continue
                metin = mesaj.get("text") or ""
                if not metin:
                    continue
                cevap = komutu_isle(
                    metin, admin=admin_mi, abone=abone_mi, chat_id=sohbet_id
                )
                if cevap:
                    telegram_gonder(cevap, chat_id=sohbet_id)
        except KeyboardInterrupt:
            print("\nBot kapatıldı.")
            return 0
        except requests.RequestException as hata:
            log(f"Bağlantı hatası: {hata}; 5 sn sonra tekrar.")
            time.sleep(5)
        except Exception as hata:
            log(f"Beklenmeyen bot hatası: {hata}")
            time.sleep(5)


if __name__ == "__main__":
    raise SystemExit(main())
