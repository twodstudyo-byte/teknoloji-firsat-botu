"""
Groq (llama-3.3-70b-versatile) ile aday ürün temizliği.

Amaç yalnızca "en ucuz"u bulmak değil; kılıf, ekran koruyucu, boş kutu,
teşhir, yenilenmiş, outlet gibi aldatıcı ilanları ayıklamak. AI servisine
ulaşılamazsa aynı işi yerel yasaklı kelime listesi yapar; bot asla bu
yüzden durmaz.
"""
from __future__ import annotations

import json
import re

from ayarlar import GROQ_API_KEY, GROQ_MODEL, GROQ_YEDEK_MODELLER, log
from magaza_tarayici import Urun

# Başlıkta geçtiğinde ürünün "sıfır kapalı kutu asıl ürün" olmadığını
# gösteren ifadeler. Aksesuar ve ikinci el ilanları buradan elenir.
SUPHELI_KELIMELER = [
    "kılıf", "kilif", "kılıfı", "kilifi",
    "ekran koruyucu", "ekran filmi", "ekran camı", "ekran cami",
    "boş kutu", "bos kutu", "kutu boş", "kutu bos", "sadece kutu",
    "teşhir", "teshir", "teşhir ürünü", "teshir urunu",
    "yenilenmiş", "yenilenmis", "refurbished", "renewed",
    "outlet", "ikinci el", "2. el", "2.el", "second hand",
    "replika", "replica", "imitasyon", "çakma", "cakma",
    "yurt dışı", "yurt disi", "yurtdisi", "yurt dışından", "global versiyon",
    "global version", "china version", "cin versiyon",
    "uyumlu", "uyumludur", "compatible",
    "yan sanayi", "muadil", "eşdeğer", "esdeger",
    "yedek parça", "yedek parca", "tamir", "tamirli", "arızalı", "arizali",
    "stand", "tutucu", "tutucu", "tripod", "kılıfı", "sleeve",
    "case", "cover", "screen protector", "tempered glass",
    "oyuncak", "maket", "model araç", "model arac",
    "hediye kutusu", "hediyelik", "kutu açılmış", "kutu acilmis",
    "açılmış", "acilmis", "demo", "sergi",
    "temizleme seti", "temizlik seti", "temizleme", "temizlik",
    "kulaklık ucu", "kulaklik ucu", "tıkacı", "tikaci",
    "silikon uç", "silikon uc", "yedek kulaklık", "yedek kulaklik",
    # AirPods/benzeri ürünlerde çakma/taklit marka ve ilanlar
    "tws", "airpots", "airpro", "air pro", "tactech", "bunnys",
    "moveteck", "taklit", "kopya", "clone", "sahte",
]


def supheli_mi(baslik: str) -> bool:
    metin = " " + re.sub(r"\s+", " ", (baslik or "").lower()) + " "
    return any(kelime in metin for kelime in SUPHELI_KELIMELER)


GARANTI_TR = "✅ TR Distribütör Garantili (Sıfır)"
GARANTI_ITHALATCI = "⚠️ İthalatçı Garantili"
GARANTI_BELIRSIZ = "Garanti Belirsiz"

_GARANTI_KODLARI = {
    "TR": GARANTI_TR,
    "DISTRIBUTOR": GARANTI_TR,
    "DISTRIBÜTÖR": GARANTI_TR,
    "ITHALATCI": GARANTI_ITHALATCI,
    "ITHALATÇI": GARANTI_ITHALATCI,
    "BELIRSIZ": GARANTI_BELIRSIZ,
}


def garanti_tahmini(baslik: str) -> str:
    """Başlıktaki garanti ipuçlarından rozet üretir (AI yokken yedek)."""
    metin = (baslik or "").casefold()
    if "ithalat" in metin:
        return GARANTI_ITHALATCI
    if any(
        ifade in metin
        for ifade in (
            "türkiye garantili",
            "turkiye garantili",
            "apple türkiye",
            "distribütör garantili",
            "distributor garantili",
            "resmi distribütör",
        )
    ):
        return GARANTI_TR
    return GARANTI_BELIRSIZ


# Bilinen ürünlerin sıfır/kapalı kutu piyasa tabanı. AI kapalıyken de
# 2.000 TL'lik "AirPods Pro 2" gibi taklit ilanların öne geçmesini engeller.
FIYAT_TABANLARI = [
    ("airpods pro 2", 5_000),
    ("airpods pro", 4_000),
    ("playstation 5", 15_000),
    ("ps5", 15_000),
    ("rtx 4070", 20_000),
    # iPhone: pahalı telefonda sembolik fiyatlı taklit/kılıf ilanları öne geçemez.
    # Sıra önemli; daha özel modeller önce denenir.
    ("iphone 17 pro max", 50_000),
    ("iphone 17 pro", 45_000),
    ("iphone 17", 30_000),
    ("iphone 16 pro max", 40_000),
    ("iphone 16 pro", 35_000),
    ("iphone 16", 25_000),
    ("iphone 15 pro max", 30_000),
    ("iphone 15 pro", 28_000),
    ("iphone 15", 20_000),
    ("iphone 14 pro max", 25_000),
    ("iphone 14 pro", 22_000),
    ("iphone 14", 18_000),
    ("iphone 13", 15_000),
    ("iphone", 12_000),
]


def _fiyat_tabani(sorgu: str) -> float:
    metin = (sorgu or "").casefold()
    for anahtar, taban in FIYAT_TABANLARI:
        if anahtar in metin:
            return float(taban)
    return 0.0


def _yerel_filtre(adaylar: list[Urun], sorgu: str = "") -> list[Urun]:
    taban = _fiyat_tabani(sorgu)
    onayli = [
        u
        for u in adaylar
        if not supheli_mi(u.baslik)
        and u.fiyat
        and u.fiyat >= taban
        and 50 <= u.fiyat <= 2_000_000
    ]
    return sorted(onayli, key=lambda u: u.fiyat)


def _json_ayikla(metin: str) -> dict | None:
    """Modelin olası ```json bloklarını da tolere eder."""
    if not metin:
        return None
    metin = metin.strip()
    metin = re.sub(r"^```(?:json)?\s*", "", metin, flags=re.I)
    metin = re.sub(r"\s*```$", "", metin)
    try:
        return json.loads(metin)
    except json.JSONDecodeError:
        pass
    bas = metin.find("{")
    son = metin.rfind("}")
    if bas != -1 and son > bas:
        try:
            return json.loads(metin[bas:son + 1])
        except json.JSONDecodeError:
            return None
    return None


def ai_ile_filtrele(sorgu: str, adaylar: list[Urun]) -> tuple[list[Urun], str]:
    """
    Dönen değer: (onaylanan_adaylar_fiyata_gore, kullanilan_yontem_notu)

    AI yalnızca filtreler; sıralamayı daima fiyat yapar. Böylece "en ucuz
    gerçek ürün" kuralı korunur.
    """
    yerel = _yerel_filtre(adaylar, sorgu)
    if not yerel:
        return [], "yerel filtre: uygun aday yok"
    for _u in yerel:
        _u.garanti = garanti_tahmini(_u.baslik)
    # B2B kuralı: garantisi açıkça belirtilmeyen ilan onaylanmaz.
    yerel = [u for u in yerel if u.garanti != GARANTI_BELIRSIZ]
    if not yerel:
        return [], "garantisi belirtilen uygun aday yok"

    if not GROQ_API_KEY:
        return yerel, "Groq anahtarı yok; yerel filtre kullanıldı"

    # AI'ya en fazla 12 aday gönder (token ve gecikme kontrolü).
    adaylar = yerel[:12]
    liste = [
        {
            "i": i,
            "baslik": u.baslik[:180],
            "fiyat": round(u.fiyat, 2),
            "site": u.site,
        }
        for i, u in enumerate(adaylar)
    ]
    istem = (
        "Sen Türkiye'deki e-ticaret ilanlarını denetleyen titiz bir fiyat "
        "asistanısın. Kullanıcının aradığı ürün: "
        f"\"{sorgu}\".\n\n"
        "Aşağıdaki adaylardan SADECE şu koşullara uyanları onayla:\n"
        "- Aranan ürünün kendisi (aksesuarı, parçası veya benzeri değil)\n"
        "- Sıfır, kapalı kutu, gerçek ürün\n"
        "- Marka ve model birebir uyuşmalı; farklı marka adı taşıyan veya "
        "\"uyumlu\" diyen ilanları ele (ör. Apple AirPods yerine Bunnys, "
        "Tactech, AirPots, TWS gibi ilanlar)\n"
        "- Fiyat, ürünün gerçek piyasa değeriyle tutarlı olmalı. Aynı ürünün "
        "bilinen piyasa fiyatının bariz altındaki ilanlar (ör. AirPods Pro 2 "
        "için 2.000 TL, PlayStation 5 için 1.000 TL) çakma, taklit veya "
        "aldatıcıdır; onaylama\n"
        "- Kılıf, ekran koruyucu, boş kutu, teşhir, yenilenmiş, outlet, "
        "ikinci el, replika, yurt dışı, uyumlu/yan sanayi, yedek parça, "
        "oyuncak veya maket DEĞİL\n"
        "- Başlık ile fiyat tutarlı (bariz sahte/aldatıcı ilan değil)\n\n"
        "Onayladığın her aday için garanti durumunu da belirle:\n"
        "- Başlıkta 'Türkiye Garantili' / distribütör ibaresi varsa kod: TR\n"
        "- Başlıkta 'İthalatçı Garantili' ibaresi varsa kod: ITHALATCI\n"
        "- İkisi de belli değilse kod: BELIRSIZ\n\n"
        "Adaylar (JSON):\n"
        + json.dumps(liste, ensure_ascii=False)
        + "\n\nYanıtı SADECE şu JSON biçiminde ver, başka hiçbir şey yazma:\n"
        '{"onaylanan":[0,2],"en_iyi":0,"garanti":{"0":"TR","2":"ITHALATCI"},'
        '"gerekce":"kısa açıklama"}\n'
        "onaylanan boş olabilir. en_iyi, onaylananların en ucuzuna en uygun "
        "olanın indeksidir."
    )

    try:
        from groq import Groq

        istemci = Groq(api_key=GROQ_API_KEY, timeout=35.0)
        modeller = [GROQ_MODEL] + [
            m for m in GROQ_YEDEK_MODELLER if m and m != GROQ_MODEL
        ]
        ham = ""
        veri = None
        kullanilan_model = GROQ_MODEL
        son_hata: Exception | None = None

        for model in modeller:
            if veri is not None:
                break
            for json_modu in (True, False):
                try:
                    parametreler = {
                        "model": model,
                        "messages": [
                            {
                                "role": "system",
                                "content": "Yalnızca geçerli JSON döndüren bir ürün filtresisin.",
                            },
                            {"role": "user", "content": istem},
                        ],
                        "temperature": 0,
                        "max_tokens": 1200,
                    }
                    if json_modu:
                        parametreler["response_format"] = {"type": "json_object"}
                    yanit = istemci.chat.completions.create(**parametreler)
                    ham = (yanit.choices[0].message.content or "").strip()
                    if not ham:
                        raise ValueError("AI boş yanıt döndü")
                    kullanilan_model = model
                    veri = _json_ayikla(ham)
                    if veri is None:
                        log(f"Groq {model} geçerli JSON döndürmedi; sıradaki model.")
                        ham = ""
                    break
                except Exception as hata:
                    son_hata = hata
                    metin = str(hata).lower()
                    if any(
                        ifade in metin
                        for ifade in ("invalid api key", "unauthorized", "401")
                    ):
                        raise
                    if json_modu and (
                        "json" in metin or "response_format" in metin
                    ):
                        # JSON modu desteklenmiyor/doğrulanamadı: modsuz dene.
                        continue
                    log(f"Groq {model} hatası: {str(hata)[:160]}")
                    break
            if veri is not None:
                break

        if veri is None:
            raise son_hata or ValueError("AI boş yanıt döndü")

        indeksler = veri.get("onaylanan") or []
        if isinstance(indeksler, int):
            indeksler = [indeksler]
        garanti_veri = veri.get("garanti") or {}
        if not isinstance(garanti_veri, dict):
            garanti_veri = {}
        secilen: list[Urun] = []
        for i in indeksler:
            try:
                i = int(i)
            except (TypeError, ValueError):
                continue
            if 0 <= i < len(adaylar):
                urun = adaylar[i]
                # AI onaylasa bile yerel yasaklı kelime filtresi son sözü söyler.
                if not supheli_mi(urun.baslik) and urun not in secilen:
                    kod = str(garanti_veri.get(str(i)) or garanti_veri.get(i) or "").upper()
                    urun.garanti = _GARANTI_KODLARI.get(kod) or garanti_tahmini(urun.baslik)
                    # Garantisi belli olmayan cihaz B2B akışına girmez.
                    if urun.garanti != GARANTI_BELIRSIZ:
                        secilen.append(urun)

        if not secilen:
            return [], "AI hiçbir adayı onaylamadı (muhtemelen hepsi aldatıcı)"

        secilen.sort(key=lambda u: u.fiyat)
        gerekce = str(veri.get("gerekce", ""))[:160]
        return secilen, f"Groq {kullanilan_model}: {gerekce}"
    except Exception as hata:  # ağ, kota, model adı, JSON...
        log(f"UYARI: Groq analizi yapılamadı ({hata}); yerel filtre devrede.")
        return yerel, f"Groq hatası ({type(hata).__name__}); yerel filtre kullanıldı"
