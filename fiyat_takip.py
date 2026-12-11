"""
Teknoloji Fırsat Botu - fiyat tarama motoru.

Kullanım:
    python fiyat_takip.py --test     # örnek/ilk ürünü tarar, terminale yazar
    python fiyat_takip.py --cron     # tüm listeyi tarar, Telegram'a bildirir
    python fiyat_takip.py            # --cron ile aynı

Gerçek indirim ölçütü: ürünün kendi fiyat geçmişindeki en düşük fiyatın
altına, MIN_INDIRIM_ORANI kadar düşmesi. Böylece mağazaların şişirilmiş
"eski fiyat" etiketleri değil, gerçek fiyat hareketi esas alınır.
"""
from __future__ import annotations

import argparse
import hashlib
import random
import sys
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

from ai_filtre import GARANTI_BELIRSIZ, ai_ile_filtrele, garanti_tahmini, supheli_mi
from ayarlar import (
    B2B_MIN_AVANTAJ_ORANI,
    B2B_MIN_KAR_TL,
    BILDIRIM_ARASI_MAX,
    BILDIRIM_ARASI_MIN,
    BILDIRIM_SOGUMA_SAATI,
    CANLI_KATEGORI_MAKS,
    CANLI_TUR_ARASI_SN,
    GECMIS_DOSYASI,
    ILK_GORULEN_BILDIRIM,
    MIN_INDIRIM_ORANI,
    TAKIP_DOSYASI,
    TREND_MIN_DUSUS,
    YUKSEK_INDIRIM_ORANI,
    fiyat_gecmisi_oku,
    json_yaz,
    log,
    takip_listesi_oku,
    tl_formatla,
)
from bildirim import abonelere_gonder, indirim_mesaji
from trend_bulucu import (
    kategori_firsatlari,
    ozel_sayfa_firsatlari,
    trend_takibe_al,
    trend_telefonlari_takibe_al,
)
from magaza_tarayici import (
    ARAMA_FONKSIYONLARI,
    Tarayici,
    Urun,
    akakce_detay,
    rastgele_bekle,
    sorguya_uygun,
    url_tara,
)

# Bot içinden aynı anda iki tarama başlamasın diye.
TARAMA_KILIDI = threading.Lock()


def simdi() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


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


def _zenginlestir(urun: Urun) -> tuple[Urun, str]:
    """Akakçe liste fiyatını, mağaza ve doğrudan satın alma linkiyle zenginleştir."""
    akakce_sayfasi = "akakce.com" in urlparse(urun.link or "").netloc.lower()
    if urun.site == "Akakçe" and akakce_sayfasi:
        try:
            detay = akakce_detay(urun.link)
            if detay and detay.fiyat > 0:
                detay.garanti = urun.garanti or garanti_tahmini(detay.baslik)
                if not detay.piyasa_ort:
                    detay.piyasa_ort = urun.piyasa_ort
                return detay, "Akakçe teklif detayı kullanıldı"
        except Exception as hata:
            log(f"  ↳ Akakçe detayı alınamadı ({hata}); liste fiyatı kullanılıyor.")
    return urun, ""


def adaylari_topla(item: dict, tarayici: Tarayici) -> tuple[list[Urun], list[str]]:
    deger = str(item.get("deger", "")).strip()
    tip = item.get("tip", "kelime")
    adaylar: list[Urun] = []
    hatalar: list[str] = []

    if tip == "url":
        try:
            urun = url_tara(deger, tarayici)
            adaylar.append(urun)
            etiket = item.get("ad") or deger
            log(f"  ↳ URL okundu: {urun.site} / {tl_formatla(urun.fiyat)} · {str(etiket)[:60]}")
        except Exception as hata:
            hatalar.append(f"URL: {hata}")
            log(f"  ↳ URL hatası: {hata}")
        return adaylar, hatalar

    for etiket, fonksiyon in ARAMA_FONKSIYONLARI:
        try:
            bulunan = fonksiyon(deger, tarayici)
            uygun = [u for u in bulunan if sorguya_uygun(u.baslik, deger)]
            if uygun:
                adaylar.extend(uygun)
                en_ucuz = min(u.fiyat for u in uygun)
                log(f"  ↳ {etiket}: {len(uygun)} uygun aday (en düşük {tl_formatla(en_ucuz)})")
            else:
                log(f"  ↳ {etiket}: uygun aday yok ({len(bulunan)} ham sonuç)")
        except Exception as hata:
            kisa = str(hata)[:150]
            hatalar.append(f"{etiket}: {kisa}")
            log(f"  ↳ {etiket}: atlandı ({kisa})")
        rastgele_bekle()

    # Aynı ilan birden çok kaynaktan geldiyse tekilleştir.
    gorulen: set[str] = set()
    tekil: list[Urun] = []
    for u in sorted(adaylar, key=lambda x: x.fiyat):
        anahtar = (u.link or u.baslik).rstrip("/").lower()
        if anahtar in gorulen:
            continue
        gorulen.add(anahtar)
        tekil.append(u)
    return tekil, hatalar


def _gecmis_kaydet(item: dict, urun: Urun) -> tuple[float | None, float | None, float | None, bool, bool]:
    """
    Geçmişi günceller. Dönen değerler:
    (eski_en_dusuk, eski_son_fiyat, indirim_orani, hedef_vurdu, yeni_dip)
    """
    anahtar = str(item["id"])
    gecmis = fiyat_gecmisi_oku()
    urunler = gecmis.setdefault("urunler", {})
    onceki = urunler.get(anahtar)

    # Ürün adı değiştirilmişse eski geçmiş artık bu ürüne ait değildir.
    if onceki and onceki.get("sorgu") != item.get("deger"):
        onceki = None

    onceki_min = float(onceki["en_dusuk_fiyat"]) if onceki and onceki.get("en_dusuk_fiyat") else None
    onceki_son = float(onceki["son_fiyat"]) if onceki and onceki.get("son_fiyat") else None
    hedef = item.get("hedef_fiyat")
    hedef_vurdu = bool(hedef and urun.fiyat <= float(hedef))
    yeni_dip = bool(onceki_min and urun.fiyat < onceki_min)
    oran = ((onceki_min - urun.fiyat) / onceki_min * 100.0) if yeni_dip and onceki_min else 0.0

    kayit = dict(onceki) if onceki else {
        "sorgu": item.get("deger"),
        "olusturma": simdi(),
        "gecmis": [],
    }
    kayit["sorgu"] = item.get("deger")
    kayit["ad"] = item.get("ad") or item.get("deger")
    kayit["tip"] = item.get("tip", "kelime")
    kayit["hedef_fiyat"] = hedef
    kayit["son_fiyat"] = urun.fiyat
    kayit["son_urun_adi"] = urun.baslik
    kayit["son_magaza"] = urun.magaza
    kayit["son_link"] = urun.link
    kayit["son_site"] = urun.site
    kayit["son_kontrol"] = simdi()

    # En düşük fiyat rekoru ayrı tutulur; satın alma linki o rekorun linkidir.
    if onceki_min is None or urun.fiyat < onceki_min:
        kayit["en_dusuk_fiyat"] = urun.fiyat
        kayit["en_dusuk_urun_adi"] = urun.baslik
        kayit["en_dusuk_magaza"] = urun.magaza
        kayit["en_dusuk_link"] = urun.link
        kayit["en_dusuk_site"] = urun.site
        kayit["en_dusuk_tarih"] = simdi()

    gecmis_liste = kayit.get("gecmis") or []
    son = gecmis_liste[-1] if gecmis_liste else None
    fiyat_degisti = not son or abs(float(son.get("fiyat", 0)) - urun.fiyat) >= 0.01
    eski_kayit = not son or _saat_once(son.get("tarih")) >= 12
    if fiyat_degisti or eski_kayit:
        gecmis_liste.append(
            {
                "tarih": simdi(),
                "fiyat": urun.fiyat,
                "magaza": urun.magaza,
                "site": urun.site,
            }
        )
    kayit["gecmis"] = gecmis_liste[-500:]

    urunler[anahtar] = kayit
    gecmis["son_guncelleme"] = simdi()
    json_yaz(GECMIS_DOSYASI, gecmis)
    return onceki_min, onceki_son, oran, hedef_vurdu, yeni_dip


def _bildirim_arasi_bekle() -> None:
    """Tekli ürün mesajları arası flood koruması beklemesi (1,5-2 sn)."""
    time.sleep(random.uniform(BILDIRIM_ARASI_MIN, BILDIRIM_ARASI_MAX))


def _bildirim_gonder(
    item: dict,
    urun: Urun,
    ilk_kart: bool = False,
    ilk_oran: float | None = None,
    ilk_eski: float | None = None,
    ilk_yuksek: bool = False,
    piyasa_ort: float = 0.0,
) -> bool:
    """
    Geçmişi günceller, gerekiyorsa Telegram bildirimi atar.

    ilk_kart: ürün ilk kez görülüyor ve aktif indirimli ya da kategori
    ortalaması altında en ucuz fiyat; ikinci taramadaki düşüşü
    beklemeden anında tekli kart gönderilir (aynı fiyat tekrarlanmaz).
    """
    # Yüksek indirim istisnası için son bildirilen fiyatı önce sakla.
    onceki_kayit = fiyat_gecmisi_oku().get("urunler", {}).get(str(item["id"]), {})
    son_bildirim_fiyati = onceki_kayit.get("son_bildirim_fiyati")

    onceki_min, onceki_son, oran, hedef_vurdu, yeni_dip = _gecmis_kaydet(item, urun)

    bildirim = hedef_vurdu or (yeni_dip and oran >= MIN_INDIRIM_ORANI) or ilk_kart
    if not bildirim:
        log(f"  ✓ Güncel: {tl_formatla(urun.fiyat)} (bildirim eşiği aşılmadı)")
        return False

    # Yeni dipte rekor fiyat, hedef bildiriminde ise bir önceki son fiyat esastır.
    eski = onceki_min if yeni_dip else (onceki_son or onceki_min)
    if eski and eski > urun.fiyat and not oran:
        oran = (eski - urun.fiyat) / eski * 100.0
    if eski and eski <= urun.fiyat:
        eski = None

    # Yüksek indirim: özel alarm kartı; soğuma süresi, fiyat son
    # bildirilenden daha da düştüyse bu kart için uygulanmaz.
    # Ortalamaya göre oran, gerçek düşüş gibi alarm üretmez.
    yuksek = bool(oran and oran >= YUKSEK_INDIRIM_ORANI) or ilk_yuksek

    if ilk_kart:
        if eski is None and ilk_eski:
            eski = ilk_eski
        if not oran and ilk_oran:
            oran = ilk_oran

    # B2B kapısı: piyasa ortalaması biliniyorsa telefoncu fırsatı için
    # en az %10 avantaj veya en az B2B_MIN_KAR_TL kâr şartı aranır.
    if piyasa_ort and piyasa_ort > 0 and not hedef_vurdu:
        if piyasa_ort > urun.fiyat:
            avantaj = (piyasa_ort - urun.fiyat) / piyasa_ort * 100.0
            kar = piyasa_ort - urun.fiyat
            if avantaj < B2B_MIN_AVANTAJ_ORANI and kar < B2B_MIN_KAR_TL:
                log(
                    f"  ✓ B2B eşiği altı: avantaj %{avantaj:.1f}, kâr {tl_formatla(kar)} "
                    f"(piyasa ort {tl_formatla(piyasa_ort)})"
                )
                return False
        else:
            log(f"  ✓ Piyasa ortalaması altında değil ({tl_formatla(urun.fiyat)})")
            return False
    daha_da_dustu = (
        son_bildirim_fiyati is None or urun.fiyat < float(son_bildirim_fiyati)
    )

    # Aynı ürün için kısa sürede tekrar bildirim gönderme.
    gecmis = fiyat_gecmisi_oku()
    kayit = gecmis.get("urunler", {}).get(str(item["id"]), {})
    if _saat_once(kayit.get("son_bildirim")) < BILDIRIM_SOGUMA_SAATI:
        if not (yuksek and daha_da_dustu):
            log(f"  ✓ Bildirim eşiği aşıldı ama soğuma süresi dolmadı ({BILDIRIM_SOGUMA_SAATI} sa).")
            return False
        log("  🚨 Yüksek indirim: soğuma süresi alarm kartı için aşıldı.")

    mesaj = indirim_mesaji(
        urun,
        eski,
        oran,
        hedef=hedef_vurdu,
        yeni_dip=yeni_dip,
        yuksek=yuksek,
        piyasa_ort=piyasa_ort,
    )
    if abonelere_gonder(mesaj, link=urun.link):
        kayit["son_bildirim"] = simdi()
        kayit["son_bildirim_fiyati"] = urun.fiyat
        gecmis["urunler"][str(item["id"])] = kayit
        json_yaz(GECMIS_DOSYASI, gecmis)
        on_ek = "🚨 Yüksek indirim bildirimi gönderildi: " if yuksek else "📨 Telegram bildirimi gönderildi: "
        log(f"  {on_ek}{urun.baslik[:60]}")
        _bildirim_arasi_bekle()
        return True
    return False


def _kategori_anahtari(item: dict, aday: dict) -> str:
    """Kategori fırsatı için fiyat_gecmisi anahtarı (ürün linkinden türetilir)."""
    kaynak = urlparse(str(aday.get("link") or "")).path or str(aday.get("ad") or "")
    oz = hashlib.md5(kaynak.strip().lower().encode("utf-8")).hexdigest()[:10]
    return f"k{item.get('id')}-{oz}"


def _kategori_urun_gonder(item: dict, aday: dict, bildir: bool = True) -> bool:
    """
    Kategori/sayfa fırsatını tekli kart olarak gönderir.

    Tekrar kuralı: aynı ürün aynı (veya daha yüksek) fiyattan ikinci kez
    gönderilmez. Yalnızca ilk görülen fırsat veya bildirilen fiyattan
    daha düşük yeni fiyat kart olarak atılır.
    """
    urun = Urun(
        site=str(aday.get("site") or "Akakçe"),
        baslik=str(aday.get("ad") or "Ürün"),
        fiyat=float(aday.get("fiyat") or 0),
        link=str(aday.get("link") or ""),
        magaza=str(aday.get("magaza") or ""),
    )
    if not urun.fiyat or not urun.link:
        return False

    anahtar = _kategori_anahtari(item, aday)
    urun, _not = _zenginlestir(urun)
    urun.garanti = urun.garanti or garanti_tahmini(urun.baslik)
    dusus = float(aday.get("dusus") or 0)

    gecmis = fiyat_gecmisi_oku()
    urunler = gecmis.setdefault("urunler", {})
    prev = urunler.get(anahtar)
    son_bildirilen = (
        float(prev["son_bildirim_fiyati"])
        if prev and prev.get("son_bildirim_fiyati")
        else None
    )
    en_dusuk = (
        float(prev["en_dusuk_fiyat"]) if prev and prev.get("en_dusuk_fiyat") else None
    )

    gonder = False
    eski: float | None = None
    oran = dusus
    if prev:
        if son_bildirilen and urun.fiyat < son_bildirilen:
            gonder = True
            eski = son_bildirilen
            oran = (eski - urun.fiyat) / eski * 100.0 if eski else dusus
        elif not son_bildirilen and en_dusuk and urun.fiyat < en_dusuk:
            gonder = True
            eski = en_dusuk
            oran = (eski - urun.fiyat) / eski * 100.0 if eski else dusus
        # Aksi halde: aynı ürün, aynı/daha yüksek fiyat -> mesaj yok.
    else:
        if (
            dusus >= TREND_MIN_DUSUS
            or item.get("tip") == "indirim_sayfasi"
            or aday.get("kaynak") == "yedek_kaynak"
        ):
            gonder = True
            if 0 < dusus < 100:
                eski = urun.fiyat / (1.0 - dusus / 100.0)

    # Garanti kapısı (kategori): TR distribütör veya açık ithalatçı
    # garantili olmayan cihaz B2B akışına girmez.
    if urun.garanti == GARANTI_BELIRSIZ:
        gonder = False

    # B2B kapısı (kategori): piyasa göstergesi Akakçe teklif ortalaması,
    # adayın piyasa_ort alanı veya düşüş öncesi fiyattır.
    piyasa_ort = float(urun.piyasa_ort or aday.get("piyasa_ort") or 0) or (eski or 0.0)
    if gonder and piyasa_ort:
        if piyasa_ort > urun.fiyat:
            avantaj = (piyasa_ort - urun.fiyat) / piyasa_ort * 100.0
            kar = piyasa_ort - urun.fiyat
            if avantaj < B2B_MIN_AVANTAJ_ORANI and kar < B2B_MIN_KAR_TL:
                log(
                    f"  ✓ B2B eşiği altı (kategori): avantaj %{avantaj:.1f}, "
                    f"kâr {tl_formatla(kar)} ({urun.baslik[:50]})"
                )
                gonder = False
        else:
            gonder = False

    kayit = dict(prev) if prev else {"sorgu": aday.get("link"), "olusturma": simdi(), "gecmis": []}
    kayit["sorgu"] = aday.get("link") or kayit.get("sorgu")
    kayit["ad"] = urun.baslik
    kayit["tip"] = item.get("tip", "kategori")
    kayit["kategori"] = item.get("ad") or item.get("deger")
    kayit["son_fiyat"] = urun.fiyat
    kayit["son_urun_adi"] = urun.baslik
    kayit["son_magaza"] = urun.magaza
    kayit["son_link"] = urun.link
    kayit["son_site"] = urun.site
    kayit["son_kontrol"] = simdi()
    if en_dusuk is None or urun.fiyat < en_dusuk:
        kayit["en_dusuk_fiyat"] = urun.fiyat
        kayit["en_dusuk_urun_adi"] = urun.baslik
        kayit["en_dusuk_magaza"] = urun.magaza
        kayit["en_dusuk_link"] = urun.link
        kayit["en_dusuk_site"] = urun.site
        kayit["en_dusuk_tarih"] = simdi()

    gecmis_liste = kayit.get("gecmis") or []
    son = gecmis_liste[-1] if gecmis_liste else None
    if (
        not son
        or abs(float(son.get("fiyat", 0)) - urun.fiyat) >= 0.01
        or _saat_once(son.get("tarih")) >= 12
    ):
        gecmis_liste.append(
            {"tarih": simdi(), "fiyat": urun.fiyat, "magaza": urun.magaza, "site": urun.site}
        )
    kayit["gecmis"] = gecmis_liste[-500:]

    gonderildi = False
    yuksek = bool(oran and oran >= YUKSEK_INDIRIM_ORANI)
    if gonder and bildir:
        mesaj = indirim_mesaji(
            urun, eski, oran, yeni_dip=bool(prev), yuksek=yuksek, piyasa_ort=piyasa_ort
        )
        if abonelere_gonder(mesaj, link=urun.link):
            kayit["son_bildirim"] = simdi()
            kayit["son_bildirim_fiyati"] = urun.fiyat
            gonderildi = True
            on_ek = "🚨 Yüksek indirim tekli kart gönderildi: " if yuksek else "📨 Tekli fırsat gönderildi: "
            log(f"  {on_ek}{urun.baslik[:70]} ({tl_formatla(urun.fiyat)})")
        else:
            log(f"  ✗ Fırsat mesajı gönderilemedi: {urun.baslik[:60]}")

    urunler[anahtar] = kayit
    gecmis["son_guncelleme"] = simdi()
    json_yaz(GECMIS_DOSYASI, gecmis)

    if gonderildi:
        _bildirim_arasi_bekle()
    elif gonder:
        log(f"  ✓ Katalogda: {urun.baslik[:60]} ({tl_formatla(urun.fiyat)})")
    else:
        log(f"  ✓ Tekrar yok: {urun.baslik[:60]} ({tl_formatla(urun.fiyat)})")
    return gonderildi


def tara_ve_bildir(
    ogeler: list[dict] | None = None,
    bildir: bool = True,
    sadece_ilk: bool = False,
    tarayici: Tarayici | None = None,
    kategori_maks: int | None = None,
    devam_mi=None,
) -> list[dict]:
    """
    Tüm listeyi (veya verilenleri) bir tur tarar; özet sözlükleri döndürür.

    Bulunan her fırsat, yakalandığı anda TEKLİ mesaj olarak gönderilir;
    toplu liste mesajı üretilmez. devam_mi verilirse her öğeden önce
    kontrol edilir (canlı akış /durdur için).
    """
    kategori_maks = CANLI_KATEGORI_MAKS if kategori_maks is None else kategori_maks
    with TARAMA_KILIDI:
        ogeler = ogeler if ogeler is not None else takip_listesi_oku()
        if sadece_ilk:
            ogeler = ogeler[:1]
        if not ogeler:
            log("Takip listesi boş.")
            return []

        sonuclar: list[dict] = []
        kendi_tarayicisi = tarayici is None
        tarayici = tarayici or Tarayici()

        try:
            for sira, item in enumerate(ogeler, 1):
                if devam_mi is not None and not devam_mi():
                    log("  ■ Canlı akış durduruldu; tur yarıda kesildi.")
                    break
                deger = item.get("deger", "?")
                gorunen_ad = item.get("ad") or deger
                log(f"[{sira}/{len(ogeler)}] Taranıyor: {gorunen_ad}")
                try:
                    # --- Kategori / fırsat sayfası öğeleri: her fırsat tekli kart ---
                    if item.get("tip") in ("kategori", "indirim_sayfasi"):
                        firsatlar: list[dict] = []
                        hata_notu = ""
                        try:
                            if item.get("tip") == "kategori":
                                firsatlar = kategori_firsatlari(item, maks=kategori_maks)
                            else:
                                firsatlar = ozel_sayfa_firsatlari(
                                    item, maks=kategori_maks, tarayici=tarayici
                                )
                        except Exception as hata:
                            hata_notu = str(hata)[:150]
                            if item.get("tip") != "kategori":
                                log(f"  ↳ {gorunen_ad}: atlandı ({hata_notu})")
                                sonuclar.append(
                                    {"id": item.get("id"), "ad": gorunen_ad, "hata": hata_notu}
                                )
                                continue
                            log(f"  ↳ {gorunen_ad}: ana kaynak hatası ({hata_notu}); yedek kaynaklar deneniyor")

                        # Akakçe engeli/boş sonucu kategoriyi boş bırakmaz:
                        # tüm mağaza kaynaklarında kategori adıyla arayıp
                        # en ucuz gerçek ürünleri tekli kart olarak akıtır.
                        if not firsatlar and item.get("tip") == "kategori":
                            log(f"  ↳ {gorunen_ad}: yedek kaynaklarda taranıyor")
                            try:
                                yedekler, _yedek_hatalar = adaylari_topla(
                                    {"deger": str(gorunen_ad), "tip": "kelime"}, tarayici
                                )
                            except Exception:
                                yedekler = []
                            filtreler = [
                                str(f).casefold()
                                for f in (item.get("filtre_kelimeler") or [])
                            ]
                            uygun = [
                                u
                                for u in yedekler
                                if sorguya_uygun(u.baslik, str(gorunen_ad))
                                and not supheli_mi(u.baslik)
                                and (
                                    not filtreler
                                    or any(f in u.baslik.casefold() for f in filtreler)
                                )
                            ]
                            uygun.sort(key=lambda u: u.fiyat)
                            _yedek_ort = (
                                sum(u.fiyat for u in uygun) / len(uygun)
                                if uygun
                                else 0.0
                            )
                            firsatlar = [
                                {
                                    "ad": u.baslik,
                                    "link": u.link,
                                    "fiyat": u.fiyat,
                                    "dusus": 0,
                                    "kategori": str(gorunen_ad),
                                    "site": u.site,
                                    "magaza": u.magaza,
                                    "kaynak": "yedek_kaynak",
                                    "piyasa_ort": _yedek_ort,
                                }
                                for u in uygun[:kategori_maks]
                            ]
                            if firsatlar:
                                log(f"  ↳ {gorunen_ad}: yedekten {len(firsatlar)} ürün bulundu")

                        if not firsatlar:
                            log(f"  ↳ {gorunen_ad}: fırsat yok ({hata_notu or 'düşüş eşiği altı'})")
                            sonuclar.append(
                                {
                                    "id": item.get("id"),
                                    "ad": gorunen_ad,
                                    "hata": hata_notu or "Fırsat bulunamadı (düşüş eşiği altı)",
                                }
                            )
                            continue
                        giden = 0
                        for aday in firsatlar:
                            if devam_mi is not None and not devam_mi():
                                break
                            if _kategori_urun_gonder(item, aday, bildir=bildir):
                                giden += 1
                        en_ucuz = min(firsatlar, key=lambda a: a.get("fiyat") or 0)
                        sonuclar.append(
                            {
                                "id": item.get("id"),
                                "ad": gorunen_ad,
                                "urun_adi": en_ucuz.get("ad"),
                                "fiyat": en_ucuz.get("fiyat"),
                                "magaza": en_ucuz.get("magaza"),
                                "link": en_ucuz.get("link"),
                                "site": en_ucuz.get("site"),
                                "hedef_fiyat": None,
                                "bildirim": bool(giden),
                                "gonderilen": giden,
                                "kategori_adet": len(firsatlar),
                            }
                        )
                        if sira < len(ogeler):
                            rastgele_bekle()
                        continue

                    adaylar, hatalar = adaylari_topla(item, tarayici)
                    if not adaylar:
                        ozet_hata = "Hiçbir siteden uygun fiyat alınamadı."
                        if hatalar:
                            ozet_hata += " " + " | ".join(hatalar[:3])
                        sonuclar.append(
                            {"id": item.get("id"), "ad": gorunen_ad, "hata": ozet_hata}
                        )
                        log(f"  ✗ {ozet_hata}")
                        continue

                    onayli, ai_notu = ai_ile_filtrele(deger, adaylar)
                    if not onayli:
                        sonuclar.append(
                            {
                                "id": item.get("id"),
                                "ad": gorunen_ad,
                                "hata": f"AI/yerel filtre uygun ürün bulamadı. {ai_notu}",
                            }
                        )
                        log(f"  ✗ Filtre uygun ürün bulamadı ({ai_notu})")
                        continue

                    secili = onayli[0]
                    secili, detay_notu = _zenginlestir(secili)
                    log(f"  ★ En düşük: {secili.baslik[:90]}")
                    log(
                        f"    {tl_formatla(secili.fiyat)} | {secili.magaza} | "
                        f"{secili.site}"
                    )
                    log(f"    {secili.link}")
                    if ai_notu:
                        log(f"    Filtre: {ai_notu}")
                    if detay_notu:
                        log(f"    {detay_notu}")

                    # İlk görülen ürün kartı: ikinci taramadaki düşüşü
                    # bekleme; aktif indirimliyse ya da kategori
                    # ortalamasının altında en ucuz fiyatsa anında gönder.
                    ilk_kart = False
                    ilk_oran: float | None = None
                    ilk_eski: float | None = None
                    ilk_yuksek = False
                    if bildir and ILK_GORULEN_BILDIRIM:
                        onceki_kayit = (
                            fiyat_gecmisi_oku()
                            .get("urunler", {})
                            .get(str(item.get("id")))
                        )
                        ilk_gorulme = (
                            not onceki_kayit
                            or onceki_kayit.get("sorgu") != item.get("deger")
                        )
                        if ilk_gorulme:
                            fiyatlar = [u.fiyat for u in onayli if u.fiyat]
                            ortalama = (
                                sum(fiyatlar) / len(fiyatlar) if fiyatlar else 0.0
                            )
                            ortalama_alti = (
                                len(fiyatlar) >= 2
                                and ortalama > secili.fiyat
                                and (
                                    (ortalama - secili.fiyat) / ortalama * 100.0
                                    >= B2B_MIN_AVANTAJ_ORANI
                                    or (ortalama - secili.fiyat) >= B2B_MIN_KAR_TL
                                )
                            )
                            bulunan_dusus = float(item.get("bulunan_dusus") or 0)
                            aktif_indirim = bulunan_dusus >= TREND_MIN_DUSUS
                            if ortalama_alti or aktif_indirim:
                                ilk_kart = True
                                if aktif_indirim:
                                    ilk_oran = bulunan_dusus
                                    if 0 < bulunan_dusus < 100:
                                        ilk_eski = secili.fiyat / (
                                            1.0 - bulunan_dusus / 100.0
                                        )
                                    ilk_yuksek = (
                                        bulunan_dusus >= YUKSEK_INDIRIM_ORANI
                                    )
                                elif ortalama > 0:
                                    ilk_oran = (
                                        (ortalama - secili.fiyat) / ortalama * 100.0
                                    )
                    # Piyasa ortalaması: Akakçe teklif ortalaması varsa o,
                    # yoksa onaylı adayların aritmetik ortalaması.
                    _fiyatlar = [u.fiyat for u in onayli if u.fiyat]
                    piyasa_ort = float(secili.piyasa_ort or 0) or (
                        sum(_fiyatlar) / len(_fiyatlar) if len(_fiyatlar) >= 2 else 0.0
                    )
                    bagli = (
                        _bildirim_gonder(
                            item,
                            secili,
                            ilk_kart=ilk_kart,
                            ilk_oran=ilk_oran,
                            ilk_eski=ilk_eski,
                            ilk_yuksek=ilk_yuksek,
                            piyasa_ort=piyasa_ort,
                        )
                        if bildir
                        else False
                    )
                    if not bildir:
                        _gecmis_kaydet(item, secili)
                        log("  (test/bildirimsiz mod: geçmiş güncellendi, mesaj atılmadı)")

                    sonuclar.append(
                        {
                            "id": item.get("id"),
                            "ad": gorunen_ad,
                            "urun_adi": secili.baslik,
                            "fiyat": secili.fiyat,
                            "magaza": secili.magaza,
                            "link": secili.link,
                            "site": secili.site,
                            "hedef_fiyat": item.get("hedef_fiyat"),
                            "bildirim": bagli,
                        }
                    )
                except Exception as hata:
                    log(f"  ✗ Beklenmeyen hata: {hata}")
                    sonuclar.append(
                        {"id": item.get("id"), "ad": gorunen_ad, "hata": str(hata)}
                    )

                if sira < len(ogeler):
                    rastgele_bekle()
        finally:
            if kendi_tarayicisi:
                tarayici.kapat()

        gecmis = fiyat_gecmisi_oku()
        gecmis["son_guncelleme"] = simdi()
        json_yaz(GECMIS_DOSYASI, gecmis)
        return sonuclar


def canli_tara_ve_bildir(
    ogeler: list[dict] | None = None,
    bildir: bool = True,
    tarayici: Tarayici | None = None,
    kategori_maks: int | None = None,
    devam_mi=None,
) -> list[dict]:
    """
    Tek canlı tur: kategoriler/sayfalar önce (hızlı fırsatlar), sonra
    URL'ler, en son kelime aramaları. Her fırsat anında tekli kart gider.
    """
    ogeler = ogeler if ogeler is not None else takip_listesi_oku()
    oncelik = {"kategori": 0, "indirim_sayfasi": 0, "url": 1, "kelime": 2}
    ogeler = sorted(ogeler, key=lambda x: oncelik.get(x.get("tip", "kelime"), 2))
    log(f"▶ Canlı tur başladı ({len(ogeler)} öğe, kategori başına maks {kategori_maks or CANLI_KATEGORI_MAKS} fırsat)")
    return tara_ve_bildir(
        ogeler,
        bildir=bildir,
        tarayici=tarayici,
        kategori_maks=kategori_maks,
        devam_mi=devam_mi,
    )


def canli_dongu(
    bildir: bool = True,
    tur_arasi_sn: float | None = None,
    devam_mi=None,
    kategori_maks: int | None = None,
    kilid=None,
) -> None:
    """
    7/24 sürekli döngü: tur -> kısa bekleme -> tur ...
    devam_mi verilirse False olunca döngüden çıkılır (/durdur).
    kilid verilirse her tur yalnızca o kilit boşken çalışır.
    """
    tur_arasi = CANLI_TUR_ARASI_SN if tur_arasi_sn is None else tur_arasi_sn
    log("▶ Canlı geniş tarama döngüsü başladı (7/24).")
    while True:
        if devam_mi is not None and not devam_mi():
            break
        kilit_alindi = False
        if kilid is not None:
            if not kilid.acquire(blocking=False):
                time.sleep(5)
                continue
            kilit_alindi = True
        try:
            try:
                trend_takibe_al(bildir=False)
            except Exception as hata:
                log(f"UYARI: Trend kontrolü atlandı ({hata})")
            try:
                trend_telefonlari_takibe_al()
            except Exception as hata:
                log(f"UYARI: Trend telefon kontrolü atlandı ({hata})")
            canli_tara_ve_bildir(
                bildir=bildir,
                kategori_maks=kategori_maks,
                devam_mi=devam_mi,
            )
        except Exception as hata:
            log(f"UYARI: Canlı tur hatası ({hata}); döngü devam ediyor.")
        finally:
            if kilit_alindi:
                kilid.release()

        kalan = float(tur_arasi)
        while kalan > 0:
            if devam_mi is not None and not devam_mi():
                log("■ Canlı tarama döngüsü durduruldu.")
                return
            bekle = min(5.0, kalan)
            time.sleep(bekle)
            kalan -= bekle
    log("■ Canlı tarama döngüsü durduruldu.")


def _test_calistir() -> int:
    ogeler = takip_listesi_oku()
    if not ogeler:
        print(f"Takip listesi boş: {TAKIP_DOSYASI}")
        return 1

    item = ogeler[0]
    print("=" * 64)
    print(f"TEST TARAMASI: {item.get('deger')}")
    print("=" * 64)
    sonuclar = tara_ve_bildir([item], bildir=False)

    print("\n" + "=" * 64)
    print("SONUÇ")
    print("=" * 64)
    s = sonuclar[0] if sonuclar else {"hata": "sonuç yok"}
    if s.get("hata"):
        print(f"❌ {s['hata']}")
        return 1
    print(f"✅ En düşük gerçek ürün : {s['fiyat']:.2f} TL")
    print(f"   Mağaza              : {s['magaza']}")
    print(f"   Kaynak site         : {s['site']}")
    print(f"   Ürün adı            : {s.get('urun_adi') or s.get('ad')}")
    print(f"   Link                : {s['link']}")
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Teknoloji fırsat ve fiyat takip botu")
    parser.add_argument("--test", action="store_true", help="İlk ürünü tarar, bildirim atmaz")
    parser.add_argument("--cron", action="store_true", help="Tüm listeyi tarar ve bildirir")
    parser.add_argument("--bildirim-yok", action="store_true", help="Bildirim göndermeden tara")
    parser.add_argument("--ilk", action="store_true", help="Sadece ilk ürünü tara")
    parser.add_argument(
        "--trend",
        action="store_true",
        help="Türkiye'de trend olan ürünleri bulup takibe ekle (tarama yapmaz)",
    )
    parser.add_argument(
        "--trend-yok",
        action="store_true",
        help="Trend ürünleri otomatik ekleme (sadece tarama)",
    )
    parser.add_argument(
        "--trend-zorla",
        action="store_true",
        help="Trend kontrolünü beklemeden çalıştır",
    )
    parser.add_argument(
        "--canli",
        action="store_true",
        help="Geniş kategori havuzuyla 7/24 canlı döngü (Ctrl+C ile durur)",
    )
    parser.add_argument(
        "--canli-tur",
        action="store_true",
        help="Canlı taramayı tek tur çalıştır (test için)",
    )
    args = parser.parse_args()

    if args.test:
        return _test_calistir()

    if args.canli:
        try:
            canli_dongu(bildir=not args.bildirim_yok)
        except KeyboardInterrupt:
            print("\nCanlı tarama kapatıldı.")
        return 0

    if args.canli_tur:
        try:
            trend_takibe_al(bildir=False, zorla=args.trend_zorla)
        except Exception as hata:
            print(f"UYARI: Trend kontrolü atlandı ({hata})")
        sonuclar = canli_tara_ve_bildir(bildir=not args.bildirim_yok)
        giden = sum(int(s.get("gonderilen") or 0) for s in sonuclar)
        bildirimli = sum(1 for s in sonuclar if s.get("bildirim"))
        print(f"\nCanlı tur bitti: {bildirimli} öğede yeni fırsat, {giden} tekli mesaj.")
        return 0

    if args.trend:
        from trend_bulucu import trend_mesaji, trend_takibe_al

        sonuc = trend_takibe_al(zorla=args.trend_zorla)
        if sonuc.get("atlandi"):
            print(f"Trend kontrolü atlandı: {sonuc.get('neden')}")
            return 0
        print(trend_mesaji(sonuc.get("trendler") or [], sonuc))
        print(f"\nTakibe eklenen: {len(sonuc.get('eklenen') or [])}")
        return 0

    # Trend ürünleri kendiliğinden takibe ekle (12 saatte bir, kota dahilinde).
    if not args.trend_yok:
        try:
            from trend_bulucu import trend_takibe_al

            # Toplu trend listesi mesajı yok; ürünler taramada tekli gider.
            trend_sonuc = trend_takibe_al(zorla=args.trend_zorla, bildir=False)
            if trend_sonuc.get("eklenen"):
                print(f"Trend: {len(trend_sonuc['eklenen'])} yeni ürün takibe alındı.")
            elif trend_sonuc.get("neden"):
                print(f"Trend: {trend_sonuc['neden']}")
        except Exception as hata:
            print(f"UYARI: Trend kontrolü yapılamadı ({hata}); tarama devam ediyor.")

    sonuclar = tara_ve_bildir(
        bildir=not args.bildirim_yok,
        sadece_ilk=args.ilk,
    )
    basarili = sum(1 for s in sonuclar if not s.get("hata"))
    print(f"\nTarama bitti: {basarili}/{len(sonuclar)} ürün için fiyat bulundu.")
    return 0 if basarili else 1


if __name__ == "__main__":
    raise SystemExit(main())
