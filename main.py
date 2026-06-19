import asyncio
import logging
import os
from datetime import datetime

import aiosqlite
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

# ---------------------------------------------------------------------------
# Конфигурация
# ---------------------------------------------------------------------------

BOT_TOKEN = "8049829262:AAHk8FU77_Sazh4ALFdvWufjg9jYuNIfvqc"

# Telegram ID администраторов (узнать свой можно у бота @userinfobot)
# Можно указать несколько через запятую: {111111111, 222222222}
ADMIN_IDS = {8064942862, 8189622055}  # <-- замените 123456789 на свой настоящий Telegram ID

DB_PATH = "bot.db"

DEFAULT_REWARD = 20   # звёзд за подписку на 1 канал
WITHDRAW_MIN = 200    # минимальный баланс для вывода

SEED_CHANNELS = [
    (-1003594114095, "https://t.me/+ivQsuvnsmh4xNDAy", "Канал 1"),
    (-1003693383185, "https://t.me/+e-xhMMTMondiZmNi", "Канал 2"),
    (-1003983524031, "https://t.me/+0AfWmwBQTcU2NGEy", "Канал 3"),
]


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


# ---------------------------------------------------------------------------
# База данных
# ---------------------------------------------------------------------------

async def init_db():
    async with aiosqlite.connect(DB_PATH) as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                reg_date TEXT NOT NULL,
                balance INTEGER NOT NULL DEFAULT 0,
                completed_tasks INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER UNIQUE NOT NULL,
                invite_link TEXT,
                title TEXT,
                reward INTEGER NOT NULL DEFAULT 20,
                active INTEGER NOT NULL DEFAULT 1
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_progress (
                user_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                completed INTEGER NOT NULL DEFAULT 0,
                completed_at TEXT,
                PRIMARY KEY (user_id, channel_id)
            )
            """
        )
        for chat_id, link, title in SEED_CHANNELS:
            await conn.execute(
                """
                INSERT OR IGNORE INTO channels (chat_id, invite_link, title, reward, active)
                VALUES (?, ?, ?, ?, 1)
                """,
                (chat_id, link, title, DEFAULT_REWARD),
            )
        await conn.commit()


async def get_or_create_user(user_id: int, username):
    async with aiosqlite.connect(DB_PATH) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
        row = await cur.fetchone()
        if row:
            await conn.execute("UPDATE users SET username = ? WHERE user_id = ?", (username, user_id))
            await conn.commit()
            return dict(row)
        reg_date = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        await conn.execute(
            "INSERT INTO users (user_id, username, reg_date, balance, completed_tasks) VALUES (?, ?, ?, 0, 0)",
            (user_id, username, reg_date),
        )
        await conn.commit()
        return {"user_id": user_id, "username": username, "reg_date": reg_date, "balance": 0, "completed_tasks": 0}


async def get_user(user_id: int):
    async with aiosqlite.connect(DB_PATH) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
        row = await cur.fetchone()
        return dict(row) if row else None


async def add_balance(user_id: int, amount: int):
    async with aiosqlite.connect(DB_PATH) as conn:
        await conn.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (amount, user_id))
        await conn.commit()


async def increment_completed_tasks(user_id: int):
    async with aiosqlite.connect(DB_PATH) as conn:
        await conn.execute("UPDATE users SET completed_tasks = completed_tasks + 1 WHERE user_id = ?", (user_id,))
        await conn.commit()


async def get_active_channels():
    async with aiosqlite.connect(DB_PATH) as conn:
        conn.row_factory = aiosqlite.Row
        cur = await conn.execute("SELECT * FROM channels WHERE active = 1 ORDER BY id")
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def add_channel(chat_id: int, invite_link: str, title: str, reward: int):
    async with aiosqlite.connect(DB_PATH) as conn:
        await conn.execute(
            """
            INSERT INTO channels (chat_id, invite_link, title, reward, active)
            VALUES (?, ?, ?, ?, 1)
            ON CONFLICT(chat_id) DO UPDATE SET
                invite_link = excluded.invite_link,
                title = excluded.title,
                reward = excluded.reward,
                active = 1
            """,
            (chat_id, invite_link, title, reward),
        )
        await conn.commit()


async def deactivate_channel(channel_db_id: int):
    async with aiosqlite.connect(DB_PATH) as conn:
        await conn.execute("UPDATE channels SET active = 0 WHERE id = ?", (channel_db_id,))
        await conn.commit()


async def is_channel_completed(user_id: int, channel_db_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as conn:
        cur = await conn.execute(
            "SELECT completed FROM user_progress WHERE user_id = ? AND channel_id = ?",
            (user_id, channel_db_id),
        )
        row = await cur.fetchone()
        return bool(row and row[0])


async def mark_completed(user_id: int, channel_db_id: int):
    completed_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    async with aiosqlite.connect(DB_PATH) as conn:
        await conn.execute(
            """
            INSERT INTO user_progress (user_id, channel_id, completed, completed_at)
            VALUES (?, ?, 1, ?)
            ON CONFLICT(user_id, channel_id) DO UPDATE SET completed = 1, completed_at = excluded.completed_at
            """,
            (user_id, channel_db_id, completed_at),
        )
        await conn.commit()


# ---------------------------------------------------------------------------
# Клавиатуры
# ---------------------------------------------------------------------------

def main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="👤 Профиль"), KeyboardButton(text="⭐ Баланс")],
            [KeyboardButton(text="📋 Задание"), KeyboardButton(text="💸 Вывод")],
        ],
        resize_keyboard=True,
    )


def admin_panel_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="➕ Добавить канал", callback_data="admin_add")],
            [InlineKeyboardButton(text="📋 Список заданий", callback_data="admin_list")],
        ]
    )


# ---------------------------------------------------------------------------
# Бот / диспетчер
# ---------------------------------------------------------------------------

bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher(storage=MemoryStorage())


class AddChannel(StatesGroup):
    chat_id = State()
    link = State()
    title = State()
    reward = State()


# ---------- Пользовательские команды ----------

@dp.message(CommandStart())
async def cmd_start(message: Message):
    await get_or_create_user(message.from_user.id, message.from_user.username)
    await message.answer(
        "Привет! 👋\n\n"
        "Это бот заданий за подписку на каналы.\n"
        "Выполняй задания и копи ⭐ звёзды на балансе.",
        reply_markup=main_menu(),
    )


@dp.message(F.text == "👤 Профиль")
async def profile(message: Message):
    user = await get_user(message.from_user.id)
    if not user:
        user = await get_or_create_user(message.from_user.id, message.from_user.username)
    reg_date = user["reg_date"].split(" ")[0]
    text = (
        "<b>👤 Профиль</b>\n\n"
        f"🗓 Дата регистрации: {reg_date}\n"
        f"⭐ Баланс: {user['balance']}\n"
        f"✅ Выполнено заданий: {user['completed_tasks']}"
    )
    await message.answer(text)


@dp.message(F.text == "⭐ Баланс")
async def balance(message: Message):
    user = await get_user(message.from_user.id)
    bal = user["balance"] if user else 0
    await message.answer(f"⭐ Ваш баланс: <b>{bal}</b> звёзд")


@dp.message(F.text == "📋 Задание")
async def task(message: Message):
    channels = await get_active_channels()
    if not channels:
        await message.answer("Сейчас нет доступных заданий. Загляните позже!")
        return

    remaining = []
    for ch in channels:
        done = await is_channel_completed(message.from_user.id, ch["id"])
        if not done:
            remaining.append(ch)

    if not remaining:
        await message.answer("🎉 Вы уже выполнили все доступные задания!")
        return

    rows = []
    for ch in remaining:
        title = ch["title"] or "Канал"
        rows.append([InlineKeyboardButton(text=f"📢 {title} (+{ch['reward']}⭐)", url=ch["invite_link"])])
    rows.append([InlineKeyboardButton(text="✅ Проверить подписку", callback_data="check_subs")])

    await message.answer(
        "Подпишитесь на каналы ниже, затем нажмите «Проверить подписку».\n"
        "За каждый канал начисляется ⭐ на баланс.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@dp.callback_query(F.data == "check_subs")
async def check_subscriptions(call: CallbackQuery):
    user_id = call.from_user.id
    channels = await get_active_channels()

    newly_completed = []
    still_pending = []

    for ch in channels:
        done = await is_channel_completed(user_id, ch["id"])
        if done:
            continue
        try:
            member = await bot.get_chat_member(ch["chat_id"], user_id)
            if member.status in ("member", "administrator", "creator"):
                await mark_completed(user_id, ch["id"])
                await add_balance(user_id, ch["reward"])
                await increment_completed_tasks(user_id)
                newly_completed.append(ch)
            else:
                still_pending.append(ch)
        except TelegramBadRequest:
            still_pending.append(ch)

    if newly_completed:
        total = sum(c["reward"] for c in newly_completed)
        text = f"✅ Подписка подтверждена! Начислено {total} ⭐ за {len(newly_completed)} канал(ов)."
    else:
        text = "Подписка пока не найдена. Подпишитесь на каналы и нажмите проверку ещё раз."

    if still_pending:
        text += "\n\nОсталось подписаться:\n" + "\n".join(f"• {c['title']}" for c in still_pending)

    await call.message.answer(text)
    await call.answer()


@dp.message(F.text == "💸 Вывод")
async def withdraw(message: Message):
    user = await get_user(message.from_user.id)
    bal = user["balance"] if user else 0
    if bal < WITHDRAW_MIN:
        await message.answer(f"Вывод доступен от {WITHDRAW_MIN} ⭐ на балансе.\nВаш текущий баланс: {bal} ⭐")
    else:
        await message.answer("💸 Вывод временно недоступен. Попробуйте позже.")


# ---------- Админ-панель ----------

@dp.message(Command("admin"))
async def admin_cmd(message: Message):
    if not is_admin(message.from_user.id):
        return
    await message.answer("⚙️ Админ-панель", reply_markup=admin_panel_kb())


@dp.callback_query(F.data == "admin_add")
async def admin_add_start(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer()
        return
    await call.message.answer(
        "Отправьте chat_id канала (число, например -1001234567890).\n"
        "⚠️ Бот должен быть добавлен в канал как администратор, иначе проверка подписки работать не будет."
    )
    await state.set_state(AddChannel.chat_id)
    await call.answer()


@dp.message(AddChannel.chat_id)
async def admin_add_chat_id(message: Message, state: FSMContext):
    try:
        chat_id = int(message.text.strip())
    except ValueError:
        await message.answer("Нужно число, например -1001234567890. Попробуйте ещё раз.")
        return
    await state.update_data(chat_id=chat_id)
    await message.answer("Отправьте ссылку-приглашение на канал (https://t.me/+...)")
    await state.set_state(AddChannel.link)


@dp.message(AddChannel.link)
async def admin_add_link(message: Message, state: FSMContext):
    await state.update_data(link=message.text.strip())
    await message.answer("Отправьте название канала (отображается пользователям)")
    await state.set_state(AddChannel.title)


@dp.message(AddChannel.title)
async def admin_add_title(message: Message, state: FSMContext):
    await state.update_data(title=message.text.strip())
    await message.answer(f"Награда за подписку в звёздах? Отправьте число (или «-» чтобы оставить {DEFAULT_REWARD})")
    await state.set_state(AddChannel.reward)


@dp.message(AddChannel.reward)
async def admin_add_reward(message: Message, state: FSMContext):
    text = message.text.strip()
    reward = DEFAULT_REWARD
    if text and text != "-":
        try:
            reward = int(text)
        except ValueError:
            await message.answer("Нужно число или «-». Попробуйте ещё раз.")
            return

    data = await state.get_data()
    await add_channel(data["chat_id"], data["link"], data["title"], reward)
    await message.answer(f"✅ Канал «{data['title']}» добавлен в задания. Награда: {reward} ⭐")
    await state.clear()


@dp.callback_query(F.data == "admin_list")
async def admin_list(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer()
        return
    channels = await get_active_channels()
    if not channels:
        await call.message.answer("Список заданий пуст.")
        await call.answer()
        return

    lines = ["📋 Активные задания:\n"]
    rows = []
    for ch in channels:
        lines.append(f"#{ch['id']} {ch['title']} | chat_id: {ch['chat_id']} | +{ch['reward']}⭐")
        rows.append([InlineKeyboardButton(text=f"🗑 Удалить #{ch['id']}", callback_data=f"admin_del_{ch['id']}")])

    await call.message.answer("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await call.answer()


@dp.callback_query(F.data.startswith("admin_del_"))
async def admin_delete(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer()
        return
    channel_db_id = int(call.data.split("_")[-1])
    await deactivate_channel(channel_db_id)
    await call.message.answer("Канал удалён из списка заданий.")
    await call.answer()


# ---------------------------------------------------------------------------
# Точка входа
# ---------------------------------------------------------------------------

async def main():
    logging.basicConfig(level=logging.INFO)
    try:
        await init_db()
    except Exception as e:
        logging.warning(f"База данных повреждена ({e}), пересоздаю файл...")
        if os.path.exists(DB_PATH):
            os.remove(DB_PATH)
        await init_db()
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
