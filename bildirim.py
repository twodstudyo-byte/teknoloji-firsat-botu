"""
Telegram gönderimi ve fırsat kartı biçimi (yalnızca admin sohbetine).
"""
from __future__ import annotations

import html
from datetime import datetime

import requests

from ayarlar import TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, log, tl_formatla
from magaza_tarayici import Urun

API = "https://api.telegram.org/bot{token}/{metot}"


def _kacis(metin) -> str:
    return html.escape(str(metin or ""), quote=True)


def _parcala(mesaj: str, limit: int = 3800) -> list[str]:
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


def telegram_gonderim(mesaj: str, chat_id: str | None = None, reply_markup: dict | None = None) -> bool:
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


def telegram_gonder(mesaj: str, chat_id: str | None = None, reply_markup: dict | None = None) -> bool:
    parcalar = _parcala(mesaj)
    sonuc = True
    for parca in parcalar:
        if not telegram_gonderim(parca, chat_id=chat_id, reply_markup=reply_markup):
            sonuc = False
    return sonuc


def firsat_karti(urun: Urun, piyasa_ort: float, neden: str) -> str:
    return "\n".join(
        [
            "🔥 <b>ALINMASI GEREKEN FIRSAT!</b>",
            "",
            f"📦 <b>Ürün:</b> {_kacis(urun.baslik[:160])}",
            f"💰 <b>Fiyat:</b> {tl_formatla(urun.fiyat)} "
            f"(<i>Piyasa Ortalaması: ~{tl_formatla(piyasa_ort) if piyasa_ort else '—'}</i>)",
            f"💡 <b>Neden Alınır?:</b> {_kacis(neden)}",
            f'🛒 <b>Satın Al:</b> <a href="{_kacis(urun.link)}">{_kacis(urun.link)}</a>',
            f"🏪 {_kacis(urun.magaza or urun.site)} · {_kacis(urun.site)}",
            f"🕒 {datetime.now().strftime('%d.%m.%Y %H:%M')}",
        ]
    )
