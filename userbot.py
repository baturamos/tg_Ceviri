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

# --- AYARLAR (Render Environment varsa oradan, yoksa buradan alır) ---
API_ID = int(os.environ.get("API_ID", "32876438"))
API_HASH = os.environ.get("API_HASH", "c8a523e7d02cc60caf7d480e0bd4b7ff")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "9086618912:AAGMRUUYokHDIxH-t5AgozOtJcnE7QKSL1Y")

# OpenRouter Ayarları (Sadece ücretsiz :free modeller kullanılır, para çekmez)
OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()
ENV_MODEL = os.environ.get("OPENROUTER_MODEL", "").strip()

# Çince -> Türkçe çeviride en başarılı ücretsiz modeller
TEXT_MODELS = list(dict.fromkeys([
    m for m in [
        ENV_MODEL,
        "google/gemma-3-27b-it:free",
        "deepseek/deepseek-chat-v3-0324:free",
        "qwen/qwen3-235b-a22b:free",
        "openrouter/free",
    ]
    if m
]))

VISION_MODELS = list(dict.fromkeys([
    m for m in [
        "google/gemma-3-27b-it:free",
        "google/gemma-3-12b-it:free",
        "openrouter/free",
    ]
    if m
]))

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

# Kalıcı HTTP bağlantısı (her istekte tekrar el sıkışmadığı için çok daha hızlıdır)
HTTP_SESSION = requests.Session()
HTTP_SESSION.headers.update({
    "Authorization": f"Bearer {OPENROUTER_API_KEY}",
    "Content-Type": "application/json",
})

# Son çalışan en hızlı modeli hafızada tut (bir sonraki mesajda direkt onu kullanır)
LAST_WORKING_TEXT_MODEL = None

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
    cur.execute(
        "SELECT gelen_mesaj, benim_cevabim FROM ornekler ORDER BY id DESC LIMIT ?",
        (limit,),
    )
    rows = cur.fetchall()
    if not rows:
        return "Henüz kayıtlı örnek yok. Doğal, samimi ve akıcı bir Türkçe kullan."
    return "\n".join([f"- Karşıdaki: {g}\n  Benim cevabım: {c}" for g, c in rows])


def cince_var_mi(text):
    return bool(text and re.search(r"[\u4e00-\u9fff]", text))


def ai_cevap_uret(prompt_metni, gorsel_bytes=None):
    global LAST_WORKING_TEXT_MODEL
    if not OPENROUTER_API_KEY:
        return "❌ Render Environment'ta OPENROUTER_API_KEY tanımlı değil!"

    ornekler = stil_ornekleri_getir()
    sistem = (
        "Sen Çince/İngilizce mesajları Türkiye'de gerçek bir insanın günlük hayatta konuşacağı "
        "şekilde doğal, akıcı ve net Türkçe'ye çeviren/yanıtlayan bir asistansın.\n\n"
        "KESİN KURALLAR:\n"
        "- ASLA kelime kelime (motamot) veya devrik çeviri yapma. 'Büyük bir tahsil yolu', 'bir gecede', "
        "'dengeniz', 'bakiyeniz hata yaparak dondurulmuş' gibi robotik ifadeler YASAK.\n"
        "- Doğru çeviri örneği:\n"
        "  Çince: 你需要交保证金解锁余额提款，你的余额因为你的错误提款被冻结，现在需要解决这个问题，一旦解锁，我已经理身份帮你申请了大额提款通道，一次性提款所有资金，这样就不会再有任何问题了\n"
        "  Doğru Türkçe: Hatalı çekim yaptığın için bakiyen donduruldu. Çekim kilidini açmak için teminat yatırman gerekiyor, önce bu sorunu çözelim. Kilit açıldıktan sonra ben yönetici kimliğimle senin için yüksek limitli çekim kanalı açtım; tüm paranı tek seferde çekebilirsin, bir daha hiçbir sorun yaşamazsın.\n"
        "- Asla 'Çeviri:', 'Önerilen cevap:', 'Şöyle yaz:' gibi giriş/çıkış cümlesi ekleme.\n"
        "- Tırnak işareti koyma.\n"
        "- Sadece doğrudan gönderilecek nihai Türkçe metni yaz.\n\n"
        f"Ek konuşma tarzı örnekleri:\n{ornekler}\n\n"
        f"Görev:\n{prompt_metni}"
    )

    if gorsel_bytes:
        img = Image.open(BytesIO(gorsel_bytes)).convert("RGB")
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=85)
        b64_img = base64.b64encode(buf.getvalue()).decode("utf-8")
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": sistem},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"},
                    },
                ],
            }
        ]
        modeller = VISION_MODELS
    else:
        messages = [{"role": "user", "content": sistem}]
        if LAST_WORKING_TEXT_MODEL and LAST_WORKING_TEXT_MODEL in TEXT_MODELS:
            modeller = [LAST_WORKING_TEXT_MODEL] + [
                m for m in TEXT_MODELS if m != LAST_WORKING_TEXT_MODEL
            ]
        else:
            modeller = TEXT_MODELS

    son_hata = None
    for model in modeller:
        try:
            payload = {
                "model": model,
                "messages": messages,
                "temperature": 0.3,
            }
            resp = HTTP_SESSION.post(
                OPENROUTER_URL, json=payload, timeout=12
            )
            if resp.status_code != 200:
                son_hata = f"OpenRouter ({model}) {resp.status_code}: {resp.text[:180]}"
                print(son_hata)
                time.sleep(0.2)
                continue

            data = resp.json()
            metin = (
                data.get("choices", [{}])[0]
                .get("message", {})
                .get("content", "")
                .strip()
            )
            if metin:
                if not gorsel_bytes:
                    LAST_WORKING_TEXT_MODEL = model
                return metin.strip('"').strip("'")
            son_hata = f"OpenRouter ({model}) boş yanıt döndürdü."
        except Exception as e:
            son_hata = f"OpenRouter ({model}) hatası: {e}"
            print(son_hata)
            time.sleep(0.2)

    return f"❌ Tüm ücretsiz modeller başarısız: {son_hata}"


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
            "chat_id": MY_ID,
            "sender": isim,
            "text": metin,
            "photo": gorsel_bytes,
        }
        butonlar = [
            [
                Button.inline("🇹🇷 Çevir / Hesapla", data=f"tr:{key}"),
                Button.inline("💡 Cevap Öner", data=f"re:{key}"),
            ]
        ]
        ozet = f"📩 **{isim}** bir mesaj/görsel gönderdi:\n{metin if metin else '📷 [Görsel]'}"
        if gorsel_bytes:
            await bot_client.send_file(
                MY_ID, BytesIO(gorsel_bytes), caption=ozet, buttons=butonlar
            )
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
            (event.chat_id, onceki, metin),
        )
        conn.commit()
        son_gelen.pop(event.chat_id, None)


# --- 3) BOTA YAZILAN /START VE İLETİLEN (FORWARD) ESKİ MESAJLARI YAKALA ---
@bot_client.on(events.NewMessage(incoming=True))
async def bota_iletilen_mesaj(event):
    try:
        if MY_ID and event.sender_id != MY_ID:
            return

        metin = (event.raw_text or "").strip()
        if metin == "/start":
            await event.reply(
                "Hazırım! Bana bir mesaj veya görsel ilet, hemen çeviri ve cevap butonlarını çıkarayım."
            )
            return

        gorsel_bytes = await event.download_media(bytes) if event.photo else None
        if not metin and not gorsel_bytes:
            return

        key = f"fwd_{event.id}"
        mesaj_hafiza[key] = {
            "chat_id": event.chat_id,
            "sender": "İletilen",
            "text": metin,
            "photo": gorsel_bytes,
        }
        butonlar = [
            [
                Button.inline("🇹🇷 Çevir / Hesapla", data=f"tr:{key}"),
                Button.inline("💡 Cevap Öner", data=f"re:{key}"),
            ]
        ]
        ozet = f"📩 İletilen mesaj alındı:\n{metin if metin else '📷 [Görsel]'}"
        if gorsel_bytes:
            await bot_client.send_file(
                event.chat_id, BytesIO(gorsel_bytes), caption=ozet, buttons=butonlar
            )
        else:
            await bot_client.send_message(event.chat_id, ozet, buttons=butonlar)
    except Exception as e:
        print(f"İletilen mesaj hatası: {e}")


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
    loop = asyncio.get_running_loop()
    try:
        if islem == "tr":
            sonuc = await loop.run_in_executor(
                None,
                ai_cevap_uret,
                f"Bu mesajı/görseli net, devrik olmayan ve doğal Türkçeye çevir. Rakam/hesap varsa doğruluğunu kontrol et. Sadece çeviriyi yaz, açıklama ekleme.\nMetin: {kayit['text']}",
                kayit["photo"],
            )
            await bot_client.send_message(kayit["chat_id"], sonuc)
        elif islem == "re":
            sonuc = await loop.run_in_executor(
                None,
                ai_cevap_uret,
                f"Aşağıdaki mesaja/görsele benim ağız yapımda, doğal bir cevap yaz. Sadece kopyalayıp gönderilecek mesajın kendisini yaz, başka hiçbir şey yazma.\nMüşteri mesajı: {kayit['text']}",
                kayit["photo"],
            )
            await bot_client.send_message(kayit["chat_id"], sonuc)
    except Exception as e:
        await bot_client.send_message(kayit["chat_id"], f"❌ Hata: {e}")


async def main():
    global MY_ID, BOT_ID
    await user_client.start()
    me = await user_client.get_me()
    MY_ID = me.id

    await bot_client.start(bot_token=BOT_TOKEN)
    bot_me = await bot_client.get_me()
    BOT_ID = bot_me.id

    print(
        f"Hazir! Kullanici: {me.first_name} ({MY_ID}), Bot: {bot_me.username} ({BOT_ID}) | OpenRouter: {'OK' if OPENROUTER_API_KEY else 'EKSIK'}"
    )
    await asyncio.gather(
        user_client.run_until_disconnected(),
        bot_client.run_until_disconnected(),
    )


asyncio.run(main())
