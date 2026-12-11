"""
Render.com Web Service giriş noktası.

İki işi aynı süreçte yürütür:
  1. Telegram botu (komut dinleyici + 7/24 canlı tarama akışı) ayrı
     bir thread'de sürekli çalışır. Ana döngü beklenmedik şekilde
     kapanırsa 10 saniye sonra yeniden başlatılır.
  2. Render'ın ücretsiz Web Service şartı olan HTTP sunucusu:
     PORT (varsayılan 10000) üzerinden "/" adresinde "Bot Aktif"
     yanıtı verir. Bu adres ayrıca sağlık kontrolü / harici ping
     için kullanılır (ücretsiz katman hareketsizlikte uyursa
     gelen istek servisi uyandırır).

Render başlangıç komutu:
    python render_runner.py

Ortam değişkenleri (Render Dashboard > Environment):
    TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, GROQ_API_KEY
    PORT  (Render otomatik atar; elle yazmaya gerek yoktur)
"""
from __future__ import annotations

import os
import threading
import time

from flask import Flask, Response

import telegram_bot
from ayarlar import log
from bildirim import telegram_gonder

app = Flask(__name__)


@app.route("/")
def kok():
    return Response("Bot Aktif", mimetype="text/plain")


@app.route("/health")
def saglik():
    return Response("Bot Aktif", mimetype="text/plain")


def _bot_dongusu() -> None:
    """Telegram botunu thread içinde çalıştırır; kapanırsa yeniden başlatır."""
    while True:
        try:
            kod = telegram_bot.main()
            log(f"Bot ana döngüsü kapandı (kod={kod}); 10 sn sonra yeniden başlatılıyor.")
        except Exception as hata:  # beklenmedik hata servisi düşürmesin
            log(f"UYARI: Bot döngüsü hatası ({hata}); 10 sn sonra yeniden başlatılıyor.")
        time.sleep(10)


def main() -> None:
    port = int(os.getenv("PORT", "10000"))

    bot_thread = threading.Thread(target=_bot_dongusu, daemon=True, name="telegram-bot")
    bot_thread.start()
    log(f"Render runner: HTTP sunucusu port {port} üzerinde başlıyor; bot thread'i çalışıyor.")
    telegram_gonder("🟢 Bulut Fırsat Botu Aktif — Canlı tarama başladı!")

    app.run(host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
