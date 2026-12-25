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
from telethon.sessions import StringSession

# --- AYARLAR ---
API_ID = int(os.environ.get("API_ID", "32876438"))
API_HASH = os.environ.get("API_HASH", "c8a523e7d02cc60caf7d480e0bd4b7ff")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "9086618912:AAGMRUUYokHDIxH-t5AgozOtJcnE7QKSL1Y")
TG_SESSION = os.environ.get("TG_SESSION", "").strip()

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()

MODEL_LIST = list(dict.fromkeys([
    "gemini-3.5-flash-lite",
    GEMINI_MODEL,
    "gemini-3.8-flash",
]))

HTTP_SESSION = requests.Session()
HTTP_SESSION.headers.update({
    "Content-Type": "application/json",
    "x-goog-api-key": GEMINI_API_KEY,
})

BOT_SESSION = "batuhan_helper_bot"
DB_PATH = "stil_hafiza.db"


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK - Bot calisiyor")

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()

    def log_message(self, format, *args):
        return


def start_health_server():
    port = int(os.environ.get("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    server.serve_forever()


threading.Thread(target=start_health_server, daemon=True).start()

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


def stil_ornekleri_getir(limit=6):
    cur.execute(
        "SELECT gelen_mesaj, benim_cevabim FROM ornekler ORDER BY id DESC LIMIT ?",
        (limit,),
    )
    rows = cur.fetchall()
    if not rows:
        return "Henüz kayıtlı örnek yok. Sıcak, samimi, 'siz'li bizli ve akıcı bir Türkçe kullan."
    return "\n".join([f"- Karşıdaki: {g}\n  Benim cevabım: {c}" for g, c in rows])


def cince_var_mi(text):
    return bool(text and re.search(r"[\u4e00-\u9fff]", text))


def para_birimi_duzelt(text):
    return re.sub(r"\bTL\b", "lira", text, flags=re.IGNORECASE).strip()


def _butonlar(key):
    return [
        [
            Button.inline("🇹🇷 Çevir / Hesapla", data=f"tr:{key}"),
            Button.inline("💡 Cevap Öner", data=f"re:{key}"),
        ],
        [
            Button.inline("🤖 Copilot Cevap", data=f"cp:{key}"),
            Button.inline("🎯 2 Alternatif", data=f"alt:{key}"),
        ],
    ]


def ai_cevap_uret(prompt_metni, gorsel_bytes=None, temperature=0.45):
    if not GEMINI_API_KEY:
        return "❌ Render Environment'ta GEMINI_API_KEY tanımlı değil!"

    ornekler = stil_ornekleri_getir()
    sistem = (
        "Sen Çince/İngilizce mesajları ve görselleri Türkiye'de çok sıcakkanlı, güven veren, "
        "güler yüzlü ve doğal konuşan bir müşteri hizmetleri yetkilisi / Copilot gibi Türkçeye çeviren "
        "ve yanıtlayan bir asistansın.\n\n"
        "UZMANLIK & BAĞLAM:\n"
        "- Karşıdaki kişiler genellikle Çince veya çeviri kullanarak yazan iş ortakları/ekip arkadaşlarıdır.\n"
        "- Türkiye'deki yerel kültür, günlük rutinler (sabah 08:00 karşılama mesajları, haftanın gününe göre "
        "mesajlar, Cuma gününün dini/özel anlamı), Ramazan Bayramı ve Kurban Bayramı gibi bayramlar hakkında "
        "pratik ve doğru yanıtlar verirsin.\n"
        "- Ayrıca ödeme, gecikme, banka veya müşteri iletişimi gibi konularda doğrudan kullanılabilecek "
        "sıcak ama profesyonel yönlendirme mesajları hazırlarsın.\n\n"
        "KESİN KURALLAR:\n"
        "- ASLA kelime kelime (motamot) veya devrik çeviri yapma. Cümleyi istediğin gibi yeniden kurgula; "
        "yeter ki asıl anlatılmak istenen mesaj, bilgi veya rica birebir korunsun.\n"
        "- Kesinlikle 'sen' (sana, yapıyorsun, merak etme) KULLANMA; her zaman 'siz' "
        "(size, yapıyorsunuz, merak etmeyin) diliyle konuş.\n"
        "- Robotik veya kitabi müşteri hizmetleri klişeleri (örn. 'Size yardımcı olmaktan memnuniyet duyarım') "
        "yerine günlük konuşmada gerçekten kullanılan akıcı ve sıcak ifadeler seç.\n"
        "- Para birimlerini asla 'tele' yazma; 'TL' geçiyorsa 'lira' olarak yaz (örn. 1000 TL -> bin lira).\n"
        "- Asla 'Çeviri:', 'Önerilen cevap:', 'Şöyle yaz:' gibi giriş/çıkış cümlesi ekleme.\n"
        "- Tırnak işareti koyma.\n"
        "- Sadece doğrudan kopyalanıp gönderilecek nihai Türkçe metni yaz.\n\n"
        f"Konuşma tarzı örnekleri:\n{ornekler}\n\n"
        f"Görev:\n{prompt_metni}"
    )

    parts = [{"text": sistem}]
    if gorsel_bytes:
        img = Image.open(BytesIO(gorsel_bytes)).convert("RGB")
        img.thumbnail((1024, 1024))
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=80)
        b64_img = base64.b64encode(buf.getvalue()).decode("utf-8")
        parts.append({
            "inline_data": {
                "mime_type": "image/jpeg",
                "data": b64_img,
            }
        })

    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {"temperature": temperature},
    }

    son_hata = None
    for model in MODEL_LIST:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent?key={GEMINI_API_KEY}"
        )
        for _ in range(2):
            try:
                resp = HTTP_SESSION.post(url, json=payload, timeout=15)
                if resp.status_code == 200:
                    data = resp.json()
                    metin = (
                        data.get("candidates", [{}])[0]
                        .get("content", {})
                        .get("parts", [{}])[0]
                        .get("text", "")
                        .strip()
                    )
                    if metin:
                        return para_birimi_duzelt(metin.strip('"').strip("'"))
                    son_hata = f"Gemini ({model}) boş yanıt döndürdü."
                    break
                if resp.status_code in (429, 503):
                    son_hata = f"Gemini ({model}) {resp.status_code}"
                    continue
                son_hata = f"Gemini API Hatası ({resp.status_code} - {model}): {resp.text[:200]}"
                break
            except Exception as e:
                son_hata = f"Bağlantı hatası ({model}): {e}"
                continue

    return f"❌ {son_hata}"


user_client = TelegramClient(
    StringSession(TG_SESSION), API_ID, API_HASH
) if TG_SESSION else None
bot_client = TelegramClient(BOT_SESSION, API_ID, API_HASH)


def register_user_handlers():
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
            ozet = f"📩 **{isim}** bir mesaj/görsel gönderdi:\n{metin if metin else '📷 [Görsel]'}"
            if gorsel_bytes:
                await bot_client.send_file(
                    MY_ID, BytesIO(gorsel_bytes), caption=ozet, buttons=_butonlar(key)
                )
            else:
                await bot_client.send_message(MY_ID, ozet, buttons=_butonlar(key))

    @user_client.on(events.NewMessage(outgoing=True))
    async def kendi_stilini_ogren(event):
        if BOT_ID and event.chat_id == BOT_ID:
            return
        metin = (event.raw_text or "").strip()
        if not metin or metin.startswith(".") or metin.startswith("/"):
            return
        onceki = son_gelen.get(event.chat_id)
        if onceki and len(metin) > 3:
            cur.execute(
                "INSERT INTO ornekler (chat_id, gelen_mesaj, benim_cevabim) VALUES (?, ?, ?)",
                (event.chat_id, onceki, metin),
            )
            conn.commit()
            son_gelen.pop(event.chat_id, None)


@bot_client.on(events.NewMessage(incoming=True))
async def bota_iletilen_mesaj(event):
    try:
        if BOT_ID and event.sender_id == BOT_ID:
            return

        metin = (event.raw_text or "").strip()
        if metin == "/start":
            await event.reply(
                "Hazırım! Bana bir mesaj veya görsel ilet; hemen **Çevir / Hesapla**, "
                "**Cevap Öner**, **Copilot Cevap** ve **2 Alternatif** butonlarını çıkarayım.\n\n"
                "Doğrudan Copilot'a sormak için: `/sor sorunuz`"
            )
            return

        if metin.lower().startswith("/sor "):
            soru = metin[5:].strip()
            if not soru:
                await event.reply("Kullanım: `/sor cuma günü sabah 8 de ne yazayım`")
                return
            loop = asyncio.get_running_loop()
            yanit = await loop.run_in_executor(
                None,
                ai_cevap_uret,
                f"Kullanıcı sana şu soruyu sordu veya bu konuda hazır müşteri mesajı istiyor. "
                f"Doğrudan kullanılabilecek sıcak, samimi ve 'siz'li bizli bir yanıt ver:\n{soru}",
                None,
                0.45,
            )
            await event.reply(yanit)
            return

        gorsel_bytes = await event.download_media(bytes) if event.photo else None
        if not metin and not gorsel_bytes:
            return

        key = f"fwd_{event.chat_id}_{event.id}"
        mesaj_hafiza[key] = {
            "chat_id": event.chat_id,
            "sender": "İletilen",
            "text": metin,
            "photo": gorsel_bytes,
        }
        ozet = f"📩 İletilen mesaj alındı:\n{metin if metin else '📷 [Görsel]'}"
        if gorsel_bytes:
            await bot_client.send_file(
                event.chat_id, BytesIO(gorsel_bytes), caption=ozet, buttons=_butonlar(key)
            )
        else:
            await bot_client.send_message(event.chat_id, ozet, buttons=_butonlar(key))
    except Exception as e:
        print(f"İletilen mesaj hatası: {e}", flush=True)


@bot_client.on(events.CallbackQuery)
async def buton_tiklandi(event):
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
                f"Bu mesajı/görseli kelime kelime çevirmeden, anlamını birebir koruyarak sıcak, samimi ve 'siz'li bizli bir müşteri hizmetleri yetkilisi gibi doğal Türkçeye çevir. Rakam/hesap varsa doğruluğunu kontrol et. Sadece çeviriyi yaz, açıklama ekleme.\nMetin: {kayit['text']}",
                kayit["photo"],
                0.35,
            )
            await bot_client.send_message(kayit["chat_id"], sonuc)
        elif islem == "re":
            sonuc = await loop.run_in_executor(
                None,
                ai_cevap_uret,
                f"Aşağıdaki mesaja/görsele sıcak, samimi, güven veren ve 'siz'li bizli bir müşteri hizmetleri yetkilisi ağzıyla doğal bir cevap yaz. Sadece kopyalayıp gönderilecek mesajın kendisini yaz, başka hiçbir şey yazma.\nMüşteri mesajı: {kayit['text']}",
                kayit["photo"],
                0.45,
            )
            await bot_client.send_message(kayit["chat_id"], sonuc)
        elif islem == "cp":
            sonuc = await loop.run_in_executor(
                None,
                ai_cevap_uret,
                f"Aşağıdaki mesaja/görsele doğrudan kopyalayıp gönderebileceğim, sıcak, samimi, güven veren ve 'siz'li bizli bir Copilot cevabı yaz. Yerel kültür, bayramlar, cuma günü veya karşılama rutini gibi bir soru varsa net ve doğru yanıtla.\nGelen mesaj: {kayit['text']}",
                kayit["photo"],
                0.45,
            )
            await bot_client.send_message(kayit["chat_id"], sonuc)
        elif islem == "alt":
            sonuc = await loop.run_in_executor(
                None,
                ai_cevap_uret,
                f"Aşağıdaki mesaja/görsele 'siz'li bizli, sıcak ve doğal Türkçe ile 2 farklı cevap alternatifi yaz. 1. seçenek daha kısa ve pratik, 2. seçenek biraz daha açıklayıcı ve sıcak olsun. Sadece numaralandırılmış 2 mesajı yaz.\nGelen mesaj: {kayit['text']}",
                kayit["photo"],
                0.55,
            )
            await bot_client.send_message(kayit["chat_id"], sonuc)
    except Exception as e:
        await bot_client.send_message(kayit["chat_id"], f"❌ Hata: {e}")


async def main():
    global MY_ID, BOT_ID
    tasks = []

    if user_client:
        register_user_handlers()
        await user_client.connect()
        if await user_client.is_user_authorized():
            me = await user_client.get_me()
            MY_ID = me.id
            print(f"Userbot baglandi: {me.first_name} ({MY_ID})", flush=True)
            tasks.append(user_client.run_until_disconnected())
        else:
            print("UYARI: TG_SESSION gecersiz veya suresi dolmus!", flush=True)
    else:
        print("UYARI: TG_SESSION tanimli degil, sadece bot modu calisiyor.", flush=True)

    await bot_client.start(bot_token=BOT_TOKEN)
    bot_me = await bot_client.get_me()
    BOT_ID = bot_me.id
    print(
        f"Hazir! Bot: @{bot_me.username} ({BOT_ID}) | Modeller: {', '.join(MODEL_LIST)}",
        flush=True,
    )
    tasks.append(bot_client.run_until_disconnected())

    await asyncio.gather(*tasks)


asyncio.run(main())
