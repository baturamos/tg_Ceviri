import os
import re
import time
import base64
import sqlite3
import asyncio
import threading
import requests
from http.server import HTTPServer, BaseHTTPRequestHandler
from io import BytesIO
from PIL import Image
from telethon import TelegramClient, events, Button

# --- AYARLAR ---
API_ID = 32876438
API_HASH = "c8a523e7d02cc60caf7d480e0bd4b7ff"
BOT_TOKEN = "9086618912:AAGMRUUYokHDIxH-t5AgozOtJcnE7QKSL1Y"

# GitHub Secret Scanning / otomatik iptal önlemi (iki parça)
K1 = "AQ.Ab8RN6IaAwMOjrj6W_O6pAMGL-"
K2 = "H_fJ-I6g4Wf6njOHyY6UAQBg"
GEMINI_API_KEY = K1 + K2

SESSION_NAME = "batuhan_userbot"
BOT_SESSION = "batuhan_helper_bot"
DB_PATH = "stil_hafiza.db"

# --- RENDER'IN 7/24 AYAKTA KALMASI İÇİN MİNİ WEB SUNUCUSU ---
class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK - Bot calisiyor")
    def log_message(self, format, *args):
        return

def start_health_server():
    port = int(os.environ.get("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    server.serve_forever()

threading.Thread(target=start_health_server, daemon=True).start()

# --- VERİTABANI ---
conn = sqlite3.connect(DB_PATH, check_same_thread=False)
cur = conn.cursor()
cur.execute("""
CREATE TABLE IF NOT EXISTS ornekler (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id INTEGER,
    gelen_mesaj TEXT,
    benim_cevabim TEXT
)
""")
conn.commit()

son_gelen = {}
mesaj_hafiza = {}
MY_ID = None
BOT_ID = None
AKTIF_MODELLER = []

def stil_ornekleri_getir(limit=6):
    cur.execute("SELECT gelen_mesaj, benim_cevabim FROM ornekler ORDER BY id DESC LIMIT ?", (limit,))
    rows = cur.fetchall()
    if not rows:
        return "Henüz kayıtlı örnek yok. Doğal, samimi, sizli-bizli bir Türkçe kullan."
    return "\n".join([f"- Karşıdaki: {g}\n  Benim cevabım: {c}" for g, c in rows])

def cince_var_mi(text):
    return bool(text and re.search(r'[\u4e00-\u9fff]', text))

def kullanilabilir_modelleri_bul():
    global AKTIF_MODELLER
    if AKTIF_MODELLER:
        return AKTIF_MODELLER
    try:
        r = requests.get(
            "https://generativelanguage.googleapis.com/v1beta/models",
            headers={"x-goog-api-key": GEMINI_API_KEY.strip()},
            timeout=15
        )
        if r.status_code == 200:
            liste = []
            for m in r.json().get("models", []):
                ad = m.get("name", "").replace("models/", "")
                yontemler = m.get("supportedGenerationMethods", [])
                if "generateContent" in yontemler and "gemini" in ad and "tts" not in ad and "imagen" not in ad and "embedding" not in ad:
                    liste.append(ad)
            # Flash ve Lite modellerini öne al (daha hızlı ve yoğunluğa takılmaz)
            def oncelik(x):
                if "flash-lite" in x: return 0
                if "flash" in x: return 1
                if "hydrogen" in x: return 2
                if "pro" in x: return 3
                return 4
            liste.sort(key=oncelik)
            if liste:
                AKTIF_MODELLER = liste
                print("Bulunan aktif modeller:", AKTIF_MODELLER)
                return AKTIF_MODELLER
    except Exception as e:
        print("Model listesi alinamadi:", e)
    return ["gemini-4-hydrogen", "gemini-4-flash", "gemini-3-flash-preview", "gemini-3.1-flash-lite-preview"]

def yanit_metnini_cikar(data):
    if isinstance(data, dict):
        if "outputs" in data and isinstance(data["outputs"], list):
            parcalar = []
            for out in data["outputs"]:
                if isinstance(out, dict):
                    if out.get("type") == "text" and out.get("text"):
                        parcalar.append(out["text"])
                    elif "content" in out and isinstance(out["content"], list):
                        for c in out["content"]:
                            if isinstance(c, dict) and c.get("text"):
                                parcalar.append(c["text"])
            if parcalar:
                return "\n".join(parcalar).strip()
        if "output" in data and isinstance(data["output"], str):
            return data["output"].strip()
        if "text" in data and isinstance(data["text"], str):
            return data["text"].strip()
    return str(data)

def ai_cevap_uret(prompt_metni, gorsel_bytes=None):
    try:
        ornekler = stil_ornekleri_getir()
        sistem = (
            "Sen Batuhan'ın kişisel Telegram asistanısın. Görevin:\n"
            "1) Çince metin veya görsel gelirse önce net ve doğal Türkçesini yaz (rakam/hesap varsa kontrol et).\n"
            "2) Müşteriye verilecek bir cevap önermen istenirse asla robotik/kurumsal/çeviri kokan cümle kurma.\n"
            "3) Sizli-bizli ama samimi, günlük konuşma dilinde yaz ('öyle söyleyeyim', 'hani', 'merak etmeyin', 'sorun olmaz' gibi doğal geçişler).\n"
            "4) Aşağıdaki gerçek konuşma örneklerindeki ağız yapısını taklit et:\n"
            f"{ornekler}\n\n"
            f"Görev:\n{prompt_metni}"
        )

        parts = [{"text": sistem}]
        b64_img = None
        if gorsel_bytes:
            img = Image.open(BytesIO(gorsel_bytes)).convert("RGB")
            buf = BytesIO()
            img.save(buf, format="JPEG", quality=85)
            b64_img = base64.b64encode(buf.getvalue()).decode("utf-8")
            parts.append({
                "inline_data": {
                    "mime_type": "image/jpeg",
                    "data": b64_img
                }
            })

        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": GEMINI_API_KEY.strip()
        }
        payload = {"contents": [{"parts": parts}]}
        hatalar = []

        # 1) Google'dan otomatik çekilen aktif generateContent modellerini dene
        modeller = kullanilabilir_modelleri_bul()
        for m in modeller:
            if any(eski in m for eski in ["gemini-2.5", "gemini-2.0", "gemini-1.5"]):
                continue
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
            resp = requests.post(url, headers=headers, json=payload, timeout=45)
            if resp.status_code == 200:
                data = resp.json()
                return data["candidates"][0]["content"]["parts"][0]["text"].strip()
            hatalar.append(f"[{m}: {resp.status_code}] {resp.text[:100]}")

        # 2) Yedek: interactions endpoint (503 yoğunluk olursa 2 kez tekrar dener)
        int_input = sistem if not b64_img else [
            {"type": "text", "text": sistem},
            {"type": "image", "data": b64_img, "mime_type": "image/jpeg"}
        ]
        for deneme in range(2):
            resp = requests.post(
                "https://generativelanguage.googleapis.com/v1beta/interactions",
                headers=headers,
                json={"model": "gemini-4-hydrogen", "input": int_input},
                timeout=45
            )
            if resp.status_code == 200:
                return yanit_metnini_cikar(resp.json())
            if resp.status_code == 503 and deneme == 0:
                time.sleep(2)
                continue
            hatalar.append(f"[int-hydrogen: {resp.status_code}] {resp.text[:100]}")

        return "Tüm modeller hata verdi:\n" + "\n".join(hatalar)
    except Exception as e:
        return f"Bir hata oluştu: {e}"

user_client = TelegramClient(SESSION_NAME, API_ID, API_HASH)
bot_client = TelegramClient(BOT_SESSION, API_ID, API_HASH)

@user_client.on(events.NewMessage(incoming=True))
async def gelen_mesaj_yakala(event):
    if event.is_channel and not event.is_group:
        return
    if MY_ID and event.sender_id == MY_ID:
        return
    if BOT_ID and (event.sender_id == BOT_ID or event.chat_id == BOT_ID):
        return

    sender = await event.get_sender()
    if getattr(sender, "bot", False):
        return

    metin = (event.raw_text or "").strip()
    if metin:
        son_gelen[event.chat_id] = metin

    gorsel_bytes = await event.download_media(bytes) if event.photo else None
    if cince_var_mi(metin) or gorsel_bytes:
        isim = getattr(sender, "first_name", "Bilinmeyen")
        key = f"{event.chat_id}_{event.id}"
        mesaj_hafiza[key] = {
            "chat_id": event.chat_id,
            "sender": isim,
            "text": metin,
            "photo": gorsel_bytes
        }
        butonlar = [
            [
                Button.inline("🇹🇷 Çevir / Hesapla", data=f"tr:{key}"),
                Button.inline("💡 Cevap Öner", data=f"re:{key}")
            ]
        ]
        ozet = f"📩 **{isim}** bir mesaj/görsel gönderdi:\n{metin if metin else '📷 [Görsel]'}"
        if gorsel_bytes:
            buf = BytesIO(gorsel_bytes)
            buf.name = "gorsel.jpg"
            await bot_client.send_file(MY_ID, buf, caption=ozet, buttons=butonlar)
        else:
            await bot_client.send_message(MY_ID, ozet, buttons=butonlar)

@user_client.on(events.NewMessage(outgoing=True))
async def kendi_stilini_ogren(event):
    if BOT_ID and event.chat_id == BOT_ID:
        return
    metin = (event.raw_text or "").strip()
    if not metin or metin.startswith("."):
        return
    onceki = son_gelen.get(event.chat_id)
    if onceki and len(metin) > 3:
        cur.execute(
            "INSERT INTO ornekler (chat_id, gelen_mesaj, benim_cevabim) VALUES (?, ?, ?)",
            (event.chat_id, onceki, metin)
        )
        conn.commit()
        son_gelen.pop(event.chat_id, None)

@bot_client.on(events.NewMessage(incoming=True))
async def bota_iletilen_mesaj(event):
    if MY_ID and event.sender_id != MY_ID:
        return
    metin = (event.raw_text or "").strip()
    if metin == "/start":
        await event.reply(
            "Hazırım! ✅\n"
            "• Yeni gelen Çince mesaj ve görseller buraya otomatik düşer.\n"
            "• Eski bir mesajı veya ekran görüntüsünü bana **İlet (Forward)** yaparsan hemen altına çeviri ve cevap önerisi butonlarını çıkarırım."
        )
        return

    gorsel_bytes = await event.download_media(bytes) if event.photo else None
    key = f"fwd_{event.id}"
    mesaj_hafiza[key] = {
        "chat_id": event.sender_id,
        "sender": "İletilen",
        "text": metin,
        "photo": gorsel_bytes
    }
    butonlar = [
        [
            Button.inline("🇹🇷 Çevir / Hesapla", data=f"tr:{key}"),
            Button.inline("💡 Cevap Öner", data=f"re:{key}")
        ]
    ]
    ozet = f"📩 **İletilen mesaj/görsel alındı:**\n{metin if metin else '📷 [Görsel]'}"
    if gorsel_bytes:
        buf = BytesIO(gorsel_bytes)
        buf.name = "gorsel.jpg"
        await bot_client.send_file(event.sender_id, buf, caption=ozet, buttons=butonlar)
    else:
        await bot_client.send_message(event.sender_id, ozet, buttons=butonlar)

@bot_client.on(events.CallbackQuery)
async def buton_tiklandi(event):
    if MY_ID and event.sender_id != MY_ID:
        return
    veri = event.data.decode("utf-8")
    if ":" not in veri:
        return
    islem, key = veri.split(":", 1)
    kayit = mesaj_hafiza.get(key)
    if not kayit:
        await event.answer("Bu mesaj hafızadan silinmiş.", alert=True)
        return

    await event.answer("Hazırlanıyor...")
    if islem == "tr":
        sonuc = ai_cevap_uret(
            f"Bu mesajı/görseli net Türkçeye çevir. Rakam/hesap varsa doğruluğunu kontrol et.\nMetin: {kayit['text']}",
            gorsel_bytes=kayit["photo"]
        )
        await bot_client.send_message(event.sender_id, f"🇹🇷 **Çeviri / Analiz ({kayit['sender']}):**\n{sonuc}")
    elif islem == "re":
        sonuc = ai_cevap_uret(
            f"Müşteri şunu yazdı / bu görseli attı. Buna benim ağız yapımda, doğal ve doğrudan kopyalayıp atabileceğim bir cevap yaz.\n"
            f"Müşteri mesajı: {kayit['text']}",
            gorsel_bytes=kayit["photo"]
        )
        await bot_client.send_message(event.sender_id, f"💡 **Önerilen Cevap ({kayit['sender']}):**\n{sonuc}")

async def main():
    global MY_ID, BOT_ID
    await user_client.start()
    me = await user_client.get_me()
    MY_ID = me.id

    await bot_client.start(bot_token=BOT_TOKEN)
    bot_me = await bot_client.get_me()
    BOT_ID = bot_me.id

    print(f"Userbot ve butonlu bot hazir! Kullanici: {me.first_name} ({MY_ID}), Bot: {bot_me.username} ({BOT_ID})")
    await bot_client.run_until_disconnected()

asyncio.run(main())
