import asyncio
import csv
import io
import logging
import os
import re
from datetime import datetime, timezone, timedelta

import aiosqlite
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message, CallbackQuery, PreCheckoutQuery, LabeledPrice,
    InlineKeyboardMarkup, InlineKeyboardButton, BufferedInputFile,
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
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
log = logging.getLogger("email_bot")

dp = Dispatcher()

SUBSCRIPTION_PLANS = {
    7: {"price": 150, "title": "7 дней"},
    30: {"price": 299, "title": "30 дней"},
    90: {"price": 699, "title": "90 дней"},
}

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PAGE_SIZE = 10


class AdminFlow(StatesGroup):
    waiting_price = State()
    waiting_text_emails = State()


# ---------- Меню ----------

def main_menu(is_admin=False, has_access=False):
    rows = []
    if has_access:
        rows.append([InlineKeyboardButton(text="📊 Статистика базы", callback_data="stats")])
        rows.append([InlineKeyboardButton(text="📂 Список почт", callback_data="list:0")])
        rows.append([InlineKeyboardButton(text="🔎 Поиск", callback_data="search")])
    rows.append([InlineKeyboardButton(text="⭐ Подписка", callback_data="premium")])
    rows.append([InlineKeyboardButton(text="👤 Моя подписка", callback_data="my_subscription")])
    if is_admin:
        rows.append([InlineKeyboardButton(text="⚙️ Админ-панель", callback_data="admin")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💰 Управление тарифами", callback_data="admin_prices")],
        [InlineKeyboardButton(text="📥 Загрузить почты файлом", callback_data="admin_upload_file")],
        [InlineKeyboardButton(text="✍️ Загрузить почты текстом", callback_data="admin_upload_text")],
        [InlineKeyboardButton(text="📊 Статистика почт", callback_data="admin_stats")],
        [InlineKeyboardButton(text="🗑 Очистить базу почт", callback_data="admin_clear")],
        [InlineKeyboardButton(text="↩️ Назад", callback_data="home")],
    ])


def back_to_admin():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="↩️ В админ-панель", callback_data="admin")]
    ])


def back_to_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🏠 Главное меню", callback_data="home")]
    ])


def list_menu(page, total):
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="⬅️", callback_data=f"list:{page-1}"))
    if page < pages - 1:
        nav.append(InlineKeyboardButton(text="➡️", callback_data=f"list:{page+1}"))
    rows = []
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="🏠 Меню", callback_data="home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def escape(value):
    from html import escape as html_escape
    return html_escape(str(value or ""))


# ---------- БД ----------

async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS emails (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL UNIQUE,
                password TEXT NOT NULL,
                added_by INTEGER,
                added_at TEXT NOT NULL
            )
        """)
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
        """, (user_id, charge_id, days, amount, now.isoformat(timespec="seconds")))
        await db.commit()
    return expiry_text, True


# ---------- Парсинг почт ----------

def parse_lines(text: str):
    """Возвращает (валидные, проблемные). Каждая валидная = (email, password)."""
    good, bad = [], []
    for i, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        if line.endswith(","):
            line = line[:-1].strip()
        if ":" not in line:
            bad.append(f"строка {i}: нет ':'")
            continue
        email, _, password = line.partition(":")
        email, password = email.strip(), password.strip()
        if not email or not password or not EMAIL_RE.match(email):
            bad.append(f"строка {i}: некорректный email")
            continue
        good.append((email, password))
    return good, bad


async def add_emails(pairs, added_by):
    added, skipped = 0, 0
    async with aiosqlite.connect(DB_PATH) as db:
        for email, password in pairs:
            try:
                await db.execute(
                    "INSERT INTO emails (email, password, added_by, added_at) "
                    "VALUES (?, ?, ?, ?)",
                    (email, password, added_by,
                     datetime.now(timezone.utc).isoformat(timespec="seconds")),
                )
                added += 1
            except aiosqlite.IntegrityError:
                skipped += 1
        await db.commit()
    return added, skipped


async def emails_count():
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT COUNT(*) FROM emails")
        return (await cur.fetchone())[0]


async def fetch_emails(offset=0, limit=PAGE_SIZE, query=None):
    async with aiosqlite.connect(DB_PATH) as db:
        if query:
            like = f"%{query.lower()}%"
            cur = await db.execute(
                "SELECT email, password FROM emails "
                "WHERE lower(email) LIKE ? ORDER BY id LIMIT ? OFFSET ?",
                (like, limit, offset),
            )
        else:
            cur = await db.execute(
                "SELECT email, password FROM emails ORDER BY id LIMIT ? OFFSET ?",
                (limit, offset),
            )
        return await cur.fetchall()


async def search_count(query):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT COUNT(*) FROM emails WHERE lower(email) LIKE ?",
            (f"%{query.lower()}%",),
        )
        return (await cur.fetchone())[0]


# ---------- Доступ ----------

async def user_has_access(user_id):
    if user_id in ADMIN_IDS:
        return True
    return await has_active_subscription(user_id)


# ---------- Хендлеры: старт ----------

@dp.message(CommandStart())
async def start(message: Message):
    is_admin = message.from_user.id in ADMIN_IDS
    access = await user_has_access(message.from_user.id)
    total = await emails_count()
    await message.answer(
        "<b>📧 Email Manager Bot</b>\n\n"
        f"Записей в базе: <b>{total}</b>\n\n"
        "Выберите действие:",
        reply_markup=main_menu(is_admin, access),
    )


@dp.callback_query(F.data == "home")
async def home(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    is_admin = callback.from_user.id in ADMIN_IDS
    access = await user_has_access(callback.from_user.id)
    await callback.message.edit_text(
        "<b>📧 Email Manager Bot</b>\n\nВыберите действие:",
        reply_markup=main_menu(is_admin, access),
    )
    await callback.answer()


# ---------- Просмотр базы (только с доступом) ----------

@dp.callback_query(F.data == "stats")
async def stats(callback: CallbackQuery):
    if not await user_has_access(callback.from_user.id):
        await callback.answer("Нужна подписка", show_alert=True)
        return
    total = await emails_count()
    await callback.message.edit_text(
        f"<b>📊 Статистика</b>\n\nВсего записей: <b>{total}</b>",
        reply_markup=back_to_menu(),
    )
    await callback.answer()


@dp.callback_query(F.data.startswith("list:"))
async def list_page(callback: CallbackQuery):
    if not await user_has_access(callback.from_user.id):
        await callback.answer("Нужна подписка", show_alert=True)
        return
    try:
        page = int(callback.data.split(":", 1)[1])
    except ValueError:
        page = 0
    total = await emails_count()
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    rows = await fetch_emails(offset=page * PAGE_SIZE, limit=PAGE_SIZE)
    if not rows:
        await callback.answer("Пусто", show_alert=True)
        return
    lines = [f"<b>📂 Список</b> (стр. {page+1}/{pages}, всего {total})\n"]
    for email, password in rows:
        lines.append(f"<code>{escape(email)}</code> — <code>{escape(password)}</code>")
    await callback.message.edit_text("\n".join(lines), reply_markup=list_menu(page, total))
    await callback.answer()


@dp.callback_query(F.data == "search")
async def search_prompt(callback: CallbackQuery, state: FSMContext):
    if not await user_has_access(callback.from_user.id):
        await callback.answer("Нужна подписка", show_alert=True)
        return
    await state.set_state(AdminFlow.waiting_text_emails)  # переиспользуем как «поиск»
    await state.update_data(search_mode=True)
    await callback.message.edit_text(
        "<b>🔎 Поиск</b>\n\nОтправьте часть email или домен.",
        reply_markup=back_to_menu(),
    )
    await callback.answer()


# ---------- Подписка ----------

@dp.callback_query(F.data == "premium")
async def premium_menu(callback: CallbackQuery):
    prices = {d: await get_plan_price(d) for d in SUBSCRIPTION_PLANS}
    rows = [
        [InlineKeyboardButton(
            text=f"{SUBSCRIPTION_PLANS[d]['title']} — {prices[d]} ⭐",
            callback_data=f"buy_sub:{d}",
        )]
        for d in (7, 30, 90)
    ]
    rows.append([InlineKeyboardButton(text="👤 Моя подписка", callback_data="my_subscription")])
    rows.append([InlineKeyboardButton(text="↩️ Главное меню", callback_data="home")])
    await callback.message.edit_text(
        "<b>⭐ Подписка</b>\n\n"
        "Подписка открывает доступ к базе почт: просмотр, поиск, экспорт.\n\n"
        "<b>Тарифы:</b>\n"
        f"• 7 дней — {prices[7]} ⭐\n"
        f"• 30 дней — {prices[30]} ⭐\n"
        f"• 90 дней — {prices[90]} ⭐\n\n"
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
        title=f"Подписка Email Manager — {plan['title']}",
        description="Доступ к базе почт на выбранный срок.",
        payload=f"security_sub:{days}:{callback.from_user.id}:{price}",
        provider_token="",
        currency="XTR",
        prices=[LabeledPrice(label=plan["title"], amount=price)],
    )


@dp.pre_checkout_query()
async def process_pre_checkout(q: PreCheckoutQuery):
    parts = (q.invoice_payload or "").split(":")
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
                and user_id == q.from_user.id
                and q.currency == "XTR"
                and q.total_amount == invoice_price
            )
        except (ValueError, TypeError):
            valid = False
    await q.answer(
        ok=valid,
        error_message=None if valid else "Платёж не прошёл проверку.",
    )


@dp.message(F.successful_payment)
async def successful_payment(message: Message):
    payment = message.successful_payment
    parts = (payment.invoice_payload or "").split(":")
    if len(parts) not in (3, 4) or parts[0] != "security_sub":
        await message.answer("Платёж получен, но тариф не распознан.")
        return
    try:
        days, payload_user_id = int(parts[1]), int(parts[2])
        invoice_price = int(parts[3]) if len(parts) == 4 else SUBSCRIPTION_PLANS.get(days, {}).get("price")
    except (ValueError, TypeError):
        await message.answer("Не удалось определить тариф платежа.")
        return
    plan = SUBSCRIPTION_PLANS.get(days)
    if (
        not plan or invoice_price is None or payload_user_id != message.from_user.id
        or payment.currency != "XTR" or payment.total_amount != invoice_price
    ):
        await message.answer("Платёж получен, но данные не совпали.")
        return
    expiry_text, activated = await activate_subscription(
        message.from_user.id, days,
        payment.telegram_payment_charge_id, payment.total_amount,
    )
    if not expiry_text:
        await message.answer("Не удалось проверить подписку.")
        return
    expiry = datetime.fromisoformat(expiry_text)
    display = expiry.astimezone(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")
    if activated:
        await message.answer(
            "✅ <b>Подписка активирована!</b>\n\n"
            f"Срок: <b>{days} дней</b>\n"
            f"Действует до: <b>{display}</b>",
            reply_markup=main_menu(
                message.from_user.id in ADMIN_IDS, True
            ),
        )
    else:
        await message.answer(
            "Этот платёж уже был обработан.\n"
            f"Подписка действует до: <b>{display}</b>."
        )


@dp.callback_query(F.data == "my_subscription")
async def my_subscription(callback: CallbackQuery):
    expiry = await subscription_expiry(callback.from_user.id)
    now = datetime.now(timezone.utc)
    if expiry and expiry > now:
        status = (
            "<b>⭐ Подписка активна</b>\n"
            f"Действует до: <b>{expiry.astimezone(timezone.utc).strftime('%d.%m.%Y %H:%M UTC')}</b>"
        )
    else:
        status = "<b>Подписка не активна</b>"
    await callback.message.edit_text(
        "👤 <b>Моя подписка</b>\n\n" + status,
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⭐ Выбрать тариф", callback_data="premium")],
            [InlineKeyboardButton(text="↩️ Главное меню", callback_data="home")],
        ]),
    )
    await callback.answer()


# ---------- Админ-панель ----------

@dp.callback_query(F.data == "admin")
async def admin_panel(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён", show_alert=True)
        return
    await state.clear()
    total = await emails_count()
    await callback.message.edit_text(
        "<b>⚙️ Админ-панель</b>\n\n"
        f"Записей в базе: <b>{total}</b>",
        reply_markup=admin_menu(),
    )
    await callback.answer()


@dp.callback_query(F.data == "admin_stats")
async def admin_stats(callback: CallbackQuery):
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
    top_text = "\n".join(f"• {escape(d)} — {c}" for d, c in top) or "—"
    await callback.message.edit_text(
        "<b>📊 Статистика почт</b>\n\n"
        f"Всего: <b>{total}</b>\n"
        f"Уникальных доменов: <b>{domains}</b>\n\n"
        "<b>Топ доменов:</b>\n" + top_text,
        reply_markup=back_to_admin(),
    )
    await callback.answer()


@dp.callback_query(F.data == "admin_clear")
async def admin_clear(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён", show_alert=True)
        return
    await callback.message.edit_text(
        "⚠️ <b>Очистить всю базу почт?</b>\n\nЭто действие необратимо.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🗑 Да, очистить", callback_data="admin_clear_confirm")],
            [InlineKeyboardButton(text="↩️ Отмена", callback_data="admin")],
        ]),
    )
    await callback.answer()


@dp.callback_query(F.data == "admin_clear_confirm")
async def admin_clear_confirm(callback: CallbackQuery):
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


# ---------- Загрузка файлом ----------

@dp.callback_query(F.data == "admin_upload_file")
async def admin_upload_file(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён", show_alert=True)
        return
    await state.clear()
    await callback.message.edit_text(
        "<b>📥 Загрузка файлом</b>\n\n"
        "Отправьте <code>.txt</code> файл. Формат строк: <code>email:password</code>.\n"
        "Запятые в конце строки допускаются.\n\n"
        "Для отмены — /cancel.",
        reply_markup=back_to_admin(),
    )
    await callback.answer()


@dp.message(F.document)
async def handle_document(message: Message, state: FSMContext, bot: Bot):
    if message.from_user.id not in ADMIN_IDS:
        return
    doc = message.document
    if not doc.file_name.lower().endswith(".txt"):
        await message.answer("Нужен .txt файл.")
        return
    file = await bot.get_file(doc.file_id)
    buf = io.BytesIO()
    await bot.download_file(file.file_path, buf)
    text = buf.getvalue().decode("utf-8", errors="replace")
    good, bad = parse_lines(text)
    if not good:
        await message.answer(
            f"❌ Валидных строк не найдено.\nПроблемных: {len(bad)}"
        )
        return
    added, skipped = await add_emails(good, message.from_user.id)
    total = await emails_count()
    await message.answer(
        f"✅ <b>Файл обработан</b>\n\n"
        f"Добавлено: <b>{added}</b>\n"
        f"Дубликатов: <b>{skipped}</b>\n"
        f"Проблемных строк: <b>{len(bad)}</b>\n"
        f"Всего в базе: <b>{total}</b>",
        reply_markup=back_to_admin(),
    )
    await state.clear()


# ---------- Загрузка текстом + поиск ----------

@dp.callback_query(F.data == "admin_upload_text")
async def admin_upload_text(callback: CallbackQuery, state: FSMContext):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён", show_alert=True)
        return
    await state.clear()
    await state.set_state(AdminFlow.waiting_text_emails)
    await state.update_data(search_mode=False)
    await callback.message.edit_text(
        "<b>✍️ Загрузка текстом</b>\n\n"
        "Отправьте сообщение со строками <code>email:password</code> "
        "(можно несколько строк в одном сообщении).\n\n"
        "Для отмены — /cancel.",
        reply_markup=back_to_admin(),
    )
    await callback.answer()


@dp.message(AdminFlow.waiting_text_emails)
async def handle_text_or_search(message: Message, state: FSMContext):
    data = await state.get_data()
    if data.get("search_mode"):
        await state.clear()
        query = (message.text or "").strip()
        if not query:
            await message.answer("Пустой запрос.", reply_markup=back_to_menu())
            return
        total = await search_count(query)
        if not total:
            await message.answer("Ничего не найдено.", reply_markup=back_to_menu())
            return
        rows = await fetch_emails(offset=0, limit=30, query=query)
        lines = [f"<b>🔎 Найдено: {total}</b> (показано до 30)\n"]
        for email, password in rows:
            lines.append(f"<code>{escape(email)}</code> — <code>{escape(password)}</code>")
        await message.answer("\n".join(lines), reply_markup=back_to_menu())
        return

    # Загрузка текстом (только админ)
    if message.from_user.id not in ADMIN_IDS:
        await state.clear()
        return
    text = message.text or ""
    good, bad = parse_lines(text)
    if not good:
        await message.answer(
            f"❌ Валидных строк не найдено.\nПроблемных: {len(bad)}"
        )
        return
    added, skipped = await add_emails(good, message.from_user.id)
    total = await emails_count()
    await state.clear()
    await message.answer(
        f"✅ <b>Текст обработан</b>\n\n"
        f"Добавлено: <b>{added}</b>\n"
        f"Дубликатов: <b>{skipped}</b>\n"
        f"Проблемных строк: <b>{len(bad)}</b>\n"
        f"Всего в базе: <b>{total}</b>",
        reply_markup=back_to_admin(),
    )


# ---------- Управление тарифами (как было) ----------

@dp.callback_query(F.data == "admin_prices")
async def admin_prices(callback: CallbackQuery):
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("Доступ запрещён", show_alert=True)
        return
    prices = {d: await get_plan_price(d) for d in SUBSCRIPTION_PLANS}
    await callback.message.edit_text(
        "<b>💰 Управление тарифами</b>\n\n"
        f"7 дней: <b>{prices[7]} ⭐</b>\n"
        f"30 дней: <b>{prices[30]} ⭐</b>\n"
        f"90 дней: <b>{prices[90]} ⭐</b>\n\n"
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
    await state.set_state(AdminFlow.waiting_price)
    current = await get_plan_price(days)
    await callback.message.edit_text(
        f"<b>Изменение тарифа: {SUBSCRIPTION_PLANS[days]['title']}</b>\n\n"
        f"Текущая цена: <b>{current} ⭐</b>\n"
        "Отправьте новую цену целым числом (1–100000).\n"
        "Для отмены — /cancel.",
    )
    await callback.answer()


@dp.message(AdminFlow.waiting_price)
async def admin_price_save(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await state.clear()
        await message.answer("Доступ запрещён.")
        return
    raw = (message.text or "").strip()
    if not raw.isdigit() or not (1 <= int(raw) <= 100000):
        await message.answer("Введите целое число от 1 до 100000. /cancel — отмена.")
        return
    data = await state.get_data()
    days = data.get("price_days")
    if days not in SUBSCRIPTION_PLANS:
        await state.clear()
        await message.answer("Не удалось определить тариф.")
        return
    price = int(raw)
    await set_plan_price(days, price)
    await state.clear()
    await message.answer(
        f"✅ Цена тарифа «{SUBSCRIPTION_PLANS[days]['title']}» → <b>{price} ⭐</b>.",
        reply_markup=back_to_admin(),
    )


# ---------- Команды ----------

@dp.message(Command("cancel"))
async def cancel_command(message: Message, state: FSMContext):
    await state.clear()
    is_admin = message.from_user.id in ADMIN_IDS
    access = await user_has_access(message.from_user.id)
    await message.answer("Текущий сценарий отменён.", reply_markup=main_menu(is_admin, access))


@dp.message(Command("admin"))
async def admin_command(message: Message, state: FSMContext):
    if message.from_user.id not in ADMIN_IDS:
        await message.answer("Доступ запрещён.")
        return
    await state.clear()
    total = await emails_count()
    await message.answer(
        f"<b>⚙️ Админ-панель</b>\nЗаписей в базе: {total}",
        reply_markup=admin_menu(),
    )


@dp.message()
async def fallback(message: Message):
    await message.answer(
        "Используйте кнопки меню или команду /start.\n"
        "Для отмены: /cancel"
    )


# ---------- Запуск ----------

async def main():
    await init_db()
    bot = Bot(
        token=BOT_TOKEN,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    log.info("Email Manager Bot запущен")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
