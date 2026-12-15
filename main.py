import asyncio
import json
import logging
import os
import sqlite3
import subprocess
import sys
from typing import Optional

try:
    from aiogram import Bot, Dispatcher, F, Router
    from aiogram.enums import ChatMemberStatus
    from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
    from aiogram.filters import CommandStart
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.state import State, StatesGroup
    from aiogram.fsm.storage.memory import MemoryStorage
    from aiogram.types import (
        CallbackQuery,
        InlineKeyboardButton,
        InlineKeyboardMarkup,
        InputMediaDocument,
        InputMediaPhoto,
        KeyboardButton,
        Message,
        ReplyKeyboardMarkup,
        ReplyKeyboardRemove,
    )
except ImportError:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "aiogram>=3.4.1"])
    from aiogram import Bot, Dispatcher, F, Router
    from aiogram.enums import ChatMemberStatus
    from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
    from aiogram.filters import CommandStart
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.state import State, StatesGroup
    from aiogram.fsm.storage.memory import MemoryStorage
    from aiogram.types import (
        CallbackQuery,
        InlineKeyboardButton,
        InlineKeyboardMarkup,
        InputMediaDocument,
        InputMediaPhoto,
        KeyboardButton,
        Message,
        ReplyKeyboardMarkup,
        ReplyKeyboardRemove,
    )

BOT_TOKEN = os.getenv("BOT_TOKEN", "9223033346:AAEBSZcH7LTWw461w7wWa2WWyWjlndNP10s")
OWNER_ADMIN_ID = 1260292972
INITIAL_ADMIN_IDS = [1260292972, 8596576428, 7336130658]

REQUIRED_CHATS = [
    {
        "title": "Новости в Зигазаврии + OER",
        "chat_id": "@NovostiViboryZZ",
        "url": "https://t.me/NovostiViboryZZ",
    },
]

DB_PATH = "vpi_bot.db"

logging.basicConfig(level=logging.INFO)
router = Router()

# Буфер для сбора медиа-альбомов (несколько скриншотов + текст в одном сообщении)
MEDIA_GROUP_BUFFER: dict[tuple[int, str], dict] = {}


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def normalize_username(raw: str) -> str:
    val = raw.strip()
    if val.startswith("https://t.me/"):
        val = val[len("https://t.me/") :]
    elif val.startswith("http://t.me/"):
        val = val[len("http://t.me/") :]
    elif val.startswith("t.me/"):
        val = val[len("t.me/") :]
    if val.startswith("@"):
        val = val[1:]
    return val.strip().lower()


def is_admin_user(user_id: int, username: Optional[str] = None) -> bool:
    if user_id == OWNER_ADMIN_ID:
        return True
    with get_db() as conn:
        row = conn.execute(
            "SELECT 1 FROM admins WHERE user_id = ?", (user_id,)
        ).fetchone()
        if row is not None:
            return True

        check_uname = normalize_username(username) if username else ""
        if not check_uname:
            urow = conn.execute(
                "SELECT username FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
            if urow and urow["username"]:
                check_uname = normalize_username(urow["username"])

        if check_uname:
            prow = conn.execute(
                "SELECT 1 FROM pending_admin_usernames WHERE username = ?",
                (check_uname,),
            ).fetchone()
            if prow is not None:
                conn.execute(
                    "INSERT OR IGNORE INTO admins (user_id, added_by) VALUES (?, ?)",
                    (user_id, OWNER_ADMIN_ID),
                )
                conn.execute(
                    "DELETE FROM pending_admin_usernames WHERE username = ?",
                    (check_uname,),
                )
                return True
    return False


def is_username_banned(username: Optional[str]) -> bool:
    if not username:
        return False
    norm = normalize_username(username)
    if not norm:
        return False
    with get_db() as conn:
        row = conn.execute(
            "SELECT 1 FROM banned_usernames WHERE username = ?", (norm,)
        ).fetchone()
        return row is not None


async def sync_user_tg_info(bot: Bot, user_id: int) -> tuple[Optional[str], Optional[str]]:
    try:
        chat = await bot.get_chat(user_id)
        uname = chat.username
        fname_parts = [p for p in (chat.first_name, chat.last_name) if p]
        fname = " ".join(fname_parts) if fname_parts else (chat.title or None)
        with get_db() as conn:
            conn.execute(
                """
                INSERT INTO users (user_id, username, full_name)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    username = COALESCE(excluded.username, users.username),
                    full_name = COALESCE(excluded.full_name, users.full_name)
                """,
                (user_id, uname, fname),
            )
        return uname, fname
    except Exception as e:
        logging.warning(f"Не удалось получить данные профиля TG для {user_id}: {e}")
        with get_db() as conn:
            row = conn.execute(
                "SELECT username, full_name FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
            if row:
                return row["username"], row["full_name"]
        return None, None


async def resolve_user_by_username(
    bot: Bot, norm_uname: str
) -> tuple[Optional[int], Optional[str], Optional[str]]:
    with get_db() as conn:
        urow = conn.execute(
            "SELECT user_id, username, full_name FROM users WHERE LOWER(username) = ?",
            (norm_uname,),
        ).fetchone()
        if urow:
            uid = urow["user_id"]
            actual_uname = urow["username"] or norm_uname
            fname = urow["full_name"]
            if not urow["username"]:
                fetched_u, fetched_f = await sync_user_tg_info(bot, uid)
                if fetched_u:
                    actual_uname = fetched_u
                if fetched_f:
                    fname = fetched_f
            return uid, actual_uname, fname

    try:
        chat = await bot.get_chat(f"@{norm_uname}")
        if chat and chat.id:
            uid = chat.id
            actual_uname = chat.username or norm_uname
            fname_parts = [p for p in (chat.first_name, chat.last_name) if p]
            fname = " ".join(fname_parts) if fname_parts else (chat.title or None)
            with get_db() as conn:
                conn.execute(
                    """
                    INSERT INTO users (user_id, username, full_name)
                    VALUES (?, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET
                        username = COALESCE(excluded.username, users.username),
                        full_name = COALESCE(excluded.full_name, users.full_name)
                    """,
                    (uid, actual_uname, fname),
                )
            return uid, actual_uname, fname
    except Exception as e:
        logging.warning(f"Не удалось найти пользователя @{norm_uname} через get_chat: {e}")

    return None, norm_uname, None


def init_db() -> None:
    with get_db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS admins (
                user_id INTEGER PRIMARY KEY,
                added_by INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS pending_admin_usernames (
                username TEXT PRIMARY KEY,
                added_by INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS banned_usernames (
                username TEXT PRIMARY KEY,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS countries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL
            );

            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                role TEXT DEFAULT NULL,
                country_id INTEGER DEFAULT NULL,
                is_banned INTEGER DEFAULT 0,
                changed_country_this_turn INTEGER DEFAULT 0,
                acted_this_turn INTEGER DEFAULT 0,
                FOREIGN KEY (country_id) REFERENCES countries(id) ON DELETE SET NULL
            );

            CREATE TABLE IF NOT EXISTS actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER UNIQUE NOT NULL,
                country_id INTEGER NOT NULL,
                action_text TEXT NOT NULL DEFAULT '',
                media_json TEXT NOT NULL DEFAULT '[]',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
                FOREIGN KEY (country_id) REFERENCES countries(id) ON DELETE CASCADE
            );
            """
        )

        # Безопасная миграция для уже существующей БД без колонки media_json
        cols = [
            r["name"] for r in conn.execute("PRAGMA table_info(actions)").fetchall()
        ]
        if "media_json" not in cols:
            conn.execute(
                "ALTER TABLE actions ADD COLUMN media_json TEXT NOT NULL DEFAULT '[]'"
            )

        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES ('turn_locked', '0')"
        )
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES ('admins_seeded', '0')"
        )

        seeded = conn.execute(
            "SELECT value FROM settings WHERE key = 'admins_seeded'"
        ).fetchone()
        if not seeded or seeded["value"] != "1":
            for aid in INITIAL_ADMIN_IDS:
                conn.execute(
                    "INSERT OR IGNORE INTO admins (user_id, added_by) VALUES (?, ?)",
                    (aid, OWNER_ADMIN_ID),
                )
            conn.execute(
                "UPDATE settings SET value = '1' WHERE key = 'admins_seeded'"
            )

        for aid in INITIAL_ADMIN_IDS:
            conn.execute(
                "INSERT OR IGNORE INTO admins (user_id, added_by) VALUES (?, ?)",
                (aid, OWNER_ADMIN_ID),
            )

        admin_rows = conn.execute("SELECT user_id FROM admins").fetchall()
        admin_ids = {r["user_id"] for r in admin_rows}
        all_role_admins = conn.execute(
            "SELECT user_id FROM users WHERE role = 'admin'"
        ).fetchall()
        for urow in all_role_admins:
            if urow["user_id"] not in admin_ids:
                conn.execute(
                    "UPDATE users SET role = NULL WHERE user_id = ?",
                    (urow["user_id"],),
                )


def get_setting(key: str) -> str:
    with get_db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else ""


def set_setting(key: str, value: str) -> None:
    with get_db() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def is_turn_locked() -> bool:
    return get_setting("turn_locked") == "1"


def upsert_user_basic(user_id: int, username: Optional[str], full_name: str) -> sqlite3.Row:
    admin_flag = is_admin_user(user_id, username)
    banned_by_uname = is_username_banned(username)
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO users (user_id, username, full_name, is_banned)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                full_name = excluded.full_name,
                is_banned = CASE WHEN ? = 1 THEN 1 ELSE users.is_banned END
            """,
            (user_id, username, full_name, 1 if banned_by_uname else 0, 1 if banned_by_uname else 0),
        )
        if admin_flag:
            conn.execute(
                "UPDATE users SET role = 'admin', country_id = NULL, is_banned = 0 WHERE user_id = ?",
                (user_id,),
            )
            if username:
                conn.execute(
                    "DELETE FROM banned_usernames WHERE username = ?",
                    (normalize_username(username),),
                )
        else:
            conn.execute(
                "UPDATE users SET role = NULL WHERE user_id = ? AND role = 'admin'",
                (user_id,),
            )
        return conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()


def get_user(user_id: int) -> Optional[sqlite3.Row]:
    with get_db() as conn:
        return conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,)).fetchone()


def get_country_name(country_id: Optional[int]) -> Optional[str]:
    if country_id is None:
        return None
    with get_db() as conn:
        row = conn.execute("SELECT name FROM countries WHERE id = ?", (country_id,)).fetchone()
        return row["name"] if row else None


def get_all_countries() -> list[sqlite3.Row]:
    with get_db() as conn:
        return conn.execute("SELECT * FROM countries ORDER BY id ASC").fetchall()


def format_user_ref(user_row: sqlite3.Row) -> str:
    uid = user_row["user_id"]
    uname = user_row["username"]
    if uname:
        return f"{uid} (@{uname})"
    fname = user_row["full_name"] if "full_name" in user_row.keys() else None
    if fname:
        return f"{uid} ({fname})"
    return f"{uid}"


def extract_media_item(message: Message) -> Optional[dict]:
    """Извлекает скриншот (фото или изображение-документ) из сообщения."""
    if message.photo:
        return {"type": "photo", "file_id": message.photo[-1].file_id}
    if (
        message.document
        and message.document.mime_type
        and message.document.mime_type.startswith("image/")
    ):
        return {"type": "document", "file_id": message.document.file_id}
    return None


def parse_media_json(raw: Optional[str]) -> list[dict]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            return data
    except Exception:
        pass
    return []


async def send_action_bundle(
    bot: Bot,
    chat_id: int,
    header_text: str,
    action_text: str,
    media_items: list[dict],
    reply_markup=None,
) -> None:
    """
    Отправляет ход (заголовок + текст + все прикреплённые скриншоты)
    одним сообщением или медиа-альбомом.
    """
    body = action_text.strip()
    full_text = f"{header_text}\n{body}" if body else header_text

    if not media_items:
        if len(full_text) <= 4096:
            await bot.send_message(chat_id, full_text, reply_markup=reply_markup)
        else:
            for i in range(0, len(full_text), 4000):
                rm = reply_markup if i + 4000 >= len(full_text) else None
                await bot.send_message(chat_id, full_text[i : i + 4000], reply_markup=rm)
        return

    # Лимит подписи к медиа в Telegram — 1024 символа
    fits_in_caption = len(full_text) <= 1024
    caption_to_use = full_text if fits_in_caption else header_text

    # Telegram ограничивает один media_group до 10 вложений
    chunks = [media_items[i : i + 10] for i in range(0, len(media_items), 10)]

    for chunk_idx, chunk in enumerate(chunks):
        if len(chunk) == 1:
            item = chunk[0]
            cap = caption_to_use if chunk_idx == 0 else None
            rm = reply_markup if (chunk_idx == len(chunks) - 1 and fits_in_caption) else None
            if item["type"] == "photo":
                await bot.send_photo(
                    chat_id,
                    photo=item["file_id"],
                    caption=cap,
                    reply_markup=rm,
                )
            else:
                await bot.send_document(
                    chat_id,
                    document=item["file_id"],
                    caption=cap,
                    reply_markup=rm,
                )
        else:
            # В альбоме нельзя смешивать photo и document — приводим к единому типу группы при необходимости
            has_docs = any(m["type"] == "document" for m in chunk)
            media_group = []
            for idx, item in enumerate(chunk):
                cap = caption_to_use if (chunk_idx == 0 and idx == 0) else None
                if has_docs:
                    media_group.append(
                        InputMediaDocument(media=item["file_id"], caption=cap)
                    )
                else:
                    media_group.append(
                        InputMediaPhoto(media=item["file_id"], caption=cap)
                    )
            await bot.send_media_group(chat_id, media=media_group)

    # Если текст не поместился в лимит caption (1024) или к альбому нужно прикрепить inline-кнопки
    if not fits_in_caption:
        for i in range(0, len(body), 4000):
            rm = reply_markup if i + 4000 >= len(body) else None
            await bot.send_message(chat_id, body[i : i + 4000], reply_markup=rm)
    elif reply_markup is not None and len(chunks[-1]) > 1:
        await bot.send_message(
            chat_id,
            "Подтвердить изменение хода?",
            reply_markup=reply_markup,
        )


class AuthStates(StatesGroup):
    confirm_initial_country = State()


class ParticipantStates(StatesGroup):
    confirm_change_country = State()
    waiting_action_text = State()
    waiting_edit_text = State()
    confirm_edit_text = State()


class AdminStates(StatesGroup):
    waiting_new_country_name = State()
    confirm_new_country = State()
    waiting_rename_country_text = State()
    confirm_rename_country = State()
    confirm_delete_country = State()
    waiting_ban_username = State()
    confirm_ban = State()
    waiting_unban_username = State()
    confirm_unban = State()
    waiting_delete_user = State()
    confirm_delete_user = State()
    waiting_add_admin_username = State()
    confirm_add_admin = State()
    waiting_remove_admin_username = State()
    confirm_remove_admin = State()
    confirm_start_execution = State()
    confirm_unlock_execution = State()
    confirm_new_turn = State()


def role_choice_kb(user_id: int, username: Optional[str] = None) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text="Участник", callback_data="role:participant")]]
    if is_admin_user(user_id, username):
        rows.append([InlineKeyboardButton(text="Администратор", callback_data="role:admin")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def countries_inline_kb(prefix: str) -> InlineKeyboardMarkup:
    countries = get_all_countries()
    buttons = [
        [InlineKeyboardButton(text=c["name"], callback_data=f"{prefix}:{c['id']}")]
        for c in countries
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def confirm_kb(
    yes_cb: str,
    no_cb: str,
    yes_text: str = "Подтвердить",
    no_text: str = "Отмена",
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=yes_text, callback_data=yes_cb),
                InlineKeyboardButton(text=no_text, callback_data=no_cb),
            ]
        ]
    )


def participant_menu_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Совершить действие"), KeyboardButton(text="Исправить действие")],
            [KeyboardButton(text="Сменить страну"), KeyboardButton(text="Мой профиль")],
        ],
        resize_keyboard=True,
    )


def admin_menu_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Начать действия"), KeyboardButton(text="Новый ход")],
            [KeyboardButton(text="Создать страну"), KeyboardButton(text="Изменить страну")],
            [KeyboardButton(text="Удалить страну"), KeyboardButton(text="Список юзеров")],
            [KeyboardButton(text="Забанить игрока"), KeyboardButton(text="Разбанить игрока")],
            [KeyboardButton(text="Удалить юзера"), KeyboardButton(text="Добавить админа")],
            [KeyboardButton(text="Удалить админа"), KeyboardButton(text="Мой профиль")],
        ],
        resize_keyboard=True,
    )


async def check_subscriptions(bot: Bot, user_id: int) -> tuple[bool, list[dict]]:
    missing = []
    allowed_statuses = {
        ChatMemberStatus.MEMBER,
        ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.CREATOR,
    }
    for chat in REQUIRED_CHATS:
        try:
            member = await bot.get_chat_member(chat["chat_id"], user_id)
            if member.status not in allowed_statuses:
                missing.append(chat)
        except (TelegramBadRequest, TelegramForbiddenError) as e:
            logging.warning(f"Не удалось проверить подписку на {chat['chat_id']}: {e}")
            missing.append(chat)
    return len(missing) == 0, missing


def subscription_kb(missing_chats: list[dict]) -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton(text=f"Подписаться: {c['title']}", url=c["url"])]
        for c in missing_chats
    ]
    buttons.append([InlineKeyboardButton(text="Проверить подписку", callback_data="check_subs")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


async def send_reply(
    target: Message | CallbackQuery,
    text: str,
    reply_markup=None,
    parse_mode: Optional[str] = None,
) -> None:
    if isinstance(target, CallbackQuery):
        if target.message:
            await target.message.answer(text, reply_markup=reply_markup, parse_mode=parse_mode)
        await target.answer()
    else:
        await target.answer(text, reply_markup=reply_markup, parse_mode=parse_mode)


def check_user_banned(user: Optional[sqlite3.Row], tg_username: Optional[str] = None) -> bool:
    if user and is_admin_user(user["user_id"], tg_username or user["username"]):
        return False
    if user and user["is_banned"]:
        return True
    if user and is_username_banned(user["username"]):
        return True
    if tg_username and is_username_banned(tg_username):
        return True
    return False


async def ensure_access(
    bot: Bot,
    user_id: int,
    reply_target: Message | CallbackQuery,
    require_role: Optional[str] = None,
) -> Optional[sqlite3.Row]:
    tg_uname = reply_target.from_user.username if reply_target.from_user else None
    tg_fname = reply_target.from_user.full_name if reply_target.from_user else None

    if require_role == "admin":
        if not is_admin_user(user_id, tg_uname):
            await send_reply(reply_target, "Доступ к панели администратора разрешён только администраторам.")
            return None
        with get_db() as conn:
            conn.execute(
                """
                INSERT INTO users (user_id, username, full_name, role, country_id, is_banned)
                VALUES (?, ?, ?, 'admin', NULL, 0)
                ON CONFLICT(user_id) DO UPDATE SET
                    username = COALESCE(excluded.username, users.username),
                    full_name = COALESCE(excluded.full_name, users.full_name),
                    role = 'admin',
                    country_id = NULL,
                    is_banned = 0
                """,
                (user_id, tg_uname, tg_fname),
            )
        return get_user(user_id)

    user = get_user(user_id)
    if not user:
        await send_reply(reply_target, "Нажмите /start для начала работы.")
        return None

    if check_user_banned(user, tg_uname):
        await send_reply(reply_target, "Вы заблокированы администратором и не можете пользоваться ботом.")
        return None

    if require_role and user["role"] != require_role:
        await send_reply(reply_target, "У вас нет доступа к этому разделу. Нажмите /start для авторизации.")
        return None

    if user["role"] == "participant" and user["country_id"] is None:
        countries = get_all_countries()
        if not countries:
            await send_reply(
                reply_target,
                "Ваша страна была удалена, а список стран пока пуст. Ожидайте добавления стран администратором.",
            )
            return None

        await send_reply(
            reply_target,
            "Ваша страна была удалена администратором. Выберите новую страну из списка ниже, чтобы продолжить:",
            reply_markup=countries_inline_kb("force_country"),
        )
        return None

    return user


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, bot: Bot) -> None:
    await state.clear()
    user = upsert_user_basic(
        message.from_user.id,
        message.from_user.username,
        message.from_user.full_name,
    )

    if check_user_banned(user, message.from_user.username):
        await message.answer("Вы заблокированы администратором и не можете пользоваться ботом.")
        return

    ok, missing = await check_subscriptions(bot, message.from_user.id)
    if not ok:
        await message.answer(
            "Для доступа к боту необходимо быть участником чата и канала проекта.\n"
            "Подпишитесь по ссылкам ниже и нажмите «Проверить подписку»:",
            reply_markup=subscription_kb(missing),
        )
        return

    if is_admin_user(message.from_user.id, message.from_user.username):
        await message.answer("Вы авторизованы как Администратор.", reply_markup=admin_menu_kb())
        return

    if user["role"] == "participant":
        if user["country_id"] is None:
            countries = get_all_countries()
            if countries:
                await message.answer(
                    "Выберите вашу игровую страну из списка:",
                    reply_markup=countries_inline_kb("force_country"),
                )
            else:
                await message.answer("Список стран пока пуст. Ожидайте, пока администратор добавит страны.")
            return
        country_name = get_country_name(user["country_id"])
        await message.answer(
            f"Вы авторизованы как Участник (Страна: {country_name}).",
            reply_markup=participant_menu_kb(),
        )
        return

    await message.answer(
        "Проверка пройдена! Выберите вашу роль:",
        reply_markup=role_choice_kb(message.from_user.id, message.from_user.username),
    )


@router.callback_query(F.data == "check_subs")
async def cb_check_subs(callback: CallbackQuery, bot: Bot) -> None:
    ok, _ = await check_subscriptions(bot, callback.from_user.id)
    if not ok:
        await callback.answer("Подписка найдена не на все ресурсы!", show_alert=True)
        return
    await callback.message.edit_text(
        "Подписка подтверждена! Выберите вашу роль:",
        reply_markup=role_choice_kb(callback.from_user.id, callback.from_user.username),
    )
    await callback.answer()


@router.callback_query(F.data == "role:participant")
async def cb_role_participant(callback: CallbackQuery) -> None:
    user = get_user(callback.from_user.id)
    if check_user_banned(user, callback.from_user.username):
        await callback.answer("Вы заблокированы.", show_alert=True)
        return

    countries = get_all_countries()
    if not countries:
        await callback.message.edit_text(
            "Список стран пока не сформирован администратором. Попробуйте позже."
        )
        await callback.answer()
        return

    await callback.message.edit_text(
        "Выберите вашу игровую страну из списка:",
        reply_markup=countries_inline_kb("init_country"),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("init_country:"))
async def cb_init_country(callback: CallbackQuery, state: FSMContext) -> None:
    country_id = int(callback.data.split(":")[1])
    country_name = get_country_name(country_id)
    if not country_name:
        await callback.answer("Эта страна больше не существует.", show_alert=True)
        return

    await state.update_data(selected_country_id=country_id)
    await state.set_state(AuthStates.confirm_initial_country)
    await callback.message.edit_text(
        f"Вы выбрали страну: <b>{country_name}</b>.\nПодтвердить выбор?",
        parse_mode="HTML",
        reply_markup=confirm_kb("init_country_confirm", "role:participant", "Подтвердить", "Сменить страну"),
    )
    await callback.answer()


@router.callback_query(AuthStates.confirm_initial_country, F.data == "init_country_confirm")
async def cb_init_country_confirm(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    country_id = data.get("selected_country_id")
    country_name = get_country_name(country_id)
    if not country_name:
        await state.clear()
        await callback.message.edit_text("Страна была удалена. Выберите заново через /start.")
        await callback.answer()
        return

    is_adm = is_admin_user(callback.from_user.id, callback.from_user.username)
    role_val = "admin" if is_adm else "participant"
    with get_db() as conn:
        conn.execute(
            """
            UPDATE users
            SET role = ?, country_id = ?, changed_country_this_turn = 0
            WHERE user_id = ?
            """,
            (role_val, None if is_adm else country_id, callback.from_user.id),
        )
    await state.clear()
    await callback.message.edit_text(f"Авторизация завершена! Ваша страна: <b>{country_name}</b>.", parse_mode="HTML")
    await callback.message.answer(
        "Меню открыто:",
        reply_markup=admin_menu_kb() if is_adm else participant_menu_kb(),
    )
    await callback.answer()


@router.callback_query(F.data == "role:admin")
async def cb_role_admin(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin_user(callback.from_user.id, callback.from_user.username):
        await callback.answer("Доступ к роли администратора разрешён только администраторам.", show_alert=True)
        return

    with get_db() as conn:
        conn.execute(
            "UPDATE users SET role = 'admin', country_id = NULL WHERE user_id = ?",
            (callback.from_user.id,),
        )
    await state.clear()
    await callback.message.edit_text("Вы авторизованы как Администратор.")
    await callback.message.answer("Панель администратора:", reply_markup=admin_menu_kb())
    await callback.answer()


@router.callback_query(F.data.startswith("force_country:"))
async def cb_force_country(callback: CallbackQuery) -> None:
    country_id = int(callback.data.split(":")[1])
    country_name = get_country_name(country_id)
    if not country_name:
        await callback.answer("Страна не найдена.", show_alert=True)
        return

    with get_db() as conn:
        conn.execute(
            "UPDATE users SET country_id = ? WHERE user_id = ?",
            (country_id, callback.from_user.id),
        )
    await callback.message.edit_text(f"Новая страна закреплена за вами: <b>{country_name}</b>.", parse_mode="HTML")
    await callback.message.answer("Меню участника разблокировано:", reply_markup=participant_menu_kb())
    await callback.answer()


@router.message(F.text == "Мой профиль")
async def show_profile(message: Message, bot: Bot) -> None:
    user = await ensure_access(bot, message.from_user.id, message)
    if not user:
        return

    is_adm = (user["role"] == "admin") or is_admin_user(user["user_id"], message.from_user.username)
    role_label = "Администратор" if is_adm else "Участник"
    country_label = "—" if is_adm else (get_country_name(user["country_id"]) or "Не выбрана")
    await message.answer(
        f"Ваш профиль:\n{role_label} – {format_user_ref(user)} – {country_label}"
    )


@router.message(F.text == "Сменить страну")
async def participant_change_country(message: Message, bot: Bot) -> None:
    user = await ensure_access(bot, message.from_user.id, message, require_role="participant")
    if not user:
        return

    if is_turn_locked():
        await message.answer("Администратор уже начал выполнение действий. Смена страны заблокирована.")
        return

    if user["changed_country_this_turn"]:
        await message.answer("Вы уже меняли страну в этом ходе. Повторная смена будет доступна после начала нового хода.")
        return

    countries = [c for c in get_all_countries() if c["id"] != user["country_id"]]
    if not countries:
        await message.answer("Других доступных стран в списке сейчас нет.")
        return

    buttons = [
        [InlineKeyboardButton(text=c["name"], callback_data=f"chg_country:{c['id']}")]
        for c in countries
    ]
    await message.answer(
        "Выберите новую страну из списка:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
    )


@router.callback_query(F.data.startswith("chg_country:"))
async def cb_participant_change_country(callback: CallbackQuery, state: FSMContext) -> None:
    if is_turn_locked():
        await callback.answer("Приём действий и смена страны закрыты администратором.", show_alert=True)
        return

    country_id = int(callback.data.split(":")[1])
    country_name = get_country_name(country_id)
    if not country_name:
        await callback.answer("Страна не найдена.", show_alert=True)
        return

    await state.update_data(new_country_id=country_id)
    await state.set_state(ParticipantStates.confirm_change_country)
    await callback.message.edit_text(
        f"Сменить страну на <b>{country_name}</b>? (Доступно только 1 раз за ход)",
        parse_mode="HTML",
        reply_markup=confirm_kb("chg_country_yes", "cancel_inline"),
    )
    await callback.answer()


@router.callback_query(ParticipantStates.confirm_change_country, F.data == "chg_country_yes")
async def cb_participant_change_country_confirm(callback: CallbackQuery, state: FSMContext) -> None:
    if is_turn_locked():
        await state.clear()
        await callback.message.edit_text("Приём действий и смена страны закрыты администратором.")
        await callback.answer()
        return

    data = await state.get_data()
    new_country_id = data.get("new_country_id")
    country_name = get_country_name(new_country_id)
    if not country_name:
        await state.clear()
        await callback.message.edit_text("Страна была удалена.")
        await callback.answer()
        return

    with get_db() as conn:
        conn.execute(
            """
            UPDATE users
            SET country_id = ?, changed_country_this_turn = 1
            WHERE user_id = ?
            """,
            (new_country_id, callback.from_user.id),
        )
        conn.execute(
            "UPDATE actions SET country_id = ? WHERE user_id = ?",
            (new_country_id, callback.from_user.id),
        )

    await state.clear()
    await callback.message.edit_text(f"Страна успешно изменена на <b>{country_name}</b>.", parse_mode="HTML")
    await callback.answer()


async def _finalize_participant_action(
    message: Message,
    state: FSMContext,
    bot: Bot,
    text: str,
    media_items: list[dict],
) -> None:
    user = await ensure_access(bot, message.from_user.id, message, require_role="participant")
    if not user:
        await state.clear()
        return

    if is_turn_locked():
        await state.clear()
        await message.answer("Администратор уже закрыл приём действий.")
        return

    if user["acted_this_turn"]:
        await state.clear()
        await message.answer("Действие за этот ход уже записано.")
        return

    if not text and not media_items:
        await message.answer(
            "Пожалуйста, отправьте текст действия и/или прикрепите скриншоты (армии, карты и пр.) в одном сообщении."
        )
        return

    max_len = 1024 if media_items else 4000
    if len(text) > max_len:
        await message.answer(
            f"Превышен лимит символов ({len(text)} из {max_len}). Сократите текст и отправьте заново:"
        )
        return

    if len(media_items) > 10:
        await message.answer(
            f"Прикреплено слишком много скриншотов ({len(media_items)} из 10). Отправьте до 10 скриншотов за раз:"
        )
        return

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO actions (user_id, country_id, action_text, media_json)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                country_id = excluded.country_id,
                action_text = excluded.action_text,
                media_json = excluded.media_json
            """,
            (user["user_id"], user["country_id"], text, json.dumps(media_items, ensure_ascii=False)),
        )
        conn.execute(
            "UPDATE users SET acted_this_turn = 1 WHERE user_id = ?",
            (user["user_id"],),
        )

    await state.clear()
    media_note = f" (скриншотов: {len(media_items)})" if media_items else ""
    await message.answer(
        f"Ваше действие{media_note} принято и записано! Последующие сообщения не учитываются до следующего хода.",
        reply_markup=participant_menu_kb(),
    )


async def _finalize_participant_edit(
    message: Message,
    state: FSMContext,
    bot: Bot,
    new_text: str,
    media_items: list[dict],
) -> None:
    if is_turn_locked():
        await state.clear()
        await message.answer("Администратор уже закрыл приём действий. Исправление невозможно.")
        return

    if not new_text and not media_items:
        await message.answer(
            "Пожалуйста, отправьте новый текст действия и/или прикрепите скриншоты в одном сообщении."
        )
        return

    max_len = 1024 if media_items else 4000
    if len(new_text) > max_len:
        await message.answer(
            f"Превышен лимит символов ({len(new_text)} из {max_len}). Сократите текст и отправьте заново:"
        )
        return

    if len(media_items) > 10:
        await message.answer(
            f"Прикреплено слишком много скриншотов ({len(media_items)} из 10). Отправьте до 10 скриншотов за раз:"
        )
        return

    await state.update_data(edited_action_text=new_text, edited_media_items=media_items)
    await state.set_state(ParticipantStates.confirm_edit_text)

    await send_action_bundle(
        bot=bot,
        chat_id=message.chat.id,
        header_text="Новый вариант вашего действия:",
        action_text=new_text,
        media_items=media_items,
        reply_markup=confirm_kb("edit_action_yes", "cancel_inline"),
    )


async def _flush_media_group(
    key: tuple[int, str],
    state: FSMContext,
    bot: Bot,
    mode: str,
) -> None:
    await asyncio.sleep(0.8)
    entry = MEDIA_GROUP_BUFFER.pop(key, None)
    if not entry:
        return

    messages: list[Message] = sorted(entry["messages"], key=lambda m: m.message_id)
    first_msg = messages[0]
    text_parts = []
    media_items = []

    for m in messages:
        if m.caption and m.caption.strip():
            text_parts.append(m.caption.strip())
        elif m.text and m.text.strip():
            text_parts.append(m.text.strip())
        item = extract_media_item(m)
        if item:
            media_items.append(item)

    combined_text = "\n".join(text_parts).strip()

    if mode == "create":
        await _finalize_participant_action(first_msg, state, bot, combined_text, media_items)
    else:
        await _finalize_participant_edit(first_msg, state, bot, combined_text, media_items)


@router.message(F.text == "Совершить действие")
async def participant_make_action(message: Message, state: FSMContext, bot: Bot) -> None:
    user = await ensure_access(bot, message.from_user.id, message, require_role="participant")
    if not user:
        return

    if is_turn_locked():
        await message.answer("Администратор уже начал выполнение действий. Ввод заблокирован.")
        return

    if user["acted_this_turn"]:
        await message.answer(
            "Вы уже совершили действие в этом ходе. Повторное нажатие заблокировано.\n"
            "Если нужно поправить текст или скриншоты, используйте кнопку «Исправить действие»."
        )
        return

    await state.set_state(ParticipantStates.waiting_action_text)
    await message.answer(
        "Отправьте действие для вашей страны одним сообщением.\n"
        "Вы можете написать текст и сразу прикрепить к нему скриншоты армии, экономики или карты (до 10 скриншотов в одном сообщении; лимит текста — до 1024 символов со скриншотами или до 4000 без них):"
    )


@router.message(ParticipantStates.waiting_action_text)
async def process_participant_action(message: Message, state: FSMContext, bot: Bot) -> None:
    if message.media_group_id:
        key = (message.from_user.id, str(message.media_group_id))
        if key not in MEDIA_GROUP_BUFFER:
            MEDIA_GROUP_BUFFER[key] = {"messages": [message]}
            asyncio.create_task(_flush_media_group(key, state, bot, mode="create"))
        else:
            MEDIA_GROUP_BUFFER[key]["messages"].append(message)
        return

    raw_text = (message.caption if message.caption is not None else message.text) or ""
    text = raw_text.strip()
    media_item = extract_media_item(message)
    media_items = [media_item] if media_item else []

    await _finalize_participant_action(message, state, bot, text, media_items)


@router.message(F.text == "Исправить действие")
async def participant_edit_action(message: Message, state: FSMContext, bot: Bot) -> None:
    user = await ensure_access(bot, message.from_user.id, message, require_role="participant")
    if not user:
        return

    if is_turn_locked():
        await message.answer("Нельзя исправить действие: администратор уже нажал «Начать действия».")
        return

    with get_db() as conn:
        action_row = conn.execute(
            "SELECT action_text, media_json FROM actions WHERE user_id = ?", (user["user_id"],)
        ).fetchone()

    if not action_row:
        await message.answer("Вы ещё не совершили действие в этом ходе. Сначала нажмите «Совершить действие».")
        return

    media_items = parse_media_json(action_row["media_json"])
    await state.set_state(ParticipantStates.waiting_edit_text)

    await send_action_bundle(
        bot=bot,
        chat_id=message.chat.id,
        header_text="Текущее ваше действие:",
        action_text=action_row["action_text"] or "(без текста)",
        media_items=media_items,
    )
    await message.answer(
        "Отправьте новый текст действия и/или прикрепите новые скриншоты одним сообщением (до 10 скриншотов; лимит текста — до 1024 символов со скриншотами или до 4000 без них):"
    )


@router.message(ParticipantStates.waiting_edit_text)
async def process_participant_edit_text(message: Message, state: FSMContext, bot: Bot) -> None:
    if message.media_group_id:
        key = (message.from_user.id, str(message.media_group_id))
        if key not in MEDIA_GROUP_BUFFER:
            MEDIA_GROUP_BUFFER[key] = {"messages": [message]}
            asyncio.create_task(_flush_media_group(key, state, bot, mode="edit"))
        else:
            MEDIA_GROUP_BUFFER[key]["messages"].append(message)
        return

    raw_text = (message.caption if message.caption is not None else message.text) or ""
    new_text = raw_text.strip()
    media_item = extract_media_item(message)
    media_items = [media_item] if media_item else []

    await _finalize_participant_edit(message, state, bot, new_text, media_items)


@router.callback_query(ParticipantStates.confirm_edit_text, F.data == "edit_action_yes")
async def cb_confirm_edit_action(callback: CallbackQuery, state: FSMContext) -> None:
    if is_turn_locked():
        await state.clear()
        if callback.message:
            if callback.message.text:
                await callback.message.edit_text("Администратор уже закрыл приём действий. Изменения не сохранены.")
            else:
                await callback.message.answer("Администратор уже закрыл приём действий. Изменения не сохранены.")
        await callback.answer()
        return

    data = await state.get_data()
    new_text = data.get("edited_action_text", "")
    media_items = data.get("edited_media_items", [])
    user = get_user(callback.from_user.id)

    with get_db() as conn:
        conn.execute(
            "UPDATE actions SET action_text = ?, media_json = ?, country_id = ? WHERE user_id = ?",
            (
                new_text,
                json.dumps(media_items, ensure_ascii=False),
                user["country_id"],
                callback.from_user.id,
            ),
        )

    await state.clear()
    if callback.message:
        if callback.message.text:
            await callback.message.edit_text("Ваше действие успешно обновлено!")
        else:
            await callback.message.edit_reply_markup(reply_markup=None)
            await callback.message.answer("Ваше действие успешно обновлено!")
    await callback.answer()


@router.message(F.text == "Добавить админа")
async def admin_add_admin_prompt(message: Message, state: FSMContext, bot: Bot) -> None:
    user = await ensure_access(bot, message.from_user.id, message, require_role="admin")
    if not user:
        return

    await state.set_state(AdminStates.waiting_add_admin_username)
    await message.answer("Введите @username пользователя, которого нужно назначить администратором:")


@router.message(AdminStates.waiting_add_admin_username)
async def process_add_admin_username(message: Message, state: FSMContext, bot: Bot) -> None:
    if not is_admin_user(message.from_user.id, message.from_user.username):
        await state.clear()
        await message.answer("Недостаточно прав.")
        return

    if not message.text or not message.text.strip():
        await message.answer("Введите корректный @username:")
        return

    norm_uname = normalize_username(message.text)
    if not norm_uname:
        await message.answer("Некорректный @username. Введите @username ещё раз:")
        return

    target_id, actual_uname, fname = await resolve_user_by_username(bot, norm_uname)
    id_part = f" (ID: <code>{target_id}</code>)" if target_id else ""

    await state.update_data(
        new_admin_username=norm_uname,
        new_admin_actual_username=actual_uname or norm_uname,
        new_admin_id=target_id,
        new_admin_fname=fname,
    )
    await state.set_state(AdminStates.confirm_add_admin)
    await message.answer(
        f"Назначить пользователя <code>@{actual_uname or norm_uname}</code>{id_part} администратором?",
        parse_mode="HTML",
        reply_markup=confirm_kb("add_admin_yes", "cancel_inline"),
    )


@router.callback_query(AdminStates.confirm_add_admin, F.data == "add_admin_yes")
async def cb_confirm_add_admin(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not is_admin_user(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    data = await state.get_data()
    norm_uname = data.get("new_admin_username")
    actual_uname = data.get("new_admin_actual_username") or norm_uname
    target_id = data.get("new_admin_id")
    fname = data.get("new_admin_fname")

    if not norm_uname:
        await state.clear()
        await callback.message.edit_text("Username не указан.")
        await callback.answer()
        return

    if target_id is None:
        target_id, fetched_u, fetched_f = await resolve_user_by_username(bot, norm_uname)
        if fetched_u:
            actual_uname = fetched_u
        if fetched_f:
            fname = fetched_f

    with get_db() as conn:
        conn.execute("DELETE FROM banned_usernames WHERE username = ?", (norm_uname,))
        if target_id is not None:
            conn.execute(
                "INSERT OR IGNORE INTO admins (user_id, added_by) VALUES (?, ?)",
                (target_id, callback.from_user.id),
            )
            conn.execute(
                "DELETE FROM pending_admin_usernames WHERE username = ?",
                (norm_uname,),
            )
            conn.execute(
                """
                INSERT INTO users (user_id, username, full_name, role, country_id, is_banned)
                VALUES (?, ?, ?, 'admin', NULL, 0)
                ON CONFLICT(user_id) DO UPDATE SET
                    username = COALESCE(excluded.username, users.username),
                    full_name = COALESCE(excluded.full_name, users.full_name),
                    role = 'admin',
                    country_id = NULL,
                    is_banned = 0
                """,
                (target_id, actual_uname, fname),
            )
            conn.execute("DELETE FROM actions WHERE user_id = ?", (target_id,))
        else:
            conn.execute(
                "INSERT OR IGNORE INTO pending_admin_usernames (username, added_by) VALUES (?, ?)",
                (norm_uname, callback.from_user.id),
            )

    await state.clear()
    id_part = f" (ID: <code>{target_id}</code>)" if target_id else " (права активируются сразу при входе в бота)"
    await callback.message.edit_text(
        f"Пользователь <code>@{actual_uname}</code>{id_part} добавлен в администраторы.",
        parse_mode="HTML",
    )
    await callback.answer()

    if target_id is not None:
        try:
            await bot.send_message(
                target_id,
                "Вам выданы права администратора. Нажмите /start для открытия панели администратора.",
            )
        except Exception:
            pass


@router.message(F.text == "Удалить админа")
async def admin_remove_admin_prompt(message: Message, state: FSMContext, bot: Bot) -> None:
    user = await ensure_access(bot, message.from_user.id, message, require_role="admin")
    if not user:
        return

    await state.set_state(AdminStates.waiting_remove_admin_username)
    await message.answer("Введите @username администратора, которого нужно снять с должности:")


@router.message(AdminStates.waiting_remove_admin_username)
async def process_remove_admin_username(message: Message, state: FSMContext, bot: Bot) -> None:
    if not is_admin_user(message.from_user.id, message.from_user.username):
        await state.clear()
        await message.answer("Недостаточно прав.")
        return

    if not message.text or not message.text.strip():
        await message.answer("Введите корректный @username:")
        return

    norm_uname = normalize_username(message.text)
    if not norm_uname:
        await message.answer("Некорректный @username. Введите @username ещё раз:")
        return

    target_id, actual_uname, _ = await resolve_user_by_username(bot, norm_uname)
    if target_id == OWNER_ADMIN_ID:
        await message.answer("Нельзя снять владельца бота.")
        return

    id_part = f" (ID: <code>{target_id}</code>)" if target_id else ""
    await state.update_data(
        remove_admin_username=norm_uname,
        remove_admin_actual_username=actual_uname or norm_uname,
        remove_admin_id=target_id,
    )
    await state.set_state(AdminStates.confirm_remove_admin)
    await message.answer(
        f"Снять права администратора у пользователя <code>@{actual_uname or norm_uname}</code>{id_part}?",
        parse_mode="HTML",
        reply_markup=confirm_kb("remove_admin_yes", "cancel_inline"),
    )


@router.callback_query(AdminStates.confirm_remove_admin, F.data == "remove_admin_yes")
async def cb_confirm_remove_admin(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not is_admin_user(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    data = await state.get_data()
    norm_uname = data.get("remove_admin_username")
    actual_uname = data.get("remove_admin_actual_username") or norm_uname
    target_id = data.get("remove_admin_id")

    if not norm_uname:
        await state.clear()
        await callback.message.edit_text("Username не указан.")
        await callback.answer()
        return

    if target_id == OWNER_ADMIN_ID:
        await state.clear()
        await callback.message.edit_text("Нельзя снять владельца бота.")
        await callback.answer()
        return

    removed_ids = []
    with get_db() as conn:
        conn.execute("DELETE FROM pending_admin_usernames WHERE username = ?", (norm_uname,))
        matched = conn.execute(
            "SELECT user_id FROM users WHERE LOWER(username) = ?", (norm_uname,)
        ).fetchall()
        ids_to_strip = {r["user_id"] for r in matched}
        if target_id is not None:
            ids_to_strip.add(target_id)

        for uid in ids_to_strip:
            if uid == OWNER_ADMIN_ID:
                continue
            conn.execute("DELETE FROM admins WHERE user_id = ?", (uid,))
            conn.execute(
                "UPDATE users SET role = NULL WHERE user_id = ? AND role = 'admin'",
                (uid,),
            )
            removed_ids.append(uid)

    await state.clear()
    await callback.message.edit_text(
        f"Права администратора у пользователя <code>@{actual_uname}</code> сняты.",
        parse_mode="HTML",
    )
    await callback.answer()

    for uid in removed_ids:
        try:
            await bot.send_message(
                uid,
                "Ваши права администратора были сняты. Нажмите /start для входа.",
                reply_markup=ReplyKeyboardRemove(),
            )
        except Exception:
            pass


@router.message(F.text == "Создать страну")
async def admin_create_country(message: Message, state: FSMContext, bot: Bot) -> None:
    user = await ensure_access(bot, message.from_user.id, message, require_role="admin")
    if not user:
        return

    await state.set_state(AdminStates.waiting_new_country_name)
    await message.answer("Введите название новой страны:")


@router.message(AdminStates.waiting_new_country_name)
async def process_new_country_name(message: Message, state: FSMContext) -> None:
    if not message.text or not message.text.strip():
        await message.answer("Название не может быть пустым. Введите название страны:")
        return

    name = message.text.strip()
    await state.update_data(new_country_name=name)
    await state.set_state(AdminStates.confirm_new_country)
    await message.answer(
        f"Создать страну <b>{name}</b>?",
        parse_mode="HTML",
        reply_markup=confirm_kb("create_country_yes", "cancel_inline"),
    )


@router.callback_query(AdminStates.confirm_new_country, F.data == "create_country_yes")
async def cb_confirm_create_country(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin_user(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    data = await state.get_data()
    name = data.get("new_country_name")
    try:
        with get_db() as conn:
            conn.execute("INSERT INTO countries (name) VALUES (?)", (name,))
        await callback.message.edit_text(f"Страна <b>{name}</b> добавлена в список.", parse_mode="HTML")
    except sqlite3.IntegrityError:
        await callback.message.edit_text(f"Страна «{name}» уже существует в списке.")
    await state.clear()
    await callback.answer()


@router.message(F.text == "Изменить страну")
async def admin_edit_country(message: Message, bot: Bot) -> None:
    user = await ensure_access(bot, message.from_user.id, message, require_role="admin")
    if not user:
        return

    countries = get_all_countries()
    if not countries:
        await message.answer("Список стран пуст.")
        return

    await message.answer(
        "Выберите страну, которую хотите переименовать:",
        reply_markup=countries_inline_kb("adm_edit_c"),
    )


@router.callback_query(F.data.startswith("adm_edit_c:"))
async def cb_adm_edit_country_select(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin_user(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    country_id = int(callback.data.split(":")[1])
    old_name = get_country_name(country_id)
    if not old_name:
        await callback.answer("Страна не найдена.", show_alert=True)
        return

    await state.update_data(edit_country_id=country_id, old_country_name=old_name)
    await state.set_state(AdminStates.waiting_rename_country_text)
    await callback.message.edit_text(f"Введите новое название для страны <b>{old_name}</b>:", parse_mode="HTML")
    await callback.answer()


@router.message(AdminStates.waiting_rename_country_text)
async def process_rename_country_text(message: Message, state: FSMContext) -> None:
    if not message.text or not message.text.strip():
        await message.answer("Введите корректное название:")
        return

    new_name = message.text.strip()
    data = await state.get_data()
    old_name = data.get("old_country_name")
    await state.update_data(new_country_name=new_name)
    await state.set_state(AdminStates.confirm_rename_country)
    await message.answer(
        f"Изменить название <b>{old_name}</b> → <b>{new_name}</b>?",
        parse_mode="HTML",
        reply_markup=confirm_kb("rename_country_yes", "cancel_inline"),
    )


@router.callback_query(AdminStates.confirm_rename_country, F.data == "rename_country_yes")
async def cb_confirm_rename_country(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin_user(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    data = await state.get_data()
    country_id = data.get("edit_country_id")
    new_name = data.get("new_country_name")

    try:
        with get_db() as conn:
            conn.execute("UPDATE countries SET name = ? WHERE id = ?", (new_name, country_id))
        await callback.message.edit_text(
            f"Название страны обновлено на <b>{new_name}</b> (профили участников обновлены автоматически).",
            parse_mode="HTML",
        )
    except sqlite3.IntegrityError:
        await callback.message.edit_text(f"Страна с названием «{new_name}» уже существует.")
    await state.clear()
    await callback.answer()


@router.message(F.text == "Удалить страну")
async def admin_delete_country(message: Message, bot: Bot) -> None:
    user = await ensure_access(bot, message.from_user.id, message, require_role="admin")
    if not user:
        return

    countries = get_all_countries()
    if not countries:
        await message.answer("Список стран пуст.")
        return

    await message.answer(
        "Выберите страну для удаления:",
        reply_markup=countries_inline_kb("adm_del_c"),
    )


@router.callback_query(F.data.startswith("adm_del_c:"))
async def cb_adm_delete_country_select(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin_user(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    country_id = int(callback.data.split(":")[1])
    name = get_country_name(country_id)
    if not name:
        await callback.answer("Страна не найдена.", show_alert=True)
        return

    await state.update_data(del_country_id=country_id, del_country_name=name)
    await state.set_state(AdminStates.confirm_delete_country)
    await callback.message.edit_text(
        f"Удалить страну <b>{name}</b>?\n"
        "У всех участников этой страны очистится профиль, и им потребуется выбрать новую страну.",
        parse_mode="HTML",
        reply_markup=confirm_kb("del_country_yes", "cancel_inline"),
    )
    await callback.answer()


@router.callback_query(AdminStates.confirm_delete_country, F.data == "del_country_yes")
async def cb_confirm_delete_country(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not is_admin_user(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    data = await state.get_data()
    country_id = data.get("del_country_id")
    name = data.get("del_country_name")

    with get_db() as conn:
        affected_users = conn.execute(
            "SELECT user_id FROM users WHERE country_id = ? AND role = 'participant'",
            (country_id,),
        ).fetchall()
        conn.execute("UPDATE users SET country_id = NULL WHERE country_id = ?", (country_id,))
        conn.execute("DELETE FROM actions WHERE country_id = ?", (country_id,))
        conn.execute("DELETE FROM countries WHERE id = ?", (country_id,))

    await state.clear()
    await callback.message.edit_text(f"Страна <b>{name}</b> удалена.", parse_mode="HTML")
    await callback.answer()

    remaining_countries = get_all_countries()
    for row in affected_users:
        try:
            if remaining_countries:
                await bot.send_message(
                    row["user_id"],
                    f"Ваша страна ({name}) была удалена администратором.\n"
                    "В принудительном порядке выберите новую страну для продолжения игры:",
                    reply_markup=countries_inline_kb("force_country"),
                )
            else:
                await bot.send_message(
                    row["user_id"],
                    f"Ваша страна ({name}) была удалена администратором. Ожидайте добавления новых стран.",
                )
        except Exception:
            pass


@router.message(F.text == "Список юзеров")
async def admin_view_users(message: Message, bot: Bot) -> None:
    user = await ensure_access(bot, message.from_user.id, message, require_role="admin")
    if not user:
        return

    with get_db() as conn:
        admin_id_rows = conn.execute("SELECT user_id FROM admins").fetchall()
        admin_ids = {r["user_id"] for r in admin_id_rows}
        admin_ids.update(INITIAL_ADMIN_IDS)

        pending_admin_rows = conn.execute(
            "SELECT username FROM pending_admin_usernames ORDER BY username ASC"
        ).fetchall()
        pending_admin_unames = [r["username"] for r in pending_admin_rows]

        user_rows = conn.execute(
            """
            SELECT u.*, c.name AS country_name
            FROM users u
            LEFT JOIN countries c ON u.country_id = c.id
            WHERE u.role IS NOT NULL OR u.is_banned = 1
            ORDER BY u.user_id ASC
            """
        ).fetchall()

    users_by_id = {r["user_id"]: r for r in user_rows}
    all_ids_ordered = list(dict.fromkeys(list(admin_ids) + [r["user_id"] for r in user_rows]))

    admin_lines = []
    regular_lines = []
    shown_admin_unames = set()

    for uid in all_ids_ordered:
        urow = users_by_id.get(uid)
        uname = urow["username"] if urow else None
        fname = urow["full_name"] if urow else None
        if not uname:
            fetched_uname, fetched_fname = await sync_user_tg_info(bot, uid)
            if fetched_uname:
                uname = fetched_uname
            if fetched_fname:
                fname = fetched_fname

        ref = f"{uid} (@{uname})" if uname else (f"{uid} ({fname})" if fname else f"{uid}")

        if uid in admin_ids:
            if uname:
                shown_admin_unames.add(normalize_username(uname))
            owner_tag = " (владелец)" if uid == OWNER_ADMIN_ID else ""
            admin_lines.append(f"Администратор - {ref} – —{owner_tag}")
        elif urow:
            country_str = urow["country_name"] or "Не выбрана"
            ban_mark = " [ЗАБЛОКИРОВАН]" if check_user_banned(urow, uname) else ""
            regular_lines.append(f"Участник - {ref} – {country_str}{ban_mark}")

    for puname in pending_admin_unames:
        if puname not in shown_admin_unames:
            admin_lines.append(f"Администратор - @{puname} – — (ожидает входа)")

    if not admin_lines and not regular_lines:
        await message.answer("Пользователей пока нет.")
        return

    lines = ["Список пользователей:\n"] + admin_lines + regular_lines
    full_text = "\n".join(lines)
    for i in range(0, len(full_text), 4000):
        await message.answer(full_text[i : i + 4000])


@router.message(F.text == "Забанить игрока")
async def admin_ban_prompt(message: Message, state: FSMContext, bot: Bot) -> None:
    user = await ensure_access(bot, message.from_user.id, message, require_role="admin")
    if not user:
        return

    await state.set_state(AdminStates.waiting_ban_username)
    await message.answer("Введите @username участника, которого нужно заблокировать:")


@router.message(AdminStates.waiting_ban_username)
async def process_ban_username(message: Message, state: FSMContext) -> None:
    if not message.text or not message.text.strip():
        await message.answer("Введите корректный @username:")
        return

    uname = normalize_username(message.text)
    if not uname:
        await message.answer("Некорректный @username. Введите @username ещё раз:")
        return

    with get_db() as conn:
        matched = conn.execute(
            "SELECT user_id FROM users WHERE LOWER(username) = ?", (uname,)
        ).fetchall()
        pending_adm = conn.execute(
            "SELECT 1 FROM pending_admin_usernames WHERE username = ?", (uname,)
        ).fetchone()
    if any(is_admin_user(r["user_id"], uname) for r in matched) or pending_adm is not None:
        await message.answer("Нельзя заблокировать администратора.")
        return

    await state.update_data(target_username=uname)
    await state.set_state(AdminStates.confirm_ban)
    await message.answer(
        f"Заблокировать пользователя <code>@{uname}</code>?",
        parse_mode="HTML",
        reply_markup=confirm_kb("ban_user_yes", "cancel_inline"),
    )


@router.callback_query(AdminStates.confirm_ban, F.data == "ban_user_yes")
async def cb_confirm_ban(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin_user(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    data = await state.get_data()
    uname = data.get("target_username")
    if not uname:
        await state.clear()
        await callback.message.edit_text("Username не указан.")
        await callback.answer()
        return

    with get_db() as conn:
        matched = conn.execute(
            "SELECT user_id FROM users WHERE LOWER(username) = ?", (uname,)
        ).fetchall()
        pending_adm = conn.execute(
            "SELECT 1 FROM pending_admin_usernames WHERE username = ?", (uname,)
        ).fetchone()
        if any(is_admin_user(r["user_id"], uname) for r in matched) or pending_adm is not None:
            await state.clear()
            await callback.message.edit_text("Нельзя заблокировать администратора.")
            await callback.answer()
            return

        conn.execute(
            "INSERT OR IGNORE INTO banned_usernames (username) VALUES (?)", (uname,)
        )
        conn.execute(
            "UPDATE users SET is_banned = 1 WHERE LOWER(username) = ?", (uname,)
        )

    await state.clear()
    await callback.message.edit_text(f"Пользователь <code>@{uname}</code> заблокирован.", parse_mode="HTML")
    await callback.answer()


@router.message(F.text == "Разбанить игрока")
async def admin_unban_prompt(message: Message, state: FSMContext, bot: Bot) -> None:
    user = await ensure_access(bot, message.from_user.id, message, require_role="admin")
    if not user:
        return

    await state.set_state(AdminStates.waiting_unban_username)
    await message.answer("Введите @username участника, которого нужно разблокировать:")


@router.message(AdminStates.waiting_unban_username)
async def process_unban_username(message: Message, state: FSMContext) -> None:
    if not message.text or not message.text.strip():
        await message.answer("Введите корректный @username:")
        return

    uname = normalize_username(message.text)
    if not uname:
        await message.answer("Некорректный @username. Введите @username ещё раз:")
        return

    await state.update_data(target_username=uname)
    await state.set_state(AdminStates.confirm_unban)
    await message.answer(
        f"Разблокировать пользователя <code>@{uname}</code>?",
        parse_mode="HTML",
        reply_markup=confirm_kb("unban_user_yes", "cancel_inline"),
    )


@router.callback_query(AdminStates.confirm_unban, F.data == "unban_user_yes")
async def cb_confirm_unban(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin_user(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    data = await state.get_data()
    uname = data.get("target_username")
    if not uname:
        await state.clear()
        await callback.message.edit_text("Username не указан.")
        await callback.answer()
        return

    with get_db() as conn:
        conn.execute("DELETE FROM banned_usernames WHERE username = ?", (uname,))
        conn.execute("UPDATE users SET is_banned = 0 WHERE LOWER(username) = ?", (uname,))

    await state.clear()
    await callback.message.edit_text(f"Пользователь <code>@{uname}</code> разблокирован.", parse_mode="HTML")
    await callback.answer()


@router.message(F.text == "Удалить юзера")
async def admin_delete_user_prompt(message: Message, state: FSMContext, bot: Bot) -> None:
    user = await ensure_access(bot, message.from_user.id, message, require_role="admin")
    if not user:
        return

    await state.set_state(AdminStates.waiting_delete_user)
    await message.answer(
        "Введите Telegram ID или @username пользователя, которого нужно полностью удалить из бота:"
    )


@router.message(AdminStates.waiting_delete_user)
async def process_delete_user_input(message: Message, state: FSMContext) -> None:
    if not message.text or not message.text.strip():
        await message.answer("Введите корректный Telegram ID или @username:")
        return

    raw = message.text.strip()
    if raw.isdigit():
        target_id = int(raw)
        if target_id == OWNER_ADMIN_ID:
            await message.answer("Нельзя удалить владельца бота.")
            return
        with get_db() as conn:
            urow = conn.execute(
                "SELECT user_id, username FROM users WHERE user_id = ?", (target_id,)
            ).fetchone()
        label = f"ID <code>{target_id}</code>" + (
            f" (<code>@{urow['username']}</code>)" if urow and urow["username"] else ""
        )
        await state.update_data(del_mode="id", del_user_id=target_id, del_username=None)
    else:
        uname = normalize_username(raw)
        if not uname:
            await message.answer("Некорректный ввод. Введите Telegram ID или @username:")
            return
        with get_db() as conn:
            mrows = conn.execute(
                "SELECT user_id FROM users WHERE LOWER(username) = ?", (uname,)
            ).fetchall()
        if any(r["user_id"] == OWNER_ADMIN_ID for r in mrows):
            await message.answer("Нельзя удалить владельца бота.")
            return
        label = f"<code>@{uname}</code>"
        await state.update_data(del_mode="username", del_user_id=None, del_username=uname)

    await state.set_state(AdminStates.confirm_delete_user)
    await message.answer(
        f"Полностью удалить все данные пользователя {label} из бота?",
        parse_mode="HTML",
        reply_markup=confirm_kb("del_user_yes", "cancel_inline"),
    )


@router.callback_query(AdminStates.confirm_delete_user, F.data == "del_user_yes")
async def cb_confirm_delete_user(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin_user(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    data = await state.get_data()
    mode = data.get("del_mode")
    target_id = data.get("del_user_id")
    uname = data.get("del_username")

    with get_db() as conn:
        if mode == "id" and target_id is not None:
            if target_id == OWNER_ADMIN_ID:
                await state.clear()
                await callback.message.edit_text("Нельзя удалить владельца бота.")
                await callback.answer()
                return
            urow = conn.execute(
                "SELECT username FROM users WHERE user_id = ?", (target_id,)
            ).fetchone()
            conn.execute("DELETE FROM actions WHERE user_id = ?", (target_id,))
            conn.execute("DELETE FROM admins WHERE user_id = ?", (target_id,))
            conn.execute("DELETE FROM users WHERE user_id = ?", (target_id,))
            if urow and urow["username"]:
                norm_u = normalize_username(urow["username"])
                conn.execute("DELETE FROM banned_usernames WHERE username = ?", (norm_u,))
                conn.execute("DELETE FROM pending_admin_usernames WHERE username = ?", (norm_u,))
            msg = f"Все данные пользователя с ID <code>{target_id}</code> полностью удалены из бота."
        elif mode == "username" and uname:
            mrows = conn.execute(
                "SELECT user_id FROM users WHERE LOWER(username) = ?", (uname,)
            ).fetchall()
            for r in mrows:
                uid = r["user_id"]
                if uid == OWNER_ADMIN_ID:
                    continue
                conn.execute("DELETE FROM actions WHERE user_id = ?", (uid,))
                conn.execute("DELETE FROM admins WHERE user_id = ?", (uid,))
                conn.execute("DELETE FROM users WHERE user_id = ?", (uid,))
            conn.execute("DELETE FROM banned_usernames WHERE username = ?", (uname,))
            conn.execute("DELETE FROM pending_admin_usernames WHERE username = ?", (uname,))
            msg = f"Все данные пользователя <code>@{uname}</code> полностью удалены из бота."
        else:
            msg = "Данные для удаления не найдены."

    await state.clear()
    await callback.message.edit_text(msg, parse_mode="HTML")
    await callback.answer()


@router.message(F.text == "Начать действия")
async def admin_start_execution_prompt(message: Message, state: FSMContext, bot: Bot) -> None:
    user = await ensure_access(bot, message.from_user.id, message, require_role="admin")
    if not user:
        return

    if not is_turn_locked():
        await state.set_state(AdminStates.confirm_start_execution)
        await message.answer(
            "Начать выполнение действий?\n"
            "Кнопки «Совершить действие», «Исправить действие» и «Сменить страну» у участников будут заблокированы, а список действий выведется по странам.",
            reply_markup=confirm_kb("start_exec_yes", "cancel_inline"),
        )
    else:
        await state.set_state(AdminStates.confirm_unlock_execution)
        await message.answer(
            "Действия сейчас заблокированы.\n"
            "Разблокировать кнопки «Совершить действие», «Исправить действие» и «Сменить страну» у участников без начала нового хода?",
            reply_markup=confirm_kb("unlock_exec_yes", "cancel_inline"),
        )


@router.callback_query(AdminStates.confirm_start_execution, F.data == "start_exec_yes")
async def cb_confirm_start_execution(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    if not is_admin_user(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    set_setting("turn_locked", "1")
    await state.clear()

    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT a.action_text, a.media_json, c.name AS country_name, c.id AS country_id,
                   u.user_id, u.username
            FROM actions a
            JOIN countries c ON a.country_id = c.id
            JOIN users u ON a.user_id = u.user_id
            ORDER BY c.id ASC, a.id ASC
            """
        ).fetchall()

    await callback.message.edit_text(
        "Приём действий закрыт! Кнопки участников заблокированы.\nНиже приведён список действий по странам:"
    )
    await callback.answer()

    if not rows:
        await callback.message.answer("В этом ходе участники не отправили ни одного действия.")
        return

    for r in rows:
        user_ref = f"{r['user_id']} (@{r['username']})" if r["username"] else f"{r['user_id']}"
        header = f"{user_ref} – {r['country_name']}"
        media_items = parse_media_json(r["media_json"])
        await send_action_bundle(
            bot=bot,
            chat_id=callback.message.chat.id,
            header_text=header,
            action_text=r["action_text"] or "",
            media_items=media_items,
        )
        await asyncio.sleep(0.08)


@router.callback_query(AdminStates.confirm_unlock_execution, F.data == "unlock_exec_yes")
async def cb_confirm_unlock_execution(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin_user(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    set_setting("turn_locked", "0")
    await state.clear()

    await callback.message.edit_text(
        "Кнопки участников («Совершить действие», «Исправить действие», «Сменить страну») разблокированы без начала нового хода."
    )
    await callback.answer()


@router.message(F.text == "Новый ход")
async def admin_new_turn_prompt(message: Message, state: FSMContext, bot: Bot) -> None:
    user = await ensure_access(bot, message.from_user.id, message, require_role="admin")
    if not user:
        return

    await state.set_state(AdminStates.confirm_new_turn)
    await message.answer(
        "Объявить новый ход?\n"
        "Все текущие действия участников будут полностью очищены, а кнопки действий и смены страны разблокируются.",
        reply_markup=confirm_kb("new_turn_yes", "cancel_inline"),
    )


@router.callback_query(AdminStates.confirm_new_turn, F.data == "new_turn_yes")
async def cb_confirm_new_turn(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin_user(callback.from_user.id, callback.from_user.username):
        await callback.answer("Недостаточно прав.", show_alert=True)
        return

    with get_db() as conn:
        conn.execute("DELETE FROM actions")
        conn.execute("UPDATE users SET acted_this_turn = 0, changed_country_this_turn = 0")
    set_setting("turn_locked", "0")

    await state.clear()
    await callback.message.edit_text(
        "Новый ход начат! Список действий очищен, участники снова могут выбирать страну и совершать действия."
    )
    await callback.answer()


@router.callback_query(F.data == "cancel_inline")
async def cb_cancel_inline(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if callback.message:
        if callback.message.text:
            await callback.message.edit_text("Действие отменено.")
        else:
            await callback.message.edit_reply_markup(reply_markup=None)
            await callback.message.answer("Действие отменено.")
    await callback.answer()


@router.message()
async def fallback_handler(message: Message, bot: Bot) -> None:
    user = get_user(message.from_user.id)
    if check_user_banned(user, message.from_user.username):
        await message.answer("Вы заблокированы администратором и не можете пользоваться ботом.")
        return

    if user and user["role"] == "participant" and user["country_id"] is None:
        await ensure_access(bot, message.from_user.id, message, require_role="participant")
        return

    if is_admin_user(message.from_user.id, message.from_user.username):
        await message.answer("Выберите действие на клавиатуре администратора:", reply_markup=admin_menu_kb())
        return

    if user and user["role"] == "participant":
        if user["acted_this_turn"] and not is_turn_locked():
            await message.answer(
                "Ваше действие в этом ходе уже принято. Последующие сообщения не учитываются до следующего хода.",
                reply_markup=participant_menu_kb(),
            )
        else:
            await message.answer("Используйте кнопки меню для управления ходом.", reply_markup=participant_menu_kb())
        return

    await message.answer("Нажмите /start для входа в бота.", reply_markup=ReplyKeyboardRemove())


async def main() -> None:
    init_db()
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
