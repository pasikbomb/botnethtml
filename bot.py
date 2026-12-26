import asyncio
import io
import logging
import os
import random
import re
import socket
from datetime import datetime, timezone, timedelta
from email.message import EmailMessage

import aiosqlite
import aiosmtplib
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message, CallbackQuery, PreCheckoutQuery, LabeledPrice,
    InlineKeyboardMarkup, InlineKeyboardButton
)
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
DB_PATH = os.getenv("DB_PATH", "security_center.sqlite3")
ADMIN_IDS = {
    int(x.strip()) for x in os.getenv("ADMIN_IDS", "9015878833,8399384146").split(",")
    if x.strip().isdigit()
}

if not BOT_TOKEN:
    raise RuntimeError("Укажите BOT_TOKEN в файле .env")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s"
)
log = logging.getLogger("tg_security_center")

dp = Dispatcher()

ABUSE_TO = "abuse@telegram.org"

SUBSCRIPTION_PLANS = {
    7: {"price": 150, "title": "7 дней"},
    30: {"price": 299, "title": "30 дней"},
    90: {"price": 699, "title": "90 дней"},
}

CATEGORIES = {
    "fraud": "💳 Мошенничество",
    "impersonation": "👤 Выдача себя за другого",
    "spam": "📨 Спам",
    "threats": "⚠️ Угрозы",
    "privacy": "🔒 Нарушение приватности",
    "other": "❔ Другое",
}

CATEGORY_SHORT = {
    "fraud": "Мошенничество",
    "impersonation": "Имперсонация",
    "spam": "Спам",
    "threats": "Угрозы",
    "privacy": "Приватность",
    "other": "Другое",
}

REPORT_TEMPLATES = {
    "fraud": {
        "subject": "Report: Fraud / Scam — {report_id}",
        "body": (
            "Hello Telegram Trust & Safety,\n\n"
            "I am reporting an account/channel that I believe violates Telegram's Terms of Service.\n\n"
            "Category: Fraud / Scam\n"
            "Target: {target}\n"
            "Report ID: {report_id}\n\n"
            "Details:\n{details}\n\n"
            "Evidence:\n{evidence}\n\n"
            "Please review and take appropriate action.\n\n"
            "Regards,\n{from_email}\n"
        ),
    },
    "impersonation": {
        "subject": "Report: Impersonation — {report_id}",
        "body": (
            "Hello Telegram Trust & Safety,\n\n"
            "I am reporting an account/channel impersonating another person or entity.\n\n"
            "Category: Impersonation\n"
            "Target: {target}\n"
            "Report ID: {report_id}\n\n"
            "Details:\n{details}\n\n"
            "Evidence:\n{evidence}\n\n"
            "Please review and take appropriate action.\n\n"
            "Regards,\n{from_email}\n"
        ),
    },
    "spam": {
        "subject": "Report: Spam — {report_id}",
        "body": (
            "Hello Telegram Trust & Safety,\n\n"
            "I am reporting an account/channel distributing spam.\n\n"
            "Category: Spam\n"
            "Target: {target}\n"
            "Report ID: {report_id}\n\n"
            "Details:\n{details}\n\n"
            "Evidence:\n{evidence}\n\n"
            "Please review and take appropriate action.\n\n"
            "Regards,\n{from_email}\n"
        ),
    },
    "threats": {
        "subject": "Report: Threats / Harassment — {report_id}",
        "body": (
            "Hello Telegram Trust & Safety,\n\n"
            "I am reporting an account/channel making threats or harassing users.\n\n"
            "Category: Threats / Harassment\n"
            "Target: {target}\n"
            "Report ID: {report_id}\n\n"
            "Details:\n{details}\n\n"
            "Evidence:\n{evidence}\n\n"
            "Please review and take appropriate action.\n\n"
            "Regards,\n{from_email}\n"
        ),
    },
    "privacy": {
        "subject": "Report: Privacy Violation — {report_id}",
        "body": (
            "Hello Telegram Trust & Safety,\n\n"
            "I am reporting an account/channel violating privacy.\n\n"
            "Category: Privacy Violation\n"
            "Target: {target}\n"
            "Report ID: {report_id}\n\n"
            "Details:\n{details}\n\n"
            "Evidence:\n{evidence}\n\n"
            "Please review and take appropriate action.\n\n"
            "Regards,\n{from_email}\n"
        ),
    },
    "other": {
        "subject": "Report: Terms of Service Violation — {report_id}",
        "body": (
            "Hello Telegram Trust & Safety,\n\n"
            "I am reporting an account/channel that I believe violates Telegram's Terms of Service.\n\n"
            "Category: Other\n"
            "Target: {target}\n"
            "Report ID: {report_id}\n\n"
            "Details:\n{details}\n\n"
            "Evidence:\n{evidence}\n\n"
            "Please review and take appropriate action.\n\n"
            "Regards,\n{from_email}\n"
        ),
    },
}

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
LINE = "━━━━━━━━━━━━━━━━━━━━"

# ---------- SMTP-маршрутизация ----------

# Microsoft-домены (все региональные варианты)
MS_DOMAINS = {
    "hotmail.com", "outlook.com", "live.com", "msn.com",
    "hotmail.co.uk", "hotmail.it", "live.it", "outlook.it",
    "hotmail.fr", "live.fr", "outlook.fr",
    "hotmail.de", "live.de", "outlook.de",
    "hotmail.es", "live.es", "outlook.es",
    "hotmail.com.br", "live.com.br", "outlook.com.br",
    "hotmail.ru", "live.ru", "outlook.ru",
    "hotmail.be", "live.be", "outlook.be",
    "hotmail.nl", "live.nl", "outlook.nl",
    "hotmail.pl", "live.pl", "outlook.pl",
    "hotmail.pt", "live.pt", "outlook.pt",
    "hotmail.ch", "live.ch", "outlook.ch",
    "hotmail.at", "live.at", "outlook.at",
    "hotmail.se", "live.se", "outlook.se",
    "hotmail.dk", "live.dk", "outlook.dk",
    "hotmail.no", "live.no", "outlook.no",
    "hotmail.fi", "live.fi", "outlook.fi",
    "hotmail.gr", "live.gr", "outlook.gr",
    "hotmail.com.tr", "live.com.tr", "outlook.com.tr",
    "hotmail.com.au", "live.com.au", "outlook.com.au",
    "hotmail.ca", "live.ca", "outlook.ca",
    "hotmail.co.jp", "live.jp", "outlook.jp",
    "hotmail.co.kr", "live.co.kr", "outlook.co.kr",
    "hotmail.com.hk", "live.hk", "outlook.hk",
    "hotmail.com.tw", "live.tw", "outlook.tw",
    "hotmail.sg", "live.sg", "outlook.sg",
    "hotmail.in", "live.in", "outlook.in",
    "hotmail.com.mx", "live.com.mx", "outlook.com.mx",
    "hotmail.com.ar", "live.com.ar", "outlook.com.ar",
    "hotmail.cl", "live.cl", "outlook.cl",
    "hotmail.co", "live.co", "outlook.co",
    "hotmail.pe", "live.pe", "outlook.pe",
    "hotmail.com.ua", "live.com.ua", "outlook.com.ua",
    "hotmail.kz", "live.kz", "outlook.kz",
    "hotmail.by", "live.by", "outlook.by",
    "hotmail.az", "live.az", "outlook.az",
    "hotmail.ge", "live.ge", "outlook.ge",
    "hotmail.am", "live.am", "outlook.am",
    "hotmail.lt", "live.lt", "outlook.lt",
    "hotmail.lv", "live.lv", "outlook.lv",
    "hotmail.ee", "live.ee", "outlook.ee",
    "hotmail.cz", "live.cz", "outlook.cz",
    "hotmail.sk", "live.sk", "outlook.sk",
    "hotmail.hu", "live.hu", "outlook.hu",
    "hotmail.ro", "live.ro", "outlook.ro",
    "hotmail.bg", "live.bg", "outlook.bg",
    "hotmail.hr", "live.hr", "outlook.hr",
    "hotmail.rs", "live.rs", "outlook.rs",
    "hotmail.si", "live.si", "outlook.si",
    "hotmail.ba", "live.ba", "outlook.ba",
    "hotmail.mk", "live.mk", "outlook.mk",
    "hotmail.al", "live.al", "outlook.al",
    "hotmail.ie", "live.ie", "outlook.ie",
    "hotmail.is", "live.is", "outlook.is",
    "hotmail.lu", "live.lu", "outlook.lu",
    "hotmail.li", "live.li", "outlook.li",
    "hotmail.mc", "live.mc", "outlook.mc",
    "hotmail.ad", "live.ad", "outlook.ad",
    "hotmail.sm", "live.sm", "outlook.sm",
    "hotmail.va", "live.va", "outlook.va",
    "hotmail.me", "live.me", "outlook.me",
    "hotmail.cy", "live.cy", "outlook.cy",
    "hotmail.mt", "live.mt", "outlook.mt",
    "hotmail.fo", "live.fo", "outlook.fo",
    "hotmail.gl", "live.gl", "outlook.gl",
    "hotmail.gi", "live.gi", "outlook.gi",
    "hotmail.im", "live.im", "outlook.im",
    "hotmail.je", "live.je", "outlook.je",
    "hotmail.gg", "live.gg", "outlook.gg",
    "hotmail.co.il", "live.co.il", "outlook.co.il",
    "hotmail.ir", "live.ir", "outlook.ir",
    "hotmail.iq", "live.iq", "outlook.iq",
    "hotmail.sa", "live.sa", "outlook.sa",
    "hotmail.ae", "live.ae", "outlook.ae",
    "hotmail.qa", "live.qa", "outlook.qa",
    "hotmail.kw", "live.kw", "outlook.kw",
    "hotmail.bh", "live.bh", "outlook.bh",
    "hotmail.om", "live.om", "outlook.om",
    "hotmail.jo", "live.jo", "outlook.jo",
    "hotmail.lb", "live.lb", "outlook.lb",
    "hotmail.sy", "live.sy", "outlook.sy",
    "hotmail.eg", "live.eg", "outlook.eg",
    "hotmail.ma", "live.ma", "outlook.ma",
    "hotmail.dz", "live.dz", "outlook.dz",
    "hotmail.tn", "live.tn", "outlook.tn",
    "hotmail.ly", "live.ly", "outlook.ly",
    "hotmail.sd", "live.sd", "outlook.sd",
    "hotmail.et", "live.et", "outlook.et",
    "hotmail.ke", "live.ke", "outlook.ke",
    "hotmail.tz", "live.tz", "outlook.tz",
    "hotmail.ug", "live.ug", "outlook.ug",
    "hotmail.ng", "live.ng", "outlook.ng",
    "hotmail.gh", "live.gh", "outlook.gh",
    "hotmail.za", "live.za", "outlook.za",
    "hotmail.com.ng", "live.com.ng", "outlook.com.ng",
    "hotmail.co.za", "live.co.za", "outlook.co.za",
    "hotmail.co.ke", "live.co.ke", "outlook.co.ke",
    "hotmail.co.tz", "live.co.tz", "outlook.co.tz",
    "hotmail.co.ug", "live.co.ug", "outlook.co.ug",
    "hotmail.co.zw", "live.co.zw", "outlook.co.zw",
    "hotmail.co.bw", "live.co.bw", "outlook.co.bw",
    "hotmail.co.zm", "live.co.zm", "outlook.co.zm",
    "hotmail.co.mz", "live.co.mz", "outlook.co.mz",
    "hotmail.co.ao", "live.co.ao", "outlook.co.ao",
    "hotmail.co.ma", "live.co.ma", "outlook.co.ma",
    "hotmail.co.id", "live.co.id", "outlook.co.id",
    "hotmail.com.my", "live.com.my", "outlook.com.my",
    "hotmail.com.ph", "live.com.ph", "outlook.com.ph",
    "hotmail.com.vn", "live.com.vn", "outlook.com.vn",
    "hotmail.co.th", "live.co.th", "outlook.co.th",
    "hotmail.com.bd", "live.com.bd", "outlook.com.bd",
    "hotmail.com.pk", "live.com.pk", "outlook.com.pk",
    "hotmail.lk", "live.lk", "outlook.lk",
    "hotmail.np", "live.np", "outlook.np",
    "hotmail.mn", "live.mn", "outlook.mn",
    "hotmail.kh", "live.kh", "outlook.kh",
    "hotmail.la", "live.la", "outlook.la",
    "hotmail.mm", "live.mm", "outlook.mm",
    "hotmail.cn", "live.cn", "outlook.cn",
}

GMAIL_DOMAINS = {"gmail.com", "googlemail.com"}
MAILRU_DOMAINS = {"mail.ru", "inbox.ru", "list.ru", "bk.ru", "internet.ru", "mail.ua"}
YANDEX_DOMAINS = {"yandex.ru", "yandex.com", "yandex.ua", "yandex.by", "yandex.kz", "ya.ru", "narod.ru"}
UKR_DOMAINS = {"ukr.net", "i.ua", "meta.ua", "email.ua", "online.ua"}
ICLOUD_DOMAINS = {"icloud.com", "me.com", "mac.com"}
YAHOO_DOMAINS = {"yahoo.com", "yahoo.co.uk", "yahoo.fr", "yahoo.de", "yahoo.it", "yahoo.es", "ymail.com", "rocketmail.com"}
PROTON_DOMAINS = {"protonmail.com", "proton.me", "pm.me"}
GMX_DOMAINS = {"gmx.com", "gmx.net", "gmx.de", "gmx.at", "gmx.ch"}
ZOHO_DOMAINS = {"zoho.com", "zohomail.com"}
RAMBLER_DOMAINS = {"rambler.ru", "lenta.ru", "ro.ru", "autorambler.ru", "myrambler.ru", "r0.ru"}
META_DOMAINS = {"facebook.com", "fb.com", "instagram.com"}
SEZNAM_DOMAINS = {"seznam.cz", "email.cz", "post.cz"}
MAILCOM_DOMAINS = {"mail.com", "email.com", "usa.com", "myself.com", "consultant.com", "accountant.com", "engineer.com", "doctor.com", "lawyer.com", "techie.com", "programmer.net", "cheerful.com", "safrica.com", "africa.com", "asia.com", "europe.com", "post.com", "gardener.com", "artlover.com", "contractor.net", "technologist.com", "realestate.com", "snake.com", "quiz.com", "games.com", "music.com", "sports.com", "travel.com", "finance.com", "career.com", "fitness.com", "cooking.com", "hobby.com", "science.com", "tech.com", "business.com", "shop.com", "news.com", "blog.com", "photo.com", "video.com", "film.com", "book.com", "auto.com", "moto.com", "bike.com", "run.com", "swim.com", "ski.com", "surf.com", "dance.com", "sing.com", "play.com", "work.com", "home.com", "family.com", "kids.com", "pet.com", "dog.com", "cat.com", "fish.com", "bird.com", "horse.com", "farm.com", "garden.com", "cook.com", "bake.com", "brew.com", "wine.com", "beer.com", "tea.com", "coffee.com", "food.com", "pizza.com", "burger.com", "sushi.com", "cake.com", "candy.com", "chocolate.com", "fruit.com", "veg.com", "meat.com", "bread.com", "milk.com", "cheese.com", "butter.com", "egg.com", "sugar.com", "salt.com", "pepper.com", "spice.com", "herb.com", "oil.com", "vinegar.com", "sauce.com", "soup.com", "salad.com", "sandwich.com", "burger.net", "pizza.net", "sushi.net", "taco.net", "pasta.net", "noodle.net", "rice.net", "bean.net", "corn.net", "wheat.net", "rye.net", "oat.net", "barley.net", "malt.net", "hop.net", "grape.net", "apple.net", "pear.net", "plum.net", "peach.net", "cherry.net", "berry.net", "melon.net", "kiwi.net", "mango.net", "lemon.net", "lime.net", "orange.net", "banana.net", "pineapple.net", "coconut.net", "almond.net", "walnut.net", "pecan.net", "cashew.net", "pistachio.net", "hazelnut.net", "peanut.net"}

# Сводная таблица: domain -> (host, port, use_tls)
SMTP_ROUTES = {}
for d in MS_DOMAINS:
    SMTP_ROUTES[d] = ("smtp-mail.outlook.com", 587, True)
for d in GMAIL_DOMAINS:
    SMTP_ROUTES[d] = ("smtp.gmail.com", 587, True)
for d in MAILRU_DOMAINS:
    SMTP_ROUTES[d] = ("smtp.mail.ru", 465, True)
for d in YANDEX_DOMAINS:
    SMTP_ROUTES[d] = ("smtp.yandex.ru", 465, True)
for d in UKR_DOMAINS:
    SMTP_ROUTES[d] = ("smtp.ukr.net", 465, True)
for d in ICLOUD_DOMAINS:
    SMTP_ROUTES[d] = ("smtp.mail.me.com", 587, True)
for d in YAHOO_DOMAINS:
    SMTP_ROUTES[d] = ("smtp.mail.yahoo.com", 587, True)
for d in PROTON_DOMAINS:
    SMTP_ROUTES[d] = ("smtp.protonmail.ch", 587, True)
for d in GMX_DOMAINS:
    SMTP_ROUTES[d] = ("mail.gmx.com", 587, True)
for d in ZOHO_DOMAINS:
    SMTP_ROUTES[d] = ("smtp.zoho.com", 587, True)
for d in RAMBLER_DOMAINS:
    SMTP_ROUTES[d] = ("smtp.rambler.ru", 465, True)
for d in META_DOMAINS:
    SMTP_ROUTES[d] = ("smtp.facebook.com", 587, True)
for d in SEZNAM_DOMAINS:
    SMTP_ROUTES[d] = ("smtp.seznam.cz", 465, True)
for d in MAILCOM_DOMAINS:
    SMTP_ROUTES[d] = ("smtp.mail.com", 587, True)

# Домены, которые требуют OAuth2 / app password и не пройдут по обычному паролю
OAUTH_REQUIRED_DOMAINS = MS_DOMAINS | GMAIL_DOMAINS | YAHOO_DOMAINS | ICLOUD_DOMAINS

# Домены, которые точно не поддерживают basic auth
NO_BASIC_AUTH_DOMAINS = {"gmail.com", "googlemail.com"} | MS_DOMAINS | YAHOO_DOMAINS | ICLOUD_DOMAINS


def smtp_for_email(email, explicit_host=None, explicit_port=None):
    domain = email.rsplit("@", 1)[-1].lower()
    if explicit_host:
        return explicit_host, explicit_port or 587, True
    if domain in SMTP_ROUTES:
        return SMTP_ROUTES[domain]
    # fallback по префиксу для региональных Microsoft-доменов
    if domain.startswith(("hotmail.", "outlook.", "live.", "msn.")):
        return "smtp-mail.outlook.com", 587, True
    return f"smtp.{domain}", 587, True


def classify_smtp_error(exc) -> tuple[str, bool]:
    """Возвращает (код_ошибки, можно_ли_ретраить)."""
    text = str(exc).lower()
    if isinstance(exc, socket.gaierror) or "name or service not known" in text or "nodename nor servname" in text or "getaddrinfo failed" in text:
        return ("dns", False)
    if isinstance(exc, aiosmtplib.SMTPAuthenticationError) or "authentication" in text or "auth" in text and "failed" in text:
        return ("auth", False)
    if "app password" in text or "application-specific" in text or "oauth" in text or "basic authentication" in text or "login denied" in text:
        return ("auth_oauth", False)
    if "timeout" in text or "timed out" in text:
        return ("timeout", True)
    if "connection refused" in text or "connection reset" in text or "server disconnected" in text:
        return ("conn", True)
    if "starttls" in text or "ssl" in text or "certificate" in text or "tls" in text:
        return ("tls", False)
    if "too many" in text or "rate limit" in text or "quota" in text or "temporarily" in text:
        return ("rate", True)
    if "recipient" in text or "mailbox" in text or "554" in text or "550" in text:
        return ("rejected", False)
    return ("other", True)


def clean_text(value) -> str:
    if value is None:
        return ""
    s = str(value)
    return "".join(
        ch for ch in s
        if ch != "\x00" and (ch >= " " or ch in "\n\t")
    ).strip()


def decode_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16", "cp1251", "latin-1"):
        try:
            text = raw.decode(enc)
            if "\x00" not in text:
                return text
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace").replace("\x00", "")


class ReportFlow(StatesGroup):
    target = State()
    details = State()
    evidence = State()
    confirm = State()


class AdminPriceFlow(StatesGroup):
    waiting_price = State()


class AdminEmailFlow(StatesGroup):
    waiting_text = State()


def main_menu(is_admin=False):
    rows = [
        [InlineKeyboardButton(text="🛡 Подготовить обращение", callback_data="new_report")],
        [InlineKeyboardButton(text="📂 Мои обращения", callback_data="my_reports"),
         InlineKeyboardButton(text="⭐ Подписка", callback_data="premium")],
        [InlineKeyboardButton(text="👤 Моя подписка", callback_data="my_subscription")],
    ]
    if is_admin:
        rows.append([InlineKeyboardButton(text="⚙️ Панель администратора", callback_data="admin")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def category_menu():
    labels = [
        ("fraud", "💳 Мошенничество"),
        ("impersonation", "👤 Имперсонация"),
        ("spam", "📨 Спам"),
        ("threats", "⚠️ Угрозы"),
        ("privacy", "🔒 Приватность"),
        ("other", "❔ Другое"),
    ]
    rows = [
        [InlineKeyboardButton(text=label, callback_data=f"cat:{key}")]
        for key, label in labels
    ]
    rows.append([InlineKeyboardButton(text="↩️ Главное меню", callback_data="home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Отправить обращение", callback_data="confirm_report")],
        [InlineKeyboardButton(text="✏️ Изменить", callback_data="new_report"),
         InlineKeyboardButton(text="❌ Отменить", callback_data="cancel_report")],
    ])


def admin_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📋 Последние обращения", callback_data="admin_reports")],
        [InlineKeyboardButton(text="💰 Тарифы", callback_data="admin_prices"),
         InlineKeyboardButton(text="📊 Статистика почт", callback_data="admin_email_stats")],
        [InlineKeyboardButton(text="📥 Почты файлом", callback_data="admin_upload_file"),
         InlineKeyboardButton(text="✍️ Почты текстом", callback_data="admin_upload_text")],
        [InlineKeyboardButton(text="📬 Свободные почты", callback_data="admin_free_emails")],
        [InlineKeyboardButton(text="📨 Отчёты об отправке", callback_data="admin_send_log")],
        [InlineKeyboardButton(text="🗑 Очистить базу почт", callback_data="admin_clear_emails")],
        [InlineKeyboardButton(text="↩️ Назад", callback_data="home")],
    ])


def back_to_admin():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="↩️ В админ-панель", callback_data="admin")]
    ])


def escape(value):
    from html import escape as html_escape
    return html_escape(str(value or ""))


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                username TEXT,
                category TEXT NOT NULL,
                target TEXT NOT NULL,
                details TEXT NOT NULL,
                evidence TEXT,
                status TEXT NOT NULL DEFAULT 'Черновик подготовлен',
                created_at TEXT NOT NULL,
                priority INTEGER NOT NULL DEFAULT 0
            )
        """)
        cur = await db.execute("PRAGMA table_info(reports)")
        rcols = {row[1] for row in await cur.fetchall()}
        for col, ddl in (
            ("priority", "INTEGER NOT NULL DEFAULT 0"),
            ("sent_from", "TEXT"),
            ("sent_at", "TEXT"),
            ("send_status", "TEXT NOT NULL DEFAULT 'draft'"),
            ("send_error", "TEXT"),
            ("send_error_code", "TEXT"),
        ):
            if col not in rcols:
                await db.execute(f"ALTER TABLE reports ADD COLUMN {col} {ddl}")

        await db.execute("""
            CREATE TABLE IF NOT EXISTS subscriptions (
                user_id INTEGER PRIMARY KEY,
                expires_at TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS bot_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        for days, price in ((7, 150), (30, 299), (90, 699)):
            await db.execute(
                "INSERT OR IGNORE INTO bot_settings (key, value) VALUES (?, ?)",
                (f"price_{days}", str(price)),
            )
        await db.execute("""
            CREATE TABLE IF NOT EXISTS star_payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                telegram_charge_id TEXT NOT NULL UNIQUE,
                days INTEGER NOT NULL,
                amount INTEGER NOT NULL,
                paid_at TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS emails (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL UNIQUE,
                password TEXT NOT NULL,
                added_by INTEGER,
                added_at TEXT NOT NULL
            )
        """)
        cur = await db.execute("PRAGMA table_info(emails)")
        ecols = {row[1] for row in await cur.fetchall()}
        for col, ddl in (
            ("smtp_host", "TEXT"),
            ("smtp_port", "INTEGER NOT NULL DEFAULT 587"),
            ("use_tls", "INTEGER NOT NULL DEFAULT 1"),
            ("status", "TEXT NOT NULL DEFAULT 'free'"),
            ("last_used_at", "TEXT"),
            ("fail_count", "INTEGER NOT NULL DEFAULT 0"),
            ("last_error", "TEXT"),
            ("last_error_code", "TEXT"),
        ):
            if col not in ecols:
                await db.execute(f"ALTER TABLE emails ADD COLUMN {col} {ddl}")
        await db.commit()


async def get_plan_price(days):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT value FROM bot_settings WHERE key = ?", (f"price_{days}",)
        )
        row = await cur.fetchone()
    if row:
        try:
            return int(row[0])
        except (TypeError, ValueError):
            pass
    return SUBSCRIPTION_PLANS[days]["price"]


async def set_plan_price(days, price):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO bot_settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (f"price_{days}", str(price)),
        )
        await db.commit()


async def subscription_expiry(user_id):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT expires_at FROM subscriptions WHERE user_id = ?", (user_id,)
        )
        row = await cur.fetchone()
    if not row:
        return None
    try:
        expiry = datetime.fromisoformat(row[0])
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        return expiry
    except (TypeError, ValueError):
        return None


async def has_active_subscription(user_id):
    expiry = await subscription_expiry(user_id)
    return bool(expiry and expiry > datetime.now(timezone.utc))


async def save_report(user, data):
    data = {k: clean_text(v) for k, v in data.items()}
    priority = 1 if await has_active_subscription(user.id) else 0
    status = "Приоритетная подготовка" if priority else "Черновик подготовлен"
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
            INSERT INTO reports
            (user_id, username, category, target, details, evidence, status,
             created_at, priority, send_status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft')
        """, (
            user.id,
            clean_text(user.username or ""),
            data["category"],
            data["target"],
            data["details"],
            data.get("evidence", ""),
            status,
            datetime.now(timezone.utc).isoformat(timespec="seconds"),
            priority,
        ))
        await db.commit()
        return cur.lastrowid, priority


async def activate_subscription(user_id, days, charge_id, amount):
    now = datetime.now(timezone.utc)
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT 1 FROM star_payments WHERE telegram_charge_id = ?", (charge_id,)
        )
        if await cur.fetchone():
            cur = await db.execute(
                "SELECT expires_at FROM subscriptions WHERE user_id = ?", (user_id,)
            )
            row = await cur.fetchone()
            return row[0] if row else None, False

        cur = await db.execute(
            "SELECT expires_at FROM subscriptions WHERE user_id = ?", (user_id,)
        )
        row = await cur.fetchone()
        base = now
        if row:
            try:
                old_expiry = datetime.fromisoformat(row[0])
                if old_expiry.tzinfo is None:
                    old_expiry = old_expiry.replace(tzinfo=timezone.utc)
                if old_expiry > now:
                    base = old_expiry
            except (TypeError, ValueError):
                pass
        expiry = base + timedelta(days=days)
        expiry_text = expiry.isoformat(timespec="seconds")
        await db.execute("""
            INSERT INTO subscriptions (user_id, expires_at)
            VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET expires_at = excluded.expires_at
        """, (user_id, expiry_text))
        await db.execute("""
            INSERT INTO star_payments
            (user_id, telegram_charge_id, days, amount, paid_at)
            VALUES (?, ?, ?, ?, ?)
        """, (
            user_id, charge_id, days, amount,
            now.isoformat(timespec="seconds")
        ))
        await db.commit()
    return expiry_text, True


def parse_email_lines(text: str):
    """Формат: email-password  или  email-password-smtp_host[-port]."""
    good, bad = [], []
    for i, raw in enumerate(text.splitlines(), start=1):
        line = clean_text(raw).rstrip(",")
        if not line:
            continue
        if "-" not in line:
            bad.append(f"строка {i}: нет разделителя '-'")
            continue
        parts = line.split("-")
        if len(parts) < 2:
            bad.append(f"строка {i}: мало частей")
            continue
        email = clean_text(parts[0])
        password = clean_text(parts[1])
        host = clean_text(parts[2]) if len(parts) >= 3 and parts[2].strip() else None
        port = None
        if len(parts) >= 4 and parts[3].strip().isdigit():
            port = int(parts[3].strip())
        if not email or not password or not EMAIL_RE.match(email):
            bad.append(f"строка {i}: некорректный email/пароль")
            continue
        h, p, tls = smtp_for_email(email, host, port)
        good.append((email, password, h, p, tls))
    return good, bad


async def add_emails(pairs, added_by):
    added, skipped = 0, 0
    async with aiosqlite.connect(DB_PATH) as db:
        for email, password, host, port, tls in pairs:
            email = clean_text(email)
            password = clean_text(password)
            host = clean_text(host or "")
            if not email or not password:
                skipped += 1
                continue
            try:
                await db.execute(
                    "INSERT INTO emails (email, password, smtp_host, smtp_port, use_tls, added_by, added_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (email, password, host, port, 1 if tls else 0, added_by,
                     datetime.now(timezone.utc).isoformat(timespec="seconds")),
                )
                added += 1
            except aiosqlite.IntegrityError:
                skipped += 1
            except (ValueError, aiosqlite.OperationalError) as e:
                log.warning("skip email %r: %s", email, e)
                skipped += 1
        await db.commit()
    return added, skipped


async def emails_count():
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT COUNT(*) FROM emails")
        return (await cur.fetchone())[0]


async def send_report_email(email_row, report_row):
    email, password, host, port, use_tls = email_row
    rid, category, target, details, evidence = report_row
    tpl = REPORT_TEMPLATES.get(category, REPORT_TEMPLATES["other"])
    msg = EmailMessage()
    msg["From"] = email
    msg["To"] = ABUSE_TO
    msg["Subject"] = tpl["subject"].format(report_id=rid)
    msg.set_content(tpl["body"].format(
        report_id=rid, target=target, details=details,
        evidence=evidence or "Not provided", from_email=email,
    ))
    await aiosmtplib.send(
        msg,
        hostname=host, port=port,
        username=email, password=password,
        start_tls=bool(use_tls) and port != 465,
        use_tls=(port == 465),
        timeout=30,
    )


async def pick_free_email():
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT id, email, password, smtp_host, smtp_port, use_tls "
            "FROM emails WHERE status = 'free' AND fail_count < 3 "
            "ORDER BY fail_count ASC, last_used_at ASC NULLS FIRST LIMIT 1"
        )
        row = await cur.fetchone()
    return row


async def mark_email(email_id, ok, error_code=None, error_text=None):
    async with aiosqlite.connect(DB_PATH) as db:
        if ok:
            await db.execute(
                "UPDATE emails SET status='used', last_used_at=?, last_error=NULL, last_error_code=NULL WHERE id=?",
                (datetime.now(timezone.utc).isoformat(timespec="seconds"), email_id),
            )
        else:
            await db.execute(
                "UPDATE emails SET fail_count = fail_count + 1, last_error=?, last_error_code=?, "
                "status = CASE WHEN fail_count + 1 >= 3 THEN 'failed' ELSE status END "
                "WHERE id=?",
                (error_text, error_code, email_id),
            )
        await db.commit()


async def send_one_report(report_id):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT id, category, target, details, evidence FROM reports WHERE id=?",
            (report_id,),
        )
        report = await cur.fetchone()
    if not report:
        return False, "обращение не найдено", "not_found"
    email_row = await pick_free_email()
    if not email_row:
        return False, "нет свободных почт", "no_email"
    email_id, email, password, host, port, use_tls = email_row
    try:
        await send_report_email((email, password, host, port, use_tls), report)
        ok, err, code = True, None, None
    except Exception as e:
        ok = False
        code, retryable = classify_smtp_error(e)
        err = f"{code}: {e}"
        # если ошибка необратимая (dns/auth/tls), сразу помечаем почту failed
        if not retryable:
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    "UPDATE emails SET status='failed', fail_count = fail_count + 1, "
                    "last_error=?, last_error_code=? WHERE id=?",
                    (err, code, email_id),
                )
                await db.commit()
            email_id = None  # mark_email не вызываем
    if email_id is not None:
        await mark_email(email_id, ok, code, err)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE reports SET sent_from=?, sent_at=?, send_status=?, send_error=?, send_error_code=? WHERE id=?",
            (email if ok else None,
             datetime.now(timezone.utc).isoformat(timespec="seconds") if ok else None,
             "sent" if ok else "failed", err, code, report_id),
        )
        await db.commit()
    return ok, err, code


@dp.message(CommandStart())
async def start(message: Message):
    is_admin = message.from_user.id in ADMIN_IDS
    await message.answer(
        "<b>🛡 TG SECURITY CENTER</b>\n"
        + LINE + "\n"
        "Добро пожаловать в центр подготовки обращений от <b>Defik_pizza</b>.\n\n"
        "Здесь можно подготовить обращение о нарушении правил Telegram "
        "и сразу отправить его на <code>abuse@telegram.org</code> с одной из загруженных почт.\n\n"
        "🔹 Выберите действие ниже.",
        reply_markup=main_menu(is_admin),
    )


@dp.callback_query(F.data == "home")
async def home(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text(
        "<b>🛡 TG SECURITY CENTER</b>\n" + LINE + "\nВыберите действие:",
        reply_markup=main_menu(callback.from_user.id in ADMIN_IDS),
    )
    await callback.answer()


@dp.callback_query(F.data == "new_report")
async def new_report(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text(
        "<b>📝 Новое обращение</b>\n" + LINE + "\nВыберите причину обращения:",
        reply_markup=category_menu(),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("cat:"))
async def choose_category(callback: CallbackQuery, state: FSMContext):
    key = callback.data.split(":", 1)[1]
    if key not in CATEGORIES:
        await callback.answer("Неизвестная категория", show_alert=True)
        return
    await state.update_data(category=key)
    await state.set_state(ReportFlow.target)
    await callback.message.edit_text(
        f"<b>📝 Шаг 1 из 3</b>\n{LINE}\n"
        f"<b>Категория:</b> {CATEGORIES[key]}\n\n"
        "Отправьте @username, ссылку на профиль/канал или краткое обозначение объекта.\n\n"
        "<i>Не присылайте пароли, коды входа или чужие личные данные.</i>"
    )
    await callback.answer()


@dp.message(ReportFlow.target)
async def get_target(message: Message, state: FSMContext):
    target = clean_text(message.text or "")
    if not target or len(target) > 300:
        await message.answer("Укажите цель обращения текстом (до 300 символов).")
        return
    await state.update_data(target=target)
    await state.set_state(ReportFlow.details)
    await message.answer(
        "<b>📝 Шаг 2 из 3</b>\n" + LINE + "\n"
        "Опишите, что произошло. Только проверяемые факты и почему это нарушение."
    )


@dp.message(ReportFlow.details)
async def get_details(message: Message, state: FSMContext):
    details = clean_text(message.text or "")
    if len(details) < 10 or len(details) > 3000:
        await message.answer("Описание должно содержать от 10 до 3000 символов.")
        return
    await state.update_data(details=details)
    await state.set_state(ReportFlow.evidence)
    await message.answer(
        "<b>📝 Шаг 3 из 3</b>\n" + LINE + "\n"
        "Укажите ссылки на доказательства (до 1000 символов).\n"
        "Если доказательств нет — отправьте «Нет»."
    )


@dp.message(ReportFlow.evidence)
async def get_evidence(message: Message, state: FSMContext):
    evidence = clean_text(message.text or "")
    if len(evidence) > 1000:
        await message.answer("Слишком длинный текст. Максимум 1000 символов.")
        return
    if evidence.lower() in {"нет", "no", "-", "нету"}:
        evidence = ""
    await state.update_data(evidence=evidence)
    data = await state.get_data()
    preview = (
        "<b>🧾 Проверьте данные обращения</b>\n" + LINE + "\n"
        f"<b>Категория:</b> {CATEGORIES[data['category']]}\n"
        f"<b>Объект:</b> {escape(data['target'])}\n"
        f"<b>Описание:</b>\n{escape(data['details'])}\n"
        f"<b>Доказательства:</b> {escape(data.get('evidence') or 'Не указаны')}\n\n"
        "<i>После подтверждения обращение будет сразу отправлено на "
        "abuse@telegram.org с одной из свободных почт.</i>"
    )
    await state.set_state(ReportFlow.confirm)
    await message.answer(preview, reply_markup=confirm_menu())


@dp.callback_query(F.data == "confirm_report", ReportFlow.confirm)
async def confirm_report(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    report_id, priority = await save_report(callback.from_user, data)
    await state.clear()
    await callback.message.edit_text(
        "<b>📤 Отправляю обращение...</b>\n" + LINE + "\n"
        f"Черновик №{report_id} сохранён. Ищу свободную почту и отправляю на "
        "<code>abuse@telegram.org</code>."
    )
    ok, err, code = await send_one_report(report_id)
    if ok:
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute(
                "SELECT sent_from FROM reports WHERE id=?", (report_id,)
            )
            row = await cur.fetchone()
            sent_from = row[0] if row else "—"
        text = (
            "<b>✅ Обращение отправлено</b>\n" + LINE + "\n"
            f"<b>№:</b> {report_id}\n"
            f"<b>Категория:</b> {CATEGORIES[data['category']]}\n"
            f"<b>Получатель:</b> <code>{ABUSE_TO}</code>\n"
            f"<b>Почта:</b> <code>{escape(sent_from)}</code>\n\n"
            "<i>SMTP принял письмо. Telegram не даёт API-подтверждения обработки.</i>"
        )
    else:
        text = (
            "<b>⚠️ Обращение сохранено, но не отправлено</b>\n" + LINE + "\n"
            f"<b>№:</b> {report_id}\n"
            f"<b>Код ошибки:</b> <code>{escape(code or 'other')}</code>\n"
            f"<b>Причина:</b> <code>{escape(err or 'неизвестно')}</code>\n\n"
            "Проверьте почты в админ-панели или попробуйте позже."
        )
    await callback.message.edit_text(
        text,
        reply_markup=main_menu(callback.from_user.id in ADMIN_IDS),
    )
    await callback.answer("Готово")


@dp.callback_query(F.data == "cancel_report")
async def cancel_report(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.edit_text(
        "❌ Создание обращения отменено.",
        reply_markup=main_menu(callback.from_user.id in ADMIN_IDS),
    )
    await callback.answer()


@dp.callback_query(F.data == "premium")
async def premium_menu(callback: CallbackQuery):
    prices = {days: await get_plan_price(days) for days in SUBSCRIPTION_PLANS}
    rows = [
        [InlineKeyboardButton(
            text=f"⭐ {SUBSCRIPTION_PLANS[days]['title']} — {prices[days]} ⭐",
            callback_data=f"buy_sub:{days}"
        )]
        for days in (7, 30, 90)
    ]
    rows.extend([
        [InlineKeyboardButton(text="👤 Моя подписка", callback_data="my_subscription")],
        [InlineKeyboardButton(text="↩️ Главное меню", callback_data="home")],
    ])
    await callback.message.edit_text(
        "<b>⭐ Приоритетная подписка</b>\n" + LINE + "\n"
        "Подписка даёт отметку приоритетной подготовки обращений. "
        "Она не увеличивает число жалоб и не гарантирует решение Telegram.\n\n"
        "<b>Тарифы:</b>\n"
        f"🔹 7 дней — {prices[7]} ⭐\n"
        f"🔹 30 дней — {prices[30]} ⭐\n"
        f"🔹 90 дней — {prices[90]} ⭐\n\n"
        "Оплата проходит внутри Telegram Stars.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("buy_sub:"))
async def buy_subscription(callback: CallbackQuery, bot: Bot):
    try:
        days = int(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Некорректный тариф", show_alert=True)
        return
    plan = SUBSCRIPTION_PLANS.get(days)
    if not plan:
        await callback.answer("Тариф не найден", show_alert=True)
        return
    price = await get_plan_price(days)
    await callback.answer()
    await bot.send_invoice(
        chat_id=callback.from_user.id,
        title=f"Подписка TG SECURITY CENTER — {plan['title']}",
        description="Приоритетная подготовка обращений на выбранный срок.",
        payload=f"security_sub:{days}:{callback.from_user.id}:{price}",
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=plan["title"], amount=price)],
    )


@dp.pre_checkout_query()
async def process_pre_checkout(pre_checkout_query: PreCheckoutQuery):
    parts = (pre_checkout_query.invoice_payload or "").split(":")
    valid = False
    if len(parts) in (3, 4) and parts[0] == "security_sub":
        try:
            days, user_id = int(parts[1]), int(parts[2])
            plan = SUBSCRIPTION_PLANS.get(days)
            invoice_price = int(parts[3]) if len(parts) == 4 else (plan["price"] if plan else None)
            valid = (
                plan is not None
                and invoice_price is not None
                and 1 <= invoice_price <= 100000
                and user_id == pre_checkout_query.from_user.id
                and pre_checkout_query.currency == "XTR"
                and pre_checkout_query.total_amount == invoice_price
            )
        except (ValueError, TypeError):
            valid = False
    await pre_checkout_query.answer(
        ok=valid,
        error_message=None if valid else "Платёж не прошёл проверку. Попробуйте снова.",
    )


@dp.message(F.successful_payment)
async def successful_subscription_payment(message: Message):
    payment = message.successful_payment
    parts = (payment.invoice_payload or "").split(":")
    if len(parts) not in (3, 4) or parts[0] != "security_sub":
        await message.answer("Платёж получен, но тариф не распознан. Напишите в поддержку.")
        return
    try:
        days, payload_user_id = int(parts[1]), int(parts[2])
        invoice_price = int(parts[3]) if len(parts) == 4 else SUBSCRIPTION_PLANS.get(days, {}).get("price")
    except (ValueError, TypeError):
        await message.answer("Не удалось определить тариф платежа. Обратитесь в поддержку.")
        return
    plan = SUBSCRIPTION_PLANS.get(days)
    if (
        not plan or invoice_price is None or payload_user_id != message.from_user.id
        or payment.currency != "XTR" or payment.total_amount != invoice_price
    ):
        await message.answer("Платёж получен, но данные не совпали. Обратитесь в поддержку.")
        return
    expiry_text, activated = await activate_subscription(
        message.from_user.id, days,
        payment.telegram_payment_charge_id, payment.total_amount,
    )
    if not expiry_text:
        await message.answer("Не удалось проверить подписку. Обратитесь в поддержку.")
        return
    expiry = datetime.fromisoformat(expiry_text)
    expiry_display = expiry.astimezone(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
    if activated:
        await message.answer(
            "<b>✅ Подписка активирована!</b>\n" + LINE + "\n"
            f"<b>Срок:</b> {days} дней\n"
            f"<b>Действует до:</b> {expiry_display}\n\n"
            "Новые обращения будут отмечаться как приоритетные.",
            reply_markup=main_menu(message.from_user.id in ADMIN_IDS),
        )
    else:
        await message.answer(
            "Этот платёж уже был обработан.\n"
            f"Подписка действует до: <b>{expiry_display}</b>."
        )


@dp.callback_query(F.data == "my_subscription")
async def my_subscription(callback: CallbackQuery):
    expiry = await subscription_expiry(callback.from_user.id)
    now = datetime.now(timezone.utc)
    if expiry and expiry > now:
        status = (
            "<b>⭐ Подписка активна</b>\n"
            f"<b>Действует до:</b> {expiry.astimezone(timezone.utc).strftime('%d.%m.%Y %H:%M UTC')}"
        )
    else:
        status = "<b>Подписка не активна</b>\nВы можете выбрать тариф и оплатить его Stars."
    await callback.message.edit_text(
        "<b>👤 Моя подписка</b>\n" + LINE + "\n" + status,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⭐ Выбрать тариф", callback_data="premium")],
            [InlineKeyboardButton(text="↩️ Главное меню", callback_data="home")],
        ]),
    )
    await callback.answer()


@dp.callback_query(F.data == "my_reports")
async def my_reports(callback: CallbackQuery):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
            SELECT id, category, target, status, created_at, send_status, sent_from
            FROM reports WHERE user_id = ? ORDER BY id DESC LIMIT 10
        """, (callback.from_user.id,))
        rows = await cur.fetchall()

    if not rows:
        text = "<b>📂 Мои обращения</b>\n" + LINE + "\nПока нет сохранённых обращений."
    else:
        lines = ["<b>📂 Мои обращения</b>\n" + LINE]
        for rid, cat, target, status, created, send_status, sent_from in rows:
            icon = "✅" if send_status == "sent" else ("⚠️" if send_status == "failed" else "📝")
            lines.append(
                f"{icon} <b>№{rid}</b> · {CATEGORY_SHORT.get(cat, cat)}\n"
                f"   Объект: {escape(target)}\n"
                f"   Отправка: {escape(send_status)}"
                + (f" · {escape(sent_from)}" if sent_from else "")
            )
        text = "\n\n".join(lines)

    await callback.message.edit_text(
        text,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="↩️ Назад", callback_data="home")]
        ]),
    )
    await callback.answer()


@dp.callback_query(F.data == "admin")
async def admin_panel(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён", show_alert=True)
        return
    await state.clear()
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT COUNT(*) FROM reports")
        total = (await cur.fetchone())[0]
        cur = await db.execute("SELECT COUNT(*) FROM reports WHERE send_status='sent'")
        sent = (await cur.fetchone())[0]
        cur = await db.execute("SELECT COUNT(*) FROM reports WHERE send_status='failed'")
        failed = (await cur.fetchone())[0]
        cur = await db.execute("SELECT COUNT(*) FROM emails")
        emails_total = (await cur.fetchone())[0]
        cur = await db.execute("SELECT COUNT(*) FROM emails WHERE status='free'")
        free_total = (await cur.fetchone())[0]
        cur = await db.execute("SELECT COUNT(*) FROM emails WHERE status='failed'")
        failed_emails = (await cur.fetchone())[0]

    await callback.message.edit_text(
        "<b>⚙️ Панель администратора</b>\n" + LINE + "\n"
        f"📋 Обращений: <b>{total}</b>\n"
        f"✅ Отправлено: <b>{sent}</b>\n"
        f"⚠️ Ошибок: <b>{failed}</b>\n\n"
        f"📬 Почты: <b>{emails_total}</b> · свободных: <b>{free_total}</b> · failed: <b>{failed_emails}</b>",
        reply_markup=admin_menu(),
    )
    await callback.answer()


@dp.callback_query(F.data == "admin_prices")
async def admin_prices(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён", show_alert=True)
        return
    prices = {days: await get_plan_price(days) for days in SUBSCRIPTION_PLANS}
    await callback.message.edit_text(
        "<b>💰 Управление тарифами</b>\n" + LINE + "\n"
        f"🔹 7 дней: <b>{prices[7]} ⭐</b>\n"
        f"🔹 30 дней: <b>{prices[30]} ⭐</b>\n"
        f"🔹 90 дней: <b>{prices[90]} ⭐</b>\n\n"
        "Выберите тариф:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Изменить 7 дней", callback_data="price_edit:7")],
            [InlineKeyboardButton(text="Изменить 30 дней", callback_data="price_edit:30")],
            [InlineKeyboardButton(text="Изменить 90 дней", callback_data="price_edit:90")],
            [InlineKeyboardButton(text="↩️ В админ-панель", callback_data="admin")],
        ]),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("price_edit:"))
async def admin_price_edit(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён", show_alert=True)
        return
    try:
        days = int(callback.data.split(":", 1)[1])
    except (ValueError, IndexError):
        await callback.answer("Некорректный тариф", show_alert=True)
        return
    if days not in SUBSCRIPTION_PLANS:
        await callback.answer("Тариф не найден", show_alert=True)
        return
    await state.clear()
    await state.update_data(price_days=days)
    await state.set_state(AdminPriceFlow.waiting_price)
    current = await get_plan_price(days)
    await callback.message.edit_text(
        f"<b>💰 Изменение тарифа: {SUBSCRIPTION_PLANS[days]['title']}</b>\n" + LINE + "\n"
        f"Текущая цена: <b>{current} ⭐</b>\n\n"
        "Отправьте новую цену целым числом (1–100000).\n"
        "Для отмены — /cancel."
    )
    await callback.answer()


@dp.message(AdminPriceFlow.waiting_price)
async def admin_price_save(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await state.clear()
        await message.answer("Доступ запрещён.")
        return
    raw = clean_text(message.text or "")
    if not raw.isdigit() or not (1 <= int(raw) <= 100000):
        await message.answer("Введите целое число от 1 до 100000. Для отмены — /cancel.")
        return
    data = await state.get_data()
    days = data.get("price_days")
    if days not in SUBSCRIPTION_PLANS:
        await state.clear()
        await message.answer("Не удалось определить тариф. Откройте админ-панель заново.")
        return
    price = int(raw)
    await set_plan_price(days, price)
    await state.clear()
    await message.answer(
        f"✅ Цена тарифа «{SUBSCRIPTION_PLANS[days]['title']}» изменена на <b>{price} ⭐</b>.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="💰 Управление тарифами", callback_data="admin_prices")],
            [InlineKeyboardButton(text="⚙️ Админ-панель", callback_data="admin")],
        ]),
    )


@dp.callback_query(F.data == "admin_reports")
async def admin_reports(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён", show_alert=True)
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
            SELECT id, user_id, category, target, created_at, send_status, send_error_code
            FROM reports ORDER BY id DESC LIMIT 15
        """)
        rows = await cur.fetchall()

    if not rows:
        body = "Пока нет обращений."
    else:
        body = "\n\n".join(
            f"<b>№{r[0]}</b> · user {r[1]} · {escape(r[5])}"
            + (f" · <code>{escape(r[6])}</code>" if r[6] else "")
            + f"\n{CATEGORY_SHORT.get(r[2], r[2])} → {escape(r[3])}\n<i>{escape(r[4])}</i>"
            for r in rows
        )
    await callback.message.edit_text(
        "<b>📋 Последние обращения</b>\n" + LINE + "\n" + body,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="↩️ В админ-панель", callback_data="admin")],
            [InlineKeyboardButton(text="🏠 Главное меню", callback_data="home")],
        ]),
    )
    await callback.answer()


@dp.callback_query(F.data == "admin_upload_file")
async def admin_upload_file(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён", show_alert=True)
        return
    await state.clear()
    await callback.message.edit_text(
        "<b>📥 Загрузка почт файлом</b>\n" + LINE + "\n"
        "Отправьте <code>.txt</code> файл. Формат строк: <code>email-password</code>.\n"
        "Для кастомных доменов: <code>email-password-smtp_host-port</code>.\n\n"
        "⚠️ Файл до 20 МБ (лимит Telegram Bot API).\n"
        "Для отмены — /cancel.",
        reply_markup=back_to_admin(),
    )
    await callback.answer()


@dp.message(F.document)
async def handle_document(message: Message, bot: Bot):
    if message.from_user.id not in ADMIN_IDS:
        return
    doc = message.document
    if not doc.file_name.lower().endswith(".txt"):
        await message.answer("Нужен .txt файл.")
        return
    if doc.file_size and doc.file_size > 20 * 1024 * 1024:
        await message.answer(
            "❌ Файл больше 20 МБ — Telegram Bot API не даёт скачать такой файл.\n"
            "Разбей его на части или загрузи почты текстом.",
            reply_markup=back_to_admin(),
        )
        return
    try:
        file = await bot.get_file(doc.file_id)
        buf = io.BytesIO()
        await bot.download_file(file.file_path, buf)
    except Exception as e:
        await message.answer(
            f"❌ Не удалось скачать файл: <code>{escape(e)}</code>",
            reply_markup=back_to_admin(),
        )
        return
    text = decode_bytes(buf.getvalue())
    good, bad = parse_email_lines(text)
    if not good:
        await message.answer(
            f"❌ Валидных строк не найдено.\nПроблемных: {len(bad)}",
            reply_markup=back_to_admin(),
        )
        return
    added, skipped = await add_emails(good, message.from_user.id)
    total = await emails_count()
    await message.answer(
        "<b>✅ Файл обработан</b>\n" + LINE + "\n"
        f"➕ Добавлено: <b>{added}</b>\n"
        f"🔁 Дубликатов: <b>{skipped}</b>\n"
        f"⚠️ Проблемных строк: <b>{len(bad)}</b>\n"
        f"📬 Всего в базе: <b>{total}</b>",
        reply_markup=back_to_admin(),
    )


@dp.callback_query(F.data == "admin_upload_text")
async def admin_upload_text(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён", show_alert=True)
        return
    await state.clear()
    await state.set_state(AdminEmailFlow.waiting_text)
    await callback.message.edit_text(
        "<b>✍️ Загрузка почт текстом</b>\n" + LINE + "\n"
        "Отправьте строки <code>email-password</code> (можно несколько).\n\n"
        "Для отмены — /cancel.",
        reply_markup=back_to_admin(),
    )
    await callback.answer()


@dp.message(AdminEmailFlow.waiting_text)
async def handle_text_emails(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await state.clear()
        return
    text = clean_text(message.text or "")
    good, bad = parse_email_lines(text)
    if not good:
        await message.answer(
            f"❌ Валидных строк не найдено.\nПроблемных: {len(bad)}",
            reply_markup=back_to_admin(),
        )
        return
    added, skipped = await add_emails(good, message.from_user.id)
    total = await emails_count()
    await state.clear()
    await message.answer(
        "<b>✅ Текст обработан</b>\n" + LINE + "\n"
        f"➕ Добавлено: <b>{added}</b>\n"
        f"🔁 Дубликатов: <b>{skipped}</b>\n"
        f"⚠️ Проблемных строк: <b>{len(bad)}</b>\n"
        f"📬 Всего в базе: <b>{total}</b>",
        reply_markup=back_to_admin(),
    )


@dp.callback_query(F.data == "admin_email_stats")
async def admin_email_stats(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён", show_alert=True)
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT COUNT(*) FROM emails")
        total = (await cur.fetchone())[0]
        cur = await db.execute(
            "SELECT COUNT(DISTINCT lower(substr(email, instr(email,'@')+1))) FROM emails"
        )
        domains = (await cur.fetchone())[0]
        cur = await db.execute(
            "SELECT lower(substr(email, instr(email,'@')+1)) d, COUNT(*) c "
            "FROM emails GROUP BY d ORDER BY c DESC LIMIT 10"
        )
        top = await cur.fetchall()
        cur = await db.execute("SELECT status, COUNT(*) FROM emails GROUP BY status")
        statuses = await cur.fetchall()
        cur = await db.execute(
            "SELECT last_error_code, COUNT(*) FROM emails WHERE last_error_code IS NOT NULL GROUP BY last_error_code"
        )
        errcodes = await cur.fetchall()
    top_text = "\n".join(f"• {escape(d)} — {c}" for d, c in top) or "—"
    stat_text = " · ".join(f"{escape(s)}: {c}" for s, c in statuses) or "—"
    err_text = " · ".join(f"{escape(c or 'other')}: {n}" for c, n in errcodes) or "—"
    await callback.message.edit_text(
        "<b>📊 Статистика почт</b>\n" + LINE + "\n"
        f"📬 Всего: <b>{total}</b>\n"
        f"🌐 Доменов: <b>{domains}</b>\n"
        f"📌 Статусы: {stat_text}\n"
        f"❗ Ошибки: {err_text}\n\n"
        "<b>Топ доменов:</b>\n" + top_text,
        reply_markup=back_to_admin(),
    )
    await callback.answer()


@dp.callback_query(F.data == "admin_free_emails")
async def admin_free_emails(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён", show_alert=True)
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT email, status, fail_count, last_used_at, last_error_code "
            "FROM emails ORDER BY status, last_used_at NULLS FIRST LIMIT 30"
        )
        rows = await cur.fetchall()
    body = "\n".join(
        f"• {escape(e)} — <b>{escape(s)}</b> · fail={f}"
        + (f" · {escape(c)}" if c else "")
        + f" · {escape(t or '—')}"
        for e, s, f, t, c in rows
    ) or "—"
    await callback.message.edit_text(
        "<b>📬 Почты (до 30)</b>\n" + LINE + "\n" + body,
        reply_markup=back_to_admin(),
    )
    await callback.answer()


@dp.callback_query(F.data == "admin_send_log")
async def admin_send_log(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён", show_alert=True)
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT id, send_status, sent_from, sent_at, send_error, send_error_code "
            "FROM reports WHERE send_status != 'draft' ORDER BY id DESC LIMIT 30"
        )
        rows = await cur.fetchall()
    body = "\n\n".join(
        f"<b>№{r[0]}</b> · {escape(r[1])}"
        + (f" · <code>{escape(r[5])}</code>" if r[5] else "")
        + f"\n   почта: {escape(r[2] or '—')}"
        + f"\n   время: {escape(r[3] or '—')}"
        + f"\n   ошибка: {escape(r[4] or '—')}"
        for r in rows
    ) or "Пока нет отправок."
    await callback.message.edit_text(
        "<b>📨 Отчёты об отправке</b>\n" + LINE + "\n" + body,
        reply_markup=back_to_admin(),
    )
    await callback.answer()


@dp.callback_query(F.data == "admin_clear_emails")
async def admin_clear_emails(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён", show_alert=True)
        return
    await callback.message.edit_text(
        "⚠️ <b>Очистить всю базу почт?</b>\n" + LINE + "\nЭто действие необратимо.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🗑 Да, очистить", callback_data="admin_clear_emails_confirm")],
            [InlineKeyboardButton(text="↩️ Отмена", callback_data="admin")],
        ]),
    )
    await callback.answer()


@dp.callback_query(F.data == "admin_clear_emails_confirm")
async def admin_clear_emails_confirm(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён", show_alert=True)
        return
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM emails")
        await db.commit()
    await callback.message.edit_text(
        "🗑 База почт очищена.",
        reply_markup=back_to_admin(),
    )
    await callback.answer("Готово")


@dp.message(Command("cancel"))
async def cancel_command(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "Текущий сценарий отменён.",
        reply_markup=main_menu(message.from_user.id in ADMIN_IDS),
    )


@dp.message(Command("admin"))
async def admin_command(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await message.answer("Доступ запрещён.")
        return
    await state.clear()
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT COUNT(*) FROM reports")
        total = (await cur.fetchone())[0]
        cur = await db.execute("SELECT COUNT(*) FROM emails")
        emails_total = (await cur.fetchone())[0]
        cur = await db.execute("SELECT COUNT(*) FROM emails WHERE status='free'")
        free_total = (await cur.fetchone())[0]
        cur = await db.execute("SELECT COUNT(*) FROM emails WHERE status='failed'")
        failed_emails = (await cur.fetchone())[0]
    await message.answer(
        f"<b>⚙️ Админ-панель</b>\n" + LINE + "\n"
        f"📋 Обращений: {total}\n"
        f"📬 Почты: {emails_total} (свободных: {free_total}, failed: {failed_emails})",
        reply_markup=admin_menu(),
    )


@dp.message()
async def fallback(message: Message):
    await message.answer(
        "Используйте кнопки меню или команду /start.\n"
        "Для отмены текущего действия: /cancel"
    )


async def main():
    await init_db()
    bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    log.info("TG SECURITY CENTER запущен")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
