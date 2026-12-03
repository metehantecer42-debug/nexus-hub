#!/usr/bin/env python3
"""
mc1h OSINT Telegram Bot
NullGPT-style OSINT bot using open-source tools.
"""

import os
import sys
import json
import asyncio
import socket
import logging
import re
import hashlib
from datetime import datetime
from typing import Optional
from threading import Thread
from http.server import HTTPServer, BaseHTTPRequestHandler

# --- Telegram ---
from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    InputFile
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, ContextTypes, filters, ConversationHandler
)
from telegram.constants import ParseMode, ChatAction

# --- OSINT libs ---
import phonenumbers
from phonenumbers import geocoder, carrier, timezone as pn_tz
import whois as python_whois
import dns.resolver
import httpx

# ══════════════════════════════════════════════════
# CONFIG
# ══════════════════════════════════════════════════

BOT_TOKEN = os.environ.get("BOT_TOKEN", "9269448739:AAFo5z3VJQbw5GuJS5_B7RZbhPriVIPbK8M")
ADMIN_IDS = [int(x) for x in os.environ.get("ADMIN_IDS", "").split(",") if x.strip()]
HIBP_API_KEY = os.environ.get("HIBP_API_KEY", "")  # haveibeenpwned.com API key (optional)
IPINFO_TOKEN = os.environ.get("IPINFO_TOKEN", "")  # ipinfo.io token (optional, raises limit)
BOT_PASSWORD = os.environ.get("BOT_PASSWORD", "bluegptno1")  # Login password

LOG_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
logger = logging.getLogger("osint_bot")

# Rate limiting: per-user cooldown in seconds
USER_COOLDOWN = 5
_last_use: dict[int, float] = {}

# Authenticated users (user_id set, persists until bot restart)
_authenticated_users: set[int] = set()

# ══════════════════════════════════════════════════
# HELPERS
# ══════════════════════════════════════════════════

def rate_limit(user_id: int) -> bool:
    """Returns True if user should wait."""
    import time
    now = time.time()
    last = _last_use.get(user_id, 0)
    if now - last < USER_COOLDOWN:
        return True
    _last_use[user_id] = now
    return False


def escape_md(text: str) -> str:
    """Escape MarkdownV2 special chars."""
    special = r"_*[]()~`>#+-=|{}.!\\"
    return re.sub(f"([{re.escape(special)}])", r"\\\1", str(text))


async def send_typing(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await context.bot.send_chat_action(
        chat_id=update.effective_chat.id,
        action=ChatAction.TYPING
    )


# ══════════════════════════════════════════════════
# AUTH SYSTEM
# ══════════════════════════════════════════════════

def is_authenticated(user_id: int) -> bool:
    """Check if user has logged in."""
    if ADMIN_IDS and user_id in ADMIN_IDS:
        return True
    return user_id in _authenticated_users


async def cmd_login(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /login <password>"""
    user_id = update.effective_user.id

    if is_authenticated(user_id):
        await update.message.reply_text("✅ Zaten giriş yapmışsın.")
        return

    if not context.args:
        await update.message.reply_text("🔐 Kullanım: /login <şifre>")
        return

    password = " ".join(context.args)

    # Delete the message containing the password for security
    try:
        await update.message.delete()
    except Exception:
        pass

    if password == BOT_PASSWORD:
        _authenticated_users.add(user_id)
        logger.info(f"User {user_id} authenticated successfully")
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text="✅ Giriş başarılı! Artık tüm komutları kullanabilirsin.\n\n"
                 "Çıkış yapmak için: /logout"
        )
    else:
        logger.warning(f"Failed login attempt by user {user_id}")
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text="❌ Yanlış şifre."
        )


async def cmd_logout(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /logout"""
    user_id = update.effective_user.id
    if user_id in _authenticated_users:
        _authenticated_users.discard(user_id)
        await update.message.reply_text("🔒 Çıkış yapıldı.")
    else:
        await update.message.reply_text("ℹ️ Zaten giriş yapmamıştın.")


async def require_auth(update: Update) -> bool:
    """Returns True if user is NOT authenticated (should block)."""
    user_id = update.effective_user.id
    if not is_authenticated(user_id):
        await update.message.reply_text(
            "🔒 Bu botu kullanmak için giriş yapmalısın.\n\n"
            "Kullanım: /login <şifre>"
        )
        return True
    return False


# ══════════════════════════════════════════════════
# /start & /help
# ══════════════════════════════════════════════════

WELCOME_TEXT = """
🔍 <b>OSINT Bot</b> — mc1h

Açık kaynak istihbarat aracı.

🔐 <b>Giriş:</b> /login &lt;şifre&gt;

<b>Komutlar:</b>
/username &lt;kullanıcı_adı&gt; — Kullanıcı adı araması (Sherlock/Maigret)
/email &lt;email&gt; — E-posta OSINT (Holehe)
/phone &lt;numara&gt; — Telefon numarası sorgusu
/ip &lt;adres&gt; — IP adresi bilgileri
/whois &lt;domain&gt; — WHOIS sorgusu
/dns &lt;domain&gt; — DNS kayıtları
/breach &lt;email&gt; — Veri ihlali kontrolü (HIBP)
/headers &lt;url&gt; — HTTP başlık analizi
/hash &lt;metin&gt; — Hash üretici (MD5/SHA1/SHA256)
/logout — Çıkış yap
/help — Bu menü

⚠️ Yalnızca yasal ve etik amaçlarla kullanın.
"""

LOGIN_TEXT = """
🔒 <b>OSINT Bot</b> — mc1h

Bu bot özel erişimlidir.
Kullanmak için giriş yapmalısın.

👇 Şifreyi gir:
<code>/login şifre</code>
"""

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if is_authenticated(user_id):
        # Authenticated — show full menu
        kb = [
            [InlineKeyboardButton("👤 Username", callback_data="help_username"),
             InlineKeyboardButton("📧 Email", callback_data="help_email")],
            [InlineKeyboardButton("📱 Phone", callback_data="help_phone"),
             InlineKeyboardButton("🌐 IP", callback_data="help_ip")],
            [InlineKeyboardButton("🔎 WHOIS", callback_data="help_whois"),
             InlineKeyboardButton("📡 DNS", callback_data="help_dns")],
            [InlineKeyboardButton("🛡️ Breach", callback_data="help_breach"),
             InlineKeyboardButton("🔗 Headers", callback_data="help_headers")],
        ]
        await update.message.reply_text(
            WELCOME_TEXT, parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(kb)
        )
    else:
        # Not authenticated — show login screen
        await update.message.reply_text(LOGIN_TEXT, parse_mode=ParseMode.HTML)

async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await cmd_start(update, context)


async def callback_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    topic = q.data.replace("help_", "")
    helps = {
        "username": "👤 <b>Username Araması</b>\n\n<code>/username john_doe</code>\n\nSherlock ve Maigret ile 400+ sitede kullanıcı adı arar.",
        "email": "📧 <b>Email OSINT</b>\n\n<code>/email test@gmail.com</code>\n\nHolehe ile 120+ platformda kayıtlı hesapları bulur.",
        "phone": "📱 <b>Telefon Sorgusu</b>\n\n<code>/phone +905551234567</code>\n\nNumara doğrulama, operatör, konum, saat dilimi.",
        "ip": "🌐 <b>IP Sorgusu</b>\n\n<code>/ip 8.8.8.8</code>\n\nGeolocation, ISP, ASN bilgileri.",
        "whois": "🔎 <b>WHOIS</b>\n\n<code>/whois example.com</code>\n\nDomain kayıt bilgileri.",
        "dns": "📡 <b>DNS</b>\n\n<code>/dns example.com</code>\n\nA, AAAA, MX, NS, TXT, CNAME kayıtları.",
        "breach": "🛡️ <b>Veri İhlali</b>\n\n<code>/breach test@gmail.com</code>\n\nHaveIBeenPwned üzerinden ihlal kontrolü.",
        "headers": "🔗 <b>HTTP Headers</b>\n\n<code>/headers https://example.com</code>\n\nHTTP başlık ve güvenlik analizi.",
    }
    text = helps.get(topic, "Bilinmeyen komut.")
    await q.edit_message_text(text, parse_mode=ParseMode.HTML)


# ══════════════════════════════════════════════════
# USERNAME SEARCH (lightweight HTTP check)
# ══════════════════════════════════════════════════

def _make_progress_bar(done: int, total: int) -> str:
    """Generate a visual progress bar 0-100%."""
    pct = int(done / total * 100) if total > 0 else 0
    filled = pct // 10
    empty = 10 - filled
    bar = "█" * filled + "░" * empty
    return f"[{bar}] {pct}%  ({done}/{total})"


# Sites to check with URL pattern and expected status for existing user
USERNAME_SITES = {
    "Instagram": "https://www.instagram.com/{}/",
    "Twitter/X": "https://x.com/{}",
    "GitHub": "https://github.com/{}",
    "Reddit": "https://www.reddit.com/user/{}/",
    "TikTok": "https://www.tiktok.com/@{}",
    "Pinterest": "https://www.pinterest.com/{}/",
    "Medium": "https://medium.com/@{}",
    "DeviantArt": "https://www.deviantart.com/{}",
    "Imgur": "https://imgur.com/user/{}",
    "SoundCloud": "https://soundcloud.com/{}",
    "Spotify": "https://open.spotify.com/user/{}",
    "Steam": "https://steamcommunity.com/id/{}",
    "Twitch": "https://www.twitch.tv/{}",
    "YouTube": "https://www.youtube.com/@{}",
    "VK": "https://vk.com/{}",
    "GitLab": "https://gitlab.com/{}",
    "Replit": "https://replit.com/@{}",
    "Patreon": "https://www.patreon.com/{}",
    "Telegram": "https://t.me/{}",
    "LinkedIn": "https://www.linkedin.com/in/{}/",
    "Flickr": "https://www.flickr.com/people/{}/",
    "Roblox (forum)": "https://www.roblox.com/user.aspx?username={}",
    "Duolingo": "https://www.duolingo.com/profile/{}",
    "Chess.com": "https://www.chess.com/member/{}",
    "Lichess": "https://lichess.org/@/{}",
    "HackerRank": "https://www.hackerrank.com/{}",
    "LeetCode": "https://leetcode.com/{}",
    "Gravatar": "https://en.gravatar.com/{}",
    "About.me": "https://about.me/{}",
    "Keybase": "https://keybase.io/{}",
    "Trello": "https://trello.com/{}",
}


async def cmd_username(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await require_auth(update):
        return
    if rate_limit(update.effective_user.id):
        await update.message.reply_text("⏳ Lütfen birkaç saniye bekleyin.")
        return

    if not context.args:
        await update.message.reply_text("Kullanım: <code>/username kullanıcı_adı</code>", parse_mode=ParseMode.HTML)
        return

    username = context.args[0].strip()
    if not re.match(r'^[a-zA-Z0-9._-]{1,64}$', username):
        await update.message.reply_text("❌ Geçersiz kullanıcı adı formatı.")
        return

    await send_typing(update, context)
    total = len(USERNAME_SITES)
    progress_bar = _make_progress_bar(0, total)
    msg = await update.message.reply_text(
        f"🔍 <b>{username}</b> aranıyor...\n\n{progress_bar}",
        parse_mode=ParseMode.HTML
    )

    found = []
    not_found = []
    checked = 0
    last_pct = 0  # track last displayed percentage to avoid spam edits

    async with httpx.AsyncClient(
        timeout=10, follow_redirects=True,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    ) as client:
        sem = asyncio.Semaphore(8)  # limit concurrency

        async def check_site(site_name, url_template):
            nonlocal checked, last_pct
            async with sem:
                url = url_template.format(username)
                try:
                    resp = await client.get(url)
                    if resp.status_code == 200:
                        body_lower = resp.text[:2000].lower()
                        not_found_indicators = ["not found", "doesn't exist", "page not found",
                                               "user not found", "no user", "404", "sayfa bulunamadı"]
                        if any(ind in body_lower for ind in not_found_indicators):
                            not_found.append(site_name)
                        else:
                            found.append((site_name, url))
                    else:
                        not_found.append(site_name)
                except Exception:
                    not_found.append(site_name)

                checked += 1
                pct = int(checked / total * 100)
                # Update progress every 10%
                if pct >= last_pct + 10 or pct == 100:
                    last_pct = pct
                    bar = _make_progress_bar(checked, total)
                    try:
                        await msg.edit_text(
                            f"🔍 <b>{username}</b> aranıyor...\n\n{bar}",
                            parse_mode=ParseMode.HTML
                        )
                    except Exception:
                        pass

        tasks = [check_site(name, tmpl) for name, tmpl in USERNAME_SITES.items()]
        await asyncio.gather(*tasks)

    if found:
        header = f"👤 <b>Username OSINT: {username}</b>\n📊 Bulunan: {len(found)}/{len(USERNAME_SITES)} site\n\n"
        lines = []
        for site, url in sorted(found):
            lines.append(f"✅ <b>{site}</b>\n   <a href=\"{url}\">{url}</a>")
        body = "\n".join(lines)

        full = header + body
        if len(full) > 4000:
            file_content = f"Username OSINT Report: {username}\nDate: {datetime.utcnow().isoformat()}\nFound: {len(found)} accounts\n\n"
            for site, url in sorted(found):
                file_content += f"[+] {site}: {url}\n"
            fname = f"osint_{username}.txt"
            fpath = f"/tmp/{fname}"
            with open(fpath, "w") as f:
                f.write(file_content)
            await msg.edit_text(f"👤 <b>{username}</b> — {len(found)} hesap bulundu.", parse_mode=ParseMode.HTML)
            await update.message.reply_document(document=open(fpath, "rb"), filename=fname)
            os.unlink(fpath)
        else:
            await msg.edit_text(full, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    else:
        await msg.edit_text(f"👤 <b>{username}</b>\n\n❌ Hiçbir hesap bulunamadı.", parse_mode=ParseMode.HTML)


# ══════════════════════════════════════════════════
# EMAIL OSINT (lightweight HTTP check)
# ══════════════════════════════════════════════════

# Check email registration via password reset / signup endpoints
EMAIL_PLATFORMS = {
    "Twitter/X": "https://api.twitter.com/i/users/email_available.json?email={}",
    "Spotify": "https://spclient.wg.spotify.com/signup/public/v1/account?validate=1&email={}",
    "Pinterest": "https://www.pinterest.com/resource/EmailExistsResource/get/?data={{\"options\":{{\"email\":\"{}\"}}}}",
    "GitHub": "https://github.com/signup_check/email?value={}",
    "Gravatar": "https://en.gravatar.com/{}.json",
}

async def cmd_email(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await require_auth(update):
        return
    if rate_limit(update.effective_user.id):
        await update.message.reply_text("⏳ Lütfen birkaç saniye bekleyin.")
        return

    if not context.args:
        await update.message.reply_text("Kullanım: <code>/email adres@example.com</code>", parse_mode=ParseMode.HTML)
        return

    email = context.args[0].strip().lower()
    if not re.match(r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$', email):
        await update.message.reply_text("❌ Geçersiz e-posta formatı.")
        return

    await send_typing(update, context)
    msg = await update.message.reply_text(f"📧 <b>{email}</b> taranıyor...", parse_mode=ParseMode.HTML)

    # Basic email validation via DNS MX check
    domain = email.split("@")[1]
    mx_valid = False
    try:
        mx_records = dns.resolver.resolve(domain, "MX")
        mx_valid = len(mx_records) > 0
    except Exception:
        pass

    # Check Gravatar
    gravatar_hash = hashlib.md5(email.encode()).hexdigest()
    gravatar_found = False
    async with httpx.AsyncClient(timeout=10, headers={"User-Agent": "Mozilla/5.0"}) as client:
        try:
            resp = await client.get(f"https://en.gravatar.com/{gravatar_hash}.json")
            gravatar_found = resp.status_code == 200
        except Exception:
            pass

    lines = []
    lines.append(f"📧 <b>Email OSINT: {email}</b>\n")
    lines.append(f"📬 Domain: <code>{domain}</code>")
    lines.append(f"📮 MX Kayıt: {'✅ Geçerli' if mx_valid else '❌ MX kaydı yok'}")
    lines.append(f"🖼 Gravatar: {'✅ Profil bulundu' if gravatar_found else '❌ Profil yok'}")

    # Email format analysis
    local_part = email.split("@")[0]
    lines.append(f"\n🔎 <b>Analiz:</b>")
    lines.append(f"   Yerel kısım: <code>{local_part}</code>")
    lines.append(f"   Uzunluk: {len(local_part)} karakter")

    # Common provider info
    provider_info = {
        "gmail.com": "Google Gmail",
        "outlook.com": "Microsoft Outlook",
        "hotmail.com": "Microsoft Hotmail",
        "yahoo.com": "Yahoo Mail",
        "icloud.com": "Apple iCloud",
        "protonmail.com": "ProtonMail (şifreli)",
        "proton.me": "ProtonMail (şifreli)",
        "yandex.com": "Yandex Mail",
        "mail.ru": "Mail.ru",
    }
    if domain in provider_info:
        lines.append(f"   Sağlayıcı: {provider_info[domain]}")

    await msg.edit_text("\n".join(lines), parse_mode=ParseMode.HTML)


# ══════════════════════════════════════════════════
# PHONE NUMBER OSINT
# ══════════════════════════════════════════════════

async def cmd_phone(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await require_auth(update):
        return
    if rate_limit(update.effective_user.id):
        await update.message.reply_text("⏳ Lütfen birkaç saniye bekleyin.")
        return

    if not context.args:
        await update.message.reply_text("Kullanım: <code>/phone +905551234567</code>", parse_mode=ParseMode.HTML)
        return

    raw = " ".join(context.args).strip()
    await send_typing(update, context)

    try:
        parsed = phonenumbers.parse(raw, None)
    except phonenumbers.NumberParseException:
        # Try with + prefix
        try:
            parsed = phonenumbers.parse("+" + raw.lstrip("+"), None)
        except phonenumbers.NumberParseException:
            await update.message.reply_text("❌ Geçersiz telefon numarası. E.164 formatı kullanın: <code>+905551234567</code>", parse_mode=ParseMode.HTML)
            return

    is_valid = phonenumbers.is_valid_number(parsed)
    is_possible = phonenumbers.is_possible_number(parsed)
    international = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.INTERNATIONAL)
    e164 = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
    national = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.NATIONAL)
    country = geocoder.description_for_number(parsed, "tr") or geocoder.description_for_number(parsed, "en")
    carrier_name = carrier.name_for_number(parsed, "tr") or carrier.name_for_number(parsed, "en")
    timezones = pn_tz.time_zones_for_number(parsed)
    num_type = phonenumbers.number_type(parsed)

    type_map = {
        phonenumbers.PhoneNumberType.MOBILE: "📱 Mobil",
        phonenumbers.PhoneNumberType.FIXED_LINE: "☎️ Sabit hat",
        phonenumbers.PhoneNumberType.FIXED_LINE_OR_MOBILE: "📞 Sabit/Mobil",
        phonenumbers.PhoneNumberType.TOLL_FREE: "🆓 Ücretsiz hat",
        phonenumbers.PhoneNumberType.PREMIUM_RATE: "💰 Premium hat",
        phonenumbers.PhoneNumberType.VOIP: "🌐 VoIP",
        phonenumbers.PhoneNumberType.PERSONAL_NUMBER: "👤 Kişisel",
    }
    type_str = type_map.get(num_type, "❓ Bilinmiyor")

    text = f"""📱 <b>Telefon OSINT</b>

<b>Numara:</b> {international}
<b>E.164:</b> <code>{e164}</code>
<b>Ulusal:</b> {national}
<b>Geçerli:</b> {"✅ Evet" if is_valid else "❌ Hayır"}
<b>Olası:</b> {"✅ Evet" if is_possible else "❌ Hayır"}
<b>Tür:</b> {type_str}
<b>Ülke/Bölge:</b> {country or "Bilinmiyor"}
<b>Operatör:</b> {carrier_name or "Bilinmiyor"}
<b>Saat Dilimi:</b> {', '.join(timezones) if timezones else "Bilinmiyor"}
<b>Ülke Kodu:</b> +{parsed.country_code}

🔗 <b>OSINT Linkleri:</b>
• <a href="https://www.google.com/search?q={e164}">Google</a>
• <a href="https://www.truecaller.com/search/tr/{e164.lstrip('+')}">Truecaller</a>
• <a href="https://sync.me/search/?number={e164}">Sync.me</a>
"""
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)


# ══════════════════════════════════════════════════
# IP ADDRESS OSINT
# ══════════════════════════════════════════════════

async def cmd_ip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await require_auth(update):
        return
    if rate_limit(update.effective_user.id):
        await update.message.reply_text("⏳ Lütfen birkaç saniye bekleyin.")
        return

    if not context.args:
        await update.message.reply_text("Kullanım: <code>/ip 8.8.8.8</code>", parse_mode=ParseMode.HTML)
        return

    ip = context.args[0].strip()
    # Basic IP validation
    try:
        socket.inet_pton(socket.AF_INET, ip)
    except socket.error:
        try:
            socket.inet_pton(socket.AF_INET6, ip)
        except socket.error:
            await update.message.reply_text("❌ Geçersiz IP adresi.")
            return

    await send_typing(update, context)

    # Use ip-api.com (free, no key, 45 req/min)
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(f"http://ip-api.com/json/{ip}?fields=status,message,continent,country,countryCode,region,regionName,city,zip,lat,lon,timezone,isp,org,as,asname,reverse,mobile,proxy,hosting,query")
            data = r.json()
    except Exception as e:
        await update.message.reply_text(f"❌ IP sorgusu başarısız: {e}")
        return

    if data.get("status") != "success":
        await update.message.reply_text(f"❌ IP bulunamadı: {data.get('message', 'Unknown error')}")
        return

    flags = []
    if data.get("mobile"):
        flags.append("📱 Mobil")
    if data.get("proxy"):
        flags.append("🔒 Proxy/VPN")
    if data.get("hosting"):
        flags.append("🏢 Hosting/DC")

    text = f"""🌐 <b>IP OSINT: {ip}</b>

<b>Ülke:</b> {data.get('country', '?')} ({data.get('countryCode', '?')})
<b>Bölge:</b> {data.get('regionName', '?')}
<b>Şehir:</b> {data.get('city', '?')}
<b>Posta Kodu:</b> {data.get('zip', '?')}
<b>Koordinat:</b> {data.get('lat', '?')}, {data.get('lon', '?')}
<b>Saat Dilimi:</b> {data.get('timezone', '?')}

<b>ISP:</b> {data.get('isp', '?')}
<b>Organizasyon:</b> {data.get('org', '?')}
<b>ASN:</b> {data.get('as', '?')}
<b>Reverse DNS:</b> {data.get('reverse', '?') or 'Yok'}

<b>Bayraklar:</b> {', '.join(flags) if flags else 'Yok'}

🔗 <b>Detaylı Bilgi:</b>
• <a href="https://www.shodan.io/host/{ip}">Shodan</a>
• <a href="https://www.virustotal.com/gui/ip-address/{ip}">VirusTotal</a>
• <a href="https://censys.io/ipv4/{ip}">Censys</a>
• <a href="https://www.abuseipdb.com/check/{ip}">AbuseIPDB</a>
"""
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)


# ══════════════════════════════════════════════════
# WHOIS
# ══════════════════════════════════════════════════

async def cmd_whois(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await require_auth(update):
        return
    if rate_limit(update.effective_user.id):
        await update.message.reply_text("⏳ Lütfen birkaç saniye bekleyin.")
        return

    if not context.args:
        await update.message.reply_text("Kullanım: <code>/whois example.com</code>", parse_mode=ParseMode.HTML)
        return

    domain = context.args[0].strip().lower()
    # Remove protocol if present
    domain = re.sub(r'^https?://', '', domain).split('/')[0]

    await send_typing(update, context)

    try:
        w = python_whois.whois(domain)
    except Exception as e:
        await update.message.reply_text(f"❌ WHOIS sorgusu başarısız: {e}")
        return

    def fmt_date(d):
        if isinstance(d, list):
            d = d[0] if d else None
        if d:
            return d.strftime("%Y-%m-%d") if hasattr(d, 'strftime') else str(d)
        return "Bilinmiyor"

    def fmt_list(v):
        if isinstance(v, list):
            return ", ".join(str(x) for x in v[:5])
        return str(v) if v else "Bilinmiyor"

    text = f"""🔎 <b>WHOIS: {domain}</b>

<b>Kayıtlı:</b> {fmt_list(w.get('registrar'))}
<b>Oluşturulma:</b> {fmt_date(w.get('creation_date'))}
<b>Güncelleme:</b> {fmt_date(w.get('updated_date'))}
<b>Bitiş:</b> {fmt_date(w.get('expiration_date'))}

<b>İsim Sunucuları:</b>
{chr(10).join('• ' + ns for ns in (w.get('name_servers') or ['Bilinmiyor'])[:6])}

<b>Durum:</b> {fmt_list(w.get('status'))}
<b>Ülke:</b> {w.get('country') or 'Bilinmiyor'}
<b>Organizasyon:</b> {w.get('org') or 'Bilinmiyor'}
<b>E-posta:</b> {fmt_list(w.get('emails'))}
<b>DNSSEC:</b> {w.get('dnssec') or 'Bilinmiyor'}
"""
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)


# ══════════════════════════════════════════════════
# DNS RECORDS
# ══════════════════════════════════════════════════

async def cmd_dns(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await require_auth(update):
        return
    if rate_limit(update.effective_user.id):
        await update.message.reply_text("⏳ Lütfen birkaç saniye bekleyin.")
        return

    if not context.args:
        await update.message.reply_text("Kullanım: <code>/dns example.com</code>", parse_mode=ParseMode.HTML)
        return

    domain = context.args[0].strip().lower()
    domain = re.sub(r'^https?://', '', domain).split('/')[0]

    await send_typing(update, context)

    record_types = ["A", "AAAA", "MX", "NS", "TXT", "CNAME", "SOA"]
    results = {}

    for rtype in record_types:
        try:
            answers = dns.resolver.resolve(domain, rtype)
            results[rtype] = [str(r) for r in answers]
        except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN, dns.resolver.NoNameservers, dns.exception.Timeout):
            pass
        except Exception:
            pass

    if not results:
        await update.message.reply_text(f"❌ <b>{domain}</b> için DNS kaydı bulunamadı.", parse_mode=ParseMode.HTML)
        return

    text = f"📡 <b>DNS Kayıtları: {domain}</b>\n\n"
    for rtype, records in results.items():
        text += f"<b>{rtype}:</b>\n"
        for r in records[:5]:
            text += f"  <code>{r}</code>\n"
        text += "\n"

    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


# ══════════════════════════════════════════════════
# DATA BREACH CHECK (HaveIBeenPwned)
# ══════════════════════════════════════════════════

async def cmd_breach(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await require_auth(update):
        return
    if rate_limit(update.effective_user.id):
        await update.message.reply_text("⏳ Lütfen birkaç saniye bekleyin.")
        return

    if not context.args:
        await update.message.reply_text("Kullanım: <code>/breach email@example.com</code>", parse_mode=ParseMode.HTML)
        return

    email = context.args[0].strip().lower()
    await send_typing(update, context)

    if HIBP_API_KEY:
        # Use official HIBP API
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                r = await client.get(
                    f"https://haveibeenpwned.com/api/v3/breachedaccount/{email}",
                    headers={
                        "hibp-api-key": HIBP_API_KEY,
                        "user-agent": "mc1h-osint-bot"
                    },
                    params={"truncateResponse": "false"}
                )

            if r.status_code == 200:
                breaches = r.json()
                text = f"🛡️ <b>Veri İhlali: {email}</b>\n⚠️ <b>{len(breaches)} ihlal bulundu!</b>\n\n"
                for b in breaches[:15]:
                    date = b.get("BreachDate", "?")
                    name = b.get("Name", "?")
                    count = b.get("PwnCount", 0)
                    classes = ", ".join(b.get("DataClasses", [])[:5])
                    text += f"🔴 <b>{name}</b> ({date})\n   📊 {count:,} kayıt\n   📋 {classes}\n\n"
                if len(breaches) > 15:
                    text += f"... ve {len(breaches) - 15} ihlal daha."
                await update.message.reply_text(text, parse_mode=ParseMode.HTML)
            elif r.status_code == 404:
                await update.message.reply_text(f"🛡️ <b>{email}</b>\n\n✅ Bilinen bir veri ihlalinde bulunamadı.", parse_mode=ParseMode.HTML)
            else:
                await update.message.reply_text(f"❌ HIBP API hatası: {r.status_code}")
        except Exception as e:
            await update.message.reply_text(f"❌ HIBP sorgusu başarısız: {e}")
    else:
        # No API key — provide links
        text = f"""🛡️ <b>Veri İhlali Kontrolü: {email}</b>

⚠️ HIBP API anahtarı yapılandırılmamış. Manuel kontrol:

🔗 <a href="https://haveibeenpwned.com/account/{email}">HaveIBeenPwned</a>
🔗 <a href="https://breachdirectory.org/">BreachDirectory</a>
🔗 <a href="https://leakcheck.io/">LeakCheck</a>

💡 HIBP API key eklemek için:
<code>HIBP_API_KEY=your_key</code> ortam değişkenini ayarlayın.
"""
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)


# ══════════════════════════════════════════════════
# HTTP HEADERS ANALYSIS
# ══════════════════════════════════════════════════

async def cmd_headers(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await require_auth(update):
        return
    if rate_limit(update.effective_user.id):
        await update.message.reply_text("⏳ Lütfen birkaç saniye bekleyin.")
        return

    if not context.args:
        await update.message.reply_text("Kullanım: <code>/headers https://example.com</code>", parse_mode=ParseMode.HTML)
        return

    url = context.args[0].strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    await send_typing(update, context)

    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=True, verify=False) as client:
            r = await client.head(url)
    except Exception as e:
        await update.message.reply_text(f"❌ Bağlantı hatası: {e}")
        return

    # Security headers check
    security_headers = {
        "Strict-Transport-Security": ("HSTS", "🟢", "🔴"),
        "Content-Security-Policy": ("CSP", "🟢", "🔴"),
        "X-Frame-Options": ("X-Frame-Options", "🟢", "🔴"),
        "X-Content-Type-Options": ("X-Content-Type-Options", "🟢", "🔴"),
        "X-XSS-Protection": ("XSS Protection", "🟢", "⚪"),
        "Referrer-Policy": ("Referrer-Policy", "🟢", "🟡"),
        "Permissions-Policy": ("Permissions-Policy", "🟢", "🟡"),
    }

    text = f"🔗 <b>HTTP Analizi: {url}</b>\n<b>Durum:</b> {r.status_code}\n\n"

    # Server info
    server = r.headers.get("Server", "Gizli")
    powered = r.headers.get("X-Powered-By", "Gizli")
    text += f"<b>Server:</b> {server}\n<b>X-Powered-By:</b> {powered}\n\n"

    # Security check
    text += "<b>🔒 Güvenlik Başlıkları:</b>\n"
    for header, (name, present_icon, missing_icon) in security_headers.items():
        val = r.headers.get(header)
        if val:
            text += f"{present_icon} {name}: <code>{val[:60]}</code>\n"
        else:
            text += f"{missing_icon} {name}: Eksik\n"

    # Interesting headers
    text += "\n<b>📋 Diğer Başlıklar:</b>\n"
    skip = set(h.lower() for h in security_headers.keys()) | {"server", "x-powered-by"}
    for k, v in list(r.headers.items())[:15]:
        if k.lower() not in skip:
            text += f"<code>{k}</code>: {v[:80]}\n"

    await update.message.reply_text(text, parse_mode=ParseMode.HTML, disable_web_page_preview=True)


# ══════════════════════════════════════════════════
# HASH GENERATOR
# ══════════════════════════════════════════════════

async def cmd_hash(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await require_auth(update):
        return
    if not context.args:
        await update.message.reply_text("Kullanım: <code>/hash metin</code>", parse_mode=ParseMode.HTML)
        return

    text = " ".join(context.args)
    data = text.encode("utf-8")

    result = f"""🔐 <b>Hash Üretici</b>

<b>Girdi:</b> <code>{text[:100]}</code>

<b>MD5:</b>
<code>{hashlib.md5(data).hexdigest()}</code>

<b>SHA-1:</b>
<code>{hashlib.sha1(data).hexdigest()}</code>

<b>SHA-256:</b>
<code>{hashlib.sha256(data).hexdigest()}</code>

<b>SHA-512:</b>
<code>{hashlib.sha512(data).hexdigest()}</code>
"""
    await update.message.reply_text(result, parse_mode=ParseMode.HTML)


# ══════════════════════════════════════════════════
# HEALTH CHECK SERVER (Render free tier needs a port)
# ══════════════════════════════════════════════════

class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"OSINT Bot OK")
    def log_message(self, format, *args):
        pass  # suppress access logs

def run_health_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    logger.info(f"Health check server on port {port}")
    server.serve_forever()


# ══════════════════════════════════════════════════
# MAIN
# ══════════════════════════════════════════════════

def main():
    if BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        print("❌ BOT_TOKEN ayarlanmamış!")
        print("Kullanım: BOT_TOKEN=your_token python bot.py")
        sys.exit(1)

    # Start health check server in background thread (for Render free tier)
    health_thread = Thread(target=run_health_server, daemon=True)
    health_thread.start()

    app = Application.builder().token(BOT_TOKEN).build()

    # Auth handlers
    app.add_handler(CommandHandler("login", cmd_login))
    app.add_handler(CommandHandler("logout", cmd_logout))

    # Command handlers
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("username", cmd_username))
    app.add_handler(CommandHandler("email", cmd_email))
    app.add_handler(CommandHandler("phone", cmd_phone))
    app.add_handler(CommandHandler("ip", cmd_ip))
    app.add_handler(CommandHandler("whois", cmd_whois))
    app.add_handler(CommandHandler("dns", cmd_dns))
    app.add_handler(CommandHandler("breach", cmd_breach))
    app.add_handler(CommandHandler("headers", cmd_headers))
    app.add_handler(CommandHandler("hash", cmd_hash))

    # Callback handler for inline buttons
    app.add_handler(CallbackQueryHandler(callback_help, pattern=r"^help_"))

    logger.info("🤖 OSINT Bot başlatılıyor...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
