"""
Telegram bildirimleri ve mesaj biçimlendirme.
"""
from __future__ import annotations

import html
import random
import time
from datetime import datetime, timezone

import requests

from ayarlar import (
    ABONELER_DOSYASI,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_ID,
    VIP_KANAL_ID,
    json_oku,
    log,
    tl_formatla,
)
from magaza_tarayici import Urun

API = "https://api.telegram.org/bot{token}/{metot}"


def _kacis(metin) -> str:
    return html.escape(str(metin or ""), quote=True)


def _parcala(mesaj: str, limit: int = 3800) -> list[str]:
    """Telegram 4096 karakter sınırına göre satır satır böler."""
    if len(mesaj) <= limit:
        return [mesaj]
    parcalar: list[str] = []
    parca = ""
    for satir in mesaj.splitlines():
        if len(satir) > limit:
            satir = satir[:limit]
        if parca and len(parca) + len(satir) + 1 > limit:
            parcalar.append(parca)
            parca = satir
        else:
            parca = f"{parca}\n{satir}" if parca else satir
    if parca:
        parcalar.append(parca)
    return parcalar


def telegram_gonder(mesaj: str, chat_id: str | None = None, sessiz: bool = False) -> bool:
    """HTML biçimli mesajı yalnızca izin verilen sohbete gönderir.

    Uzun mesajlar (örn. 22 ürünlük /liste) Telegram sınırına göre
    otomatik parçalanıp ard arda gönderilir.
    """
    parcalar = _parcala(mesaj)
    if len(parcalar) == 1:
        return _tek_gonder(mesaj, chat_id=chat_id, sessiz=sessiz)
    sonuc = True
    for parca in parcalar:
        if not _tek_gonder(parca, chat_id=chat_id, sessiz=sessiz):
            sonuc = False
    return sonuc


def _tek_gonder(
    mesaj: str,
    chat_id: str | None = None,
    sessiz: bool = False,
    reply_markup: dict | None = None,
) -> bool:
    if not TELEGRAM_BOT_TOKEN:
        log("UYARI: TELEGRAM_BOT_TOKEN yok; bildirim gönderilemedi.")
        return False
    hedef = (chat_id or TELEGRAM_CHAT_ID or "").strip()
    if not hedef:
        log("UYARI: TELEGRAM_CHAT_ID yok; bildirim gönderilemedi.")
        return False
    yuk = {
        "chat_id": hedef,
        "text": mesaj,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
        "disable_notification": sessiz,
    }
    if reply_markup:
        yuk["reply_markup"] = reply_markup
    try:
        yanit = requests.post(
            API.format(token=TELEGRAM_BOT_TOKEN, metot="sendMessage"),
            json=yuk,
            timeout=25,
        )
        if yanit.status_code == 200 and yanit.json().get("ok"):
            return True
        log(f"Telegram hatası: HTTP {yanit.status_code} - {yanit.text[:300]}")
    except Exception as hata:
        log(f"Telegram bağlantı hatası: {hata}")
    return False


def aboneleri_oku() -> list[dict]:
    veri = json_oku(ABONELER_DOSYASI, [])
    return veri if isinstance(veri, list) else []


def aktif_abone_idleri(simidi: datetime | None = None) -> list[str]:
    """Süresi dolmamış abonelerin telegram_id listesi."""
    simidi = simidi or datetime.now(timezone.utc)
    idler: list[str] = []
    for abone in aboneleri_oku():
        if not isinstance(abone, dict):
            continue
        try:
            bitis = datetime.fromisoformat(str(abone.get("bitis") or ""))
        except ValueError:
            continue
        if bitis.tzinfo is None:
            bitis = bitis.replace(tzinfo=timezone.utc)
        telegram_id = str(abone.get("telegram_id") or "").strip()
        if telegram_id and bitis > simidi:
            idler.append(telegram_id)
    return idler


def abonelere_gonder(mesaj: str, link: str | None = None) -> bool:
    """
    Fırsat kartını admin + VIP kanal + tüm aktif abonelere gönderir.
    Alıcılar arası 1,5-2 sn bekleme flood korumasını sağlar.
    En az bir gönderim başarılıysa True döner.
    """
    alicilar: list[str] = []
    for hedef in [TELEGRAM_CHAT_ID, VIP_KANAL_ID, *aktif_abone_idleri()]:
        hedef = str(hedef or "").strip()
        if hedef and hedef not in alicilar:
            alicilar.append(hedef)
    if not alicilar:
        log("UYARI: Bildirim alıcısı yok (chat/abone tanımlı değil).")
        return False
    markup = None
    if link:
        markup = {"inline_keyboard": [[{"text": "🛒 Hemen Satın Al", "url": link}]]}
    sonuc = False
    for sira, hedef in enumerate(alicilar):
        if _tek_gonder(mesaj, chat_id=hedef, reply_markup=markup):
            sonuc = True
        if sira < len(alicilar) - 1:
            time.sleep(random.uniform(1.5, 2.0))
    return sonuc


def indirim_mesaji(
    urun: Urun,
    eski: float | None,
    oran: float | None,
    hedef: bool = False,
    yeni_dip: bool = False,
    yuksek: bool = False,
    piyasa_ort: float = 0.0,
) -> str:
    # B2B telefoncu kartı: piyasa ortalaması biliniyorsa ticari format.
    if piyasa_ort and piyasa_ort > urun.fiyat:
        kar = piyasa_ort - urun.fiyat
        avantaj = kar / piyasa_ort * 100.0
        garanti = urun.garanti or "Garanti Belirsiz"
        oran_metni = f"{avantaj:.1f}".replace(".", ",")
        satirlar = []
        if yuksek:
            satirlar.append("🚨🚨 <b>YÜKSEK İNDİRİM ALARMI!</b> 🚨🚨")
        satirlar += [
            "📱 <b>TELEFONCU AL-SAT FIRSATI!</b>",
            "",
            f"🏷️ <b>Model:</b> {_kacis(urun.baslik[:140])} ({_kacis(garanti)})",
            f"💵 <b>Yakalanan Dip Fiyat:</b> {tl_formatla(urun.fiyat)}",
            f"📊 <b>Piyasa Ortalaması:</b> {tl_formatla(piyasa_ort)}",
            f"💰 <b>Tahmini Al-Sat Kârı:</b> +{tl_formatla(kar)} (%{oran_metni} Avantaj)",
            f"🏪 <b>Mağaza:</b> {_kacis(urun.magaza or urun.site)}",
            "",
            f'🔗 <a href="{_kacis(urun.link)}"><b>🛒 Hemen Satın Al</b></a>',
            f"🕒 {datetime.now().strftime('%d.%m.%Y %H:%M')}",
        ]
        return "\n".join(satirlar)

    if yuksek:
        baslik = "🚨🚨 <b>YÜKSEK İNDİRİM ALARMI!</b> 🚨🚨"
    elif hedef:
        baslik = "🎯 <b>HEDEF FİYAT YAKALANDI!</b>"
    elif yeni_dip:
        baslik = "🔥 <b>YENİ DİP FİYAT!</b>"
    else:
        baslik = "🔥 <b>GERÇEK İNDİRİM!</b>"

    garanti_eki = (
        f" ({_kacis(urun.garanti)})"
        if urun.garanti and urun.garanti != "Garanti Belirsiz"
        else ""
    )
    satirlar = [
        baslik,
        "",
        f"📦 <b>{_kacis(urun.baslik[:180])}</b>{garanti_eki}",
    ]
    if yuksek:
        satirlar.append("⚡ <b>Büyük düşüş — stok bitmeden bak!</b>")
    if eski and eski > urun.fiyat:
        satirlar.append(f"💰 Eski fiyat: <s>{tl_formatla(eski)}</s>")
    satirlar.append(f"🏷️ Yeni fiyat: <b>{tl_formatla(urun.fiyat)}</b>")
    if oran is not None and oran > 0:
        satirlar.append(f"📉 İndirim: <b>%{oran:.1f}</b>".replace(".", ","))
    satirlar.append(f"🏪 Mağaza: {_kacis(urun.magaza or urun.site)}")
    satirlar.append(f"🛒 Kaynak: {_kacis(urun.site)}")
    satirlar.append("")
    satirlar.append(f'🔗 <a href="{_kacis(urun.link)}">Ürüne git ve satın al</a>')
    satirlar.append(f"🕒 {datetime.now().strftime('%d.%m.%Y %H:%M')}")
    return "\n".join(satirlar)


def ozet_mesaji(sonuclar: list[dict]) -> str:
    """'/tara' sonrası tüm listenin en güncel en düşük fiyat özeti."""
    if not sonuclar:
        return "📋 Takip listesi boş. /ekle ile ürün ekleyebilirsin."

    satirlar = ["📊 <b>FİYAT TARAMA ÖZETİ</b>", ""]
    for i, s in enumerate(sonuclar, 1):
        ad = _kacis(str(s.get("ad", ""))[:70])
        if s.get("hata"):
            satirlar.append(f"{i}. {ad}\n   ⚠️ {_kacis(str(s['hata'])[:180])}")
            continue
        fiyat = tl_formatla(s.get("fiyat"))
        magaza = _kacis(str(s.get("magaza", ""))[:45])
        hedef = s.get("hedef_fiyat")
        satirlar.append(f"{i}. {ad}\n   💰 <b>{fiyat}</b> · 🏪 {magaza}")
        link = str(s.get("link") or "")
        if link:
            satirlar.append(f'   🔗 <a href="{_kacis(link)}">Ürüne git</a>')
        if hedef:
            durum = "✅ hedefin altında" if s.get("fiyat", 10**12) <= float(hedef) else f"🎯 hedef {tl_formatla(float(hedef))}"
            satirlar.append(f"   {durum}")
    satirlar.append("")
    satirlar.append(f"🕒 {datetime.now().strftime('%d.%m.%Y %H:%M')}")
    return "\n".join(satirlar)
