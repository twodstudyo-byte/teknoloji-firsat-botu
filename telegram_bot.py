"""
Kişisel Fırsat Avcısı - Telegram komut dinleyici.

Yalnızca TELEGRAM_CHAT_ID sohbetinden komut kabul eder:
    /ekle <ürün adı> [hedef fiyat]
    /liste
    /sil <no>
    /tara
    /sifirla
    /yardim

Bot açılışında fırsat avcısı canlı döngüsü thread olarak başlar.
"""
from __future__ import annotations

import html
import sys
import threading
import time
from datetime import datetime

import requests

import firsat_avcisi
from ayarlar import (
    GONDERILEN_DOSYASI,
    TAKIP_DOSYASI,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_ID,
    gonderilen_oku,
    json_yaz,
    log,
    takip_listesi_oku,
    tl_formatla,
)
from bildirim import telegram_gonder

API = "https://api.telegram.org/bot{token}/{metot}"


def _kacis(metin) -> str:
    return html.escape(str(metin or ""), quote=True)


def yardim_metni() -> str:
    return (
        "🎯 <b>Kişisel Fırsat Avcısı</b>\n\n"
        "<b>Komutlar</b>\n"
        "• <code>/ekle RTX 5070</code> — özellikle takip etmek istediğin ürünü ekle\n"
        "• <code>/ekle Samsung A57</code>\n"
        "• <code>/ekle &lt;ürün linki&gt;</code> — doğrudan linki takibe al\n"
        "• <code>/liste</code> — özel takip listen ve son fiyatlar\n"
        "• <code>/sil 2</code> — listeden 2 numaralı öğeyi sil\n"
        "• <code>/tara</code> — beklemeden hemen taze fırsatları tara ve gönder\n"
        "• <code>/sifirla</code> — gönderilen fırsatlar hafızasını temizle\n\n"
        "🔥 Gerçek fırsatlar tek tek kart olarak anında gelir; aynı ürün "
        "aynı fiyattan tekrar atılmaz."
    )


def hedef_fiyat_ayikla(metin: str) -> tuple[str, float | None]:
    import re

    from magaza_tarayici import fiyat_ayikla

    metin = metin.strip()
    m = re.search(
        r"\s+(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+)\s*(tl|₺)?\s*$",
        metin,
        re.I,
    )
    if not m:
        return metin, None
    ham, ek = m.group(1), m.group(2)
    deger = fiyat_ayikla(ham)
    fiyat_gibi = bool(ek or "," in ham or "." in ham or (deger is not None and deger >= 10_000))
    temiz = metin[: m.start()].strip()
    if not fiyat_gibi or not temiz or not deger:
        return metin, None
    return temiz, float(deger)


def _link_mi(deger: str) -> bool:
    alt = deger.lower().strip()
    return alt.startswith("http://") or alt.startswith("https://") or alt.startswith("www.")


def komut_ekle(metin: str) -> str:
    satirlar = [s.strip() for s in metin.splitlines() if s.strip()]
    if len(satirlar) > 1:
        parcalar = [komut_ekle(s) for s in satirlar]
        eklenen = sum(1 for p in parcalar if p.startswith("✅"))
        return f"📥 <b>{len(satirlar)} satır işlendi · {eklenen} yeni öğe</b>\n\n" + "\n".join(parcalar)

    deger, hedef = hedef_fiyat_ayikla(metin)
    if not deger:
        return "❌ Kullanım: <code>/ekle &lt;ürün adı&gt; [hedef fiyat]</code>"

    if _link_mi(deger):
        tip = "url"
        if deger.lower().startswith("www."):
            deger = "https://" + deger
    else:
        tip = "kelime"

    liste = takip_listesi_oku()
    for mevcut in liste:
        if (
            str(mevcut.get("deger", "")).strip().lower() == deger.lower()
            and mevcut.get("tip") == tip
        ):
            return "ℹ️ Bu ürün zaten takip listende."

    yeni_id = max((int(x.get("id", 0)) for x in liste), default=0) + 1
    liste.append(
        {
            "id": yeni_id,
            "tip": tip,
            "deger": deger,
            "hedef_fiyat": hedef,
            "eklenme": datetime.now().isoformat(timespec="seconds"),
        }
    )
    json_yaz(TAKIP_DOSYASI, liste)
    hedef_satiri = f"\n🎯 Hedef fiyat: <b>{tl_formatla(hedef)}</b>" if hedef else ""
    if tip == "url":
        urun_satiri = f'📦 <b><a href="{_kacis(deger)}">Ürün linki</a></b>'
    else:
        urun_satiri = f"📦 <b>{_kacis(deger[:120])}</b>"
    return (
        f"✅ Takibe alındı (#{yeni_id})\n"
        f"{urun_satiri}{hedef_satiri}\n\n"
        "Fırsat çıkarsa anında kart olarak gelecek. Hemen görmek için <code>/tara</code>."
    )


def komut_liste() -> str:
    liste = takip_listesi_oku()
    if not liste:
        return "📋 Takip listen boş. <code>/ekle ürün adı</code> ile başla."
    satirlar = [f"📋 <b>TAKİP LİSTEN ({len(liste)})</b>", ""]
    for i, item in enumerate(liste, 1):
        ad = _kacis(str(item.get("ad") or item.get("deger") or "")[:80])
        link = str(item.get("son_link") or "")
        if not link and item.get("tip") == "url":
            link = str(item.get("deger") or "")
        if link:
            satirlar.append(f'<b>{i}.</b> <a href="{_kacis(link)}">{ad}</a>')
        else:
            satirlar.append(f"<b>{i}.</b> {ad}")
        fiyat = item.get("son_fiyat")
        if fiyat:
            satirlar.append(
                f"   💰 Son: <b>{tl_formatla(float(fiyat))}</b> · 🏪 {_kacis(str(item.get('son_magaza') or '-')[:40])}"
            )
        else:
            satirlar.append("   💰 Henüz ölçülmedi")
        if item.get("hedef_fiyat"):
            satirlar.append(f"   🎯 Hedef: {tl_formatla(float(item['hedef_fiyat']))}")
    satirlar.append("")
    satirlar.append("Silme: <code>/sil &lt;no&gt;</code>")
    return "\n".join(satirlar)


def komut_sil(metin: str) -> str:
    try:
        no = int(metin.strip().split()[0])
    except (IndexError, ValueError):
        return "❌ Kullanım: <code>/sil &lt;no&gt;</code> (numarayı /liste'den al)"
    liste = takip_listesi_oku()
    if no < 1 or no > len(liste):
        return f"❌ Geçersiz numara. Listede {len(liste)} öğe var."
    cikarilan = liste.pop(no - 1)
    json_yaz(TAKIP_DOSYASI, liste)
    return f"🗑️ Silindi: <b>{_kacis(str(cikarilan.get('deger'))[:120])}</b>"


def komut_tara() -> str:
    if firsat_avcisi.TARAMA_KILIDI.locked():
        return "⏳ Zaten bir tarama sürüyor. Fırsatlar tek tek gelecek."

    def isi_yap() -> None:
        try:
            telegram_gonder("⏳ <b>Taze fırsat taraması başladı…</b>")
            firsat_avcisi.tur_calistir(bildir=True)
        except Exception as hata:
            log(f"Tarama hatası: {hata}")
            telegram_gonder(f"❌ Tarama sırasında hata: {_kacis(str(hata)[:300])}")

    threading.Thread(target=isi_yap, daemon=True, name="tara").start()
    return "✅ Tarama arka planda başladı. Sonuçlar birazdan gelecek."


def komut_sifirla() -> str:
    json_yaz(GONDERILEN_DOSYASI, {"son_guncelleme": None, "firsatlar": {}})
    log("Gönderilen fırsatlar hafızası temizlendi.")
    return "♻️ Gönderilen fırsatlar hafızası temizlendi! Yeni taramada fırsatlar baştan gönderilebilir."


def _komut_ayikla(metin: str) -> tuple[str, str]:
    metin = metin.strip()
    if not metin.startswith("/"):
        return "", metin
    parca = metin.split(maxsplit=1)
    komut = parca[0].split("@", 1)[0].lower()
    kalan = parca[1] if len(parca) > 1 else ""
    return komut, kalan


def komutu_isle(metin: str) -> str | None:
    komut, kalan = _komut_ayikla(metin)
    if komut in ("/start", "/yardim", "/help"):
        return yardim_metni()
    if komut == "/ekle":
        return komut_ekle(kalan)
    if komut == "/liste":
        return komut_liste()
    if komut == "/sil":
        return komut_sil(kalan)
    if komut == "/tara":
        return komut_tara()
    if komut == "/sifirla":
        return komut_sifirla()
    if komut:
        return f"❓ Bilinmeyen komut: {_kacis(komut)}\n\n{yardim_metni()}"
    if metin.strip():
        return komut_ekle(metin)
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
        {"command": "ekle", "description": "Takip etmek istediğin ürünü ekle"},
        {"command": "liste", "description": "Takip listeni göster"},
        {"command": "sil", "description": "Listeden ürün sil"},
        {"command": "tara", "description": "Hemen taze fırsatları tara"},
        {"command": "sifirla", "description": "Gönderilen fırsat hafızasını temizle"},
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
    try:
        yanit = requests.post(
            API.format(token=TELEGRAM_BOT_TOKEN, metot="deleteWebhook"),
            json={"drop_pending_updates": True},
            timeout=20,
        )
        if yanit.json().get("ok"):
            log("Eski birikmiş Telegram mesajları sıfırlandı.")
    except Exception as hata:
        log(f"Eski mesajlar temizlenemedi: {hata}")
    try:
        requests.get(
            API.format(token=TELEGRAM_BOT_TOKEN, metot="getUpdates"),
            params={"timeout": 0, "drop_pending_updates": "true"},
            timeout=20,
        )
    except Exception:
        pass


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("❌ TELEGRAM_BOT_TOKEN ve TELEGRAM_CHAT_ID .env içinde tanımlı olmalı.")
        return 1

    kullanici = _get_me()
    if kullanici is None:
        print("❌ Bot token doğrulanamadı. Token'ı kontrol et.")
        return 1

    _komutlari_kur()
    _birikmis_mesajlari_temizle()
    print(f"🎯 @{kullanici} çalışıyor. Yetkili sohbet: {TELEGRAM_CHAT_ID}")
    print("   Komutlar: /ekle /liste /sil /tara /sifirla /yardim")

    threading.Thread(target=firsat_avcisi.canli_dongu, daemon=True, name="firsat-avcisi").start()
    print("   ▶ Fırsat Avcısı canlı döngüsü başladı.")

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
                if sohbet_id != str(TELEGRAM_CHAT_ID):
                    continue
                metin = mesaj.get("text") or ""
                if not metin:
                    continue
                cevap = komutu_isle(metin)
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
