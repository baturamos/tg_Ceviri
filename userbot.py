import os
import re
import base64
import sqlite3
import asyncio
import threading
import requests
from http.server import HTTPServer, BaseHTTPRequestHandler
from io import BytesIO
from PIL import Image
from telethon import TelegramClient, events, Button

# --- AYARLAR (Render Environment varsa oradan, yoksa buradan alır) ---
API_ID = int(os.environ.get("API_ID", "32876438"))
API_HASH = os.environ.get("API_HASH", "c8a523e7d02cc60caf7d480e0bd4b7ff")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "9086618912:AAGMRUUYokHDIxH-t5AgozOtJcnE7QKSL1Y")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "AQ.Ab8RN6IinQrfBymcGgi0Mg33Q7SQ6fTrapMG0GSoco3e5mxAjw")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-4-hydrogen")
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"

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

# Geçici hafıza ve kimlikler
son_gelen = {}
mesaj_hafiza = {}
MY_ID = None
BOT_ID = None

def stil_ornekleri_getir(limit=6):
    cur.execute("SELECT gelen_mesaj, benim_cevabim FROM ornekler ORDER BY id DESC LIMIT ?", (limit,))
    rows = cur.fetchall()
    if not rows:
        return "Henüz kayıtlı örnek yok. Doğal, samimi, sizli-bizli bir Türkçe kullan."
    return "\n".join([f"- Karşıdaki: {g}\n  Benim cevabım: {c}" for g, c in rows])

def cince_var_mi(text):
    return bool(text and re.search(r'[\u4e00-\u9fff]', text))

def yanit_metnini_cikar(data):
    # Interactions API yanıtındaki metni güvenli şekilde çek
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

        if gorsel_bytes:
            # Görseli JPEG'e çevirip base64 olarak gönder
            img = Image.open(BytesIO(gorsel_bytes)).convert("RGB")
            buf = BytesIO()
            img.save(buf, format="JPEG", quality=85)
            b64_img = base64.b64encode(buf.getvalue()).decode("utf-8")
            payload = {
                "model": GEMINI_MODEL,
                "input": [
                    {"type": "text", "text": sistem},
                    {"type": "image", "data": b64_img, "mime_type": "image/jpeg"}
                ]
            }
        else:
            payload = {
                "model": GEMINI_MODEL,
                "input": sistem
            }

        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": GEMINI_API_KEY
        }
        resp = requests.post(GEMINI_URL, headers=headers, json=payload, timeout=60)
        if resp.status_code != 200:
            return f"API Hatası ({resp.status_code}): {resp.text}"
        return yanit_metnini_cikar(resp.json())
    except Exception as e:
        return f"Bir hata oluştu: {e}"

user_client = TelegramClient(SESSION_NAME, API_ID, API_HASH)
bot_client = TelegramClient(BOT_SESSION, API_ID, API_HASH)

# --- 1) CANLI GELEN ÇİNCE MESAJ / GÖRSELLERİ GİZLİCE YAKALA (DÖNGÜ KORUMALI) ---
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
            await bot_client.send_file(MY_ID, BytesIO(gorsel_bytes), caption=ozet, buttons=butonlar)
        else:
            await bot_client.send_message(MY_ID, ozet, buttons=butonlar)

# --- 2) KENDİ MESAJLARINDAN KONUŞMA TARZINI ÖĞREN ---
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

# --- 3) BOTA YAZILAN /START VE İLETİLEN (FORWARD) ESKİ MESAJLARI YAKALA ---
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
        await bot_client.send_file(event.sender_id, BytesIO(gorsel_bytes), caption=ozet, buttons=butonlar)
    else:
        await bot_client.send_message(event.sender_id, ozet, buttons=butonlar)

# --- 4) BUTONLARA BASILDIĞINDA ---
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
