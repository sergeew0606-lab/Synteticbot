import asyncio
import os
import re
import uuid
from datetime import date, datetime, timedelta, timezone

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    ErrorEvent,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

import config
from db import Database
from security import verify_password

router = Router(name="app")
dp = Dispatcher()
_db: Database | None = None


def get_db() -> Database:
    global _db
    if _db is None:
        _db = Database()
    return _db


def is_admin(user_id: int) -> bool:
    return config.is_admin(user_id)


GUEST_TEXT = (
    "Здравствуй пользователь нашего клиента\n"
    "Выбери: зарегистрироваться или войти в аккаунт"
)
MEMBER_TEXT = (
    "Здравствуй пользователь нашего клиента\n"
    "Выбери: зарегистрироваться или войти в аккаунт"
)
MENU_TEXT = (
    "Здраствуй добро пожаловать в Syntetic Client | Legit 26.2 fabric\n"
    "что вы хотите сделать?"
)

NICKNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,32}$")
FOREVER_DATE = date(2044, 12, 31)
SESSION_DAYS = 2

DURATIONS: list[dict] = [
    {"label": "1 месяц", "kind": "paid", "days": 30, "price": 59},
    {"label": "1 год", "kind": "paid", "days": 365, "price": 79},
    {"label": "навсегда", "kind": "forever", "days": None, "price": 129},
    {"label": "бета (доп. к подписке)", "kind": "beta", "days": None, "price": 249},
]

LAST4_RE = re.compile(r"^\d{4}$")


BETA_KINDS = {"beta", "beta_mid", "beta_high"}
PAID_KINDS = {"paid", "forever"}


def has_active_paid_subscription(user: dict | None) -> bool:
    sub = (user or {}).get("subscription")
    if not isinstance(sub, dict):
        return False
    kind = sub.get("kind")
    if kind not in PAID_KINDS:
        return False
    if kind == "forever":
        return True
    try:
        return date.fromisoformat(sub.get("until")) >= date.today()
    except Exception:
        return False


def is_beta_subscription(user: dict | None) -> bool:
    sub = (user or {}).get("subscription")
    if not isinstance(sub, dict):
        return False
    return sub.get("kind") in BETA_KINDS


def has_client_access(user: dict | None) -> bool:
    return has_active_paid_subscription(user) or is_beta_subscription(user)


def grant_subscription(user: dict, duration: dict) -> dict:
    """Выдать/продлить подписку на срок из тарифа (бета — доп. опция поверх платной)."""
    current = user.get("subscription")
    current_until = current.get("until") if isinstance(current, dict) else None
    if duration["kind"] == "beta":
        until = FOREVER_DATE
    elif duration["days"] is None:
        until = FOREVER_DATE
    else:
        until = compute_until(int(duration["days"]), current_until)
    return {
        "kind": duration["kind"],
        "label": duration["label"],
        "until": until.isoformat(),
    }


def compute_until(days: int | None, current_until: str | None = None) -> date:
    if days is None:
        return FOREVER_DATE
    base = date.today()
    try:
        cur = date.fromisoformat(current_until)
        if cur > base:
            base = cur
    except Exception:
        pass
    if base >= FOREVER_DATE:
        return FOREVER_DATE
    return base + timedelta(days=days)


class Registration(StatesGroup):
    nickname = State()
    password = State()


class Login(StatesGroup):
    nickname = State()
    password = State()


class PaymentProof(StatesGroup):
    screenshot = State()


class AdminCheckPayment(StatesGroup):
    nickname = State()


class LoaderUpload(StatesGroup):
    beta = State()


def guest_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="📝 Регистрация"), KeyboardButton(text="🔑 Вход в аккаунт")],
        ],
        resize_keyboard=True,
    )


def login_keyboard() -> ReplyKeyboardMarkup:
    return guest_keyboard()


def menu_keyboard(admin: bool = False) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text="🛒 Купить подписку"), KeyboardButton(text="📥 Скачать клиент")],
        [KeyboardButton(text="👤 Профиль")],
    ]
    if admin:
        rows.append([KeyboardButton(text="🛠 Админ-панель"), KeyboardButton(text="🚪 Выйти")])
    else:
        rows.append([KeyboardButton(text="🚪 Выйти")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def admin_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="💳 Проверить оплату"), KeyboardButton(text="🚫 Заблокировать")],
            [KeyboardButton(text="✅ Разблокировать"), KeyboardButton(text="📋 Пароли")],
            [KeyboardButton(text="👥 Пользователи"), KeyboardButton(text="🎁 Выдать подписку")],
            [KeyboardButton(text="🔄 Сбросить HWID"), KeyboardButton(text="📢 Отправить всем")],
            [KeyboardButton(text="🥽 Beta лоудер"), KeyboardButton(text="🔙 Назад")],
        ],
        resize_keyboard=True,
    )


def users_keyboard(users: dict, show_blocked: bool) -> InlineKeyboardMarkup:
    buttons = []
    for uid, u in sorted(users.items(), key=lambda kv: (kv[1] or {}).get("nickname") or ""):
        if not isinstance(u, dict):
            continue
        if bool(u.get("blocked")) != show_blocked:
            continue
        label = u.get("nickname") or str(uid)
        prefix = "🚫" if show_blocked else "🔸"
        cb = f"ubk:{uid}" if show_blocked else f"blk:{uid}"
        buttons.append(InlineKeyboardButton(text=f"{prefix} {label}", callback_data=cb))
    if not buttons:
        return InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="пусто", callback_data="adm:none")]]
        )
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def subscription_text(user: dict) -> str:
    sub = user.get("subscription")
    if not isinstance(sub, dict):
        return "подписка: нет"
    kind = sub.get("kind")
    until = None
    try:
        until = date.fromisoformat(sub.get("until"))
    except Exception:
        pass
    if kind in BETA_KINDS:
        return "подписка: бета (доп. к подписке, навсегда)"
    if kind == "forever":
        return "подписка: навсегда"
    if kind == "paid" and until is not None and until >= date.today():
        return f"подписка до: {until.strftime('%d.%m.%Y')}"
    return "подписка: нет"


def profile_text(user: dict) -> str:
    registered = user.get("registered_at") or ""
    reg_disp = "—"
    try:
        reg_disp = datetime.fromisoformat(registered.replace("Z", "+00:00")).strftime("%d.%m.%Y")
    except Exception:
        pass
    username = user.get("username")
    hwid = user.get("hwid")
    lines = [
        "👤 Профиль",
        "",
        f"никнейм: {user.get('nickname') or '—'}",
        f"UID: {user.get('uid')}" if user.get("uid") else "UID: —",
        f"username: @{username}" if username else "username: нет",
        f"дата регистрации: {reg_disp}",
    ]
    lines.append(f"HWID: {hwid}" if hwid else "HWID: нет")
    if is_beta_subscription(user):
        lines.append("роль: бета")
    lines.append("")
    lines.append(subscription_text(user))
    return "\n".join(lines)


def _session_expired(user: dict) -> bool:
    login_at = user.get("login_at")
    if not login_at:
        return False
    try:
        ts = datetime.fromisoformat(login_at.replace("Z", "+00:00"))
    except Exception:
        return True
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - ts > timedelta(days=SESSION_DAYS)


async def should_stop(message: Message, state: FSMContext | None = None) -> bool:
    db = get_db()
    user = await db.get_user(message.from_user.id)
    if not user:
        return False
    if user.get("blocked"):
        await message.answer("⛔ Вы заблокированы.")
        return True
    if user.get("logged_in"):
        if _session_expired(user):
            await db.patch_user(message.from_user.id, {"logged_in": False, "login_at": None})
            if state is not None:
                await state.set_state(Login.nickname)
            await message.answer(
                f"⏳ Прошло {SESSION_DAYS} дня — сессия сброшена.\n"
                "Введи свой никнейм, чтобы войти заново.",
                reply_markup=login_keyboard(),
            )
            return True
        await db.patch_user(
            message.from_user.id, {"login_at": datetime.now(timezone.utc).isoformat()}
        )
    return False


async def is_blocked(message: Message, state: FSMContext | None = None) -> bool:
    return await should_stop(message, state)


async def next_uid() -> int:
    users = await get_db().list_users()
    used = [int(u.get("uid")) for u in users.values() if isinstance(u, dict) and u.get("uid")]
    return (max(used) if used else 0) + 1


async def backfill_user_ids() -> None:
    db = get_db()
    users = await db.list_users()
    missing = [
        int(raw_id)
        for raw_id, u in users.items()
        if isinstance(u, dict) and not u.get("user_id")
    ]
    for user_id in missing:
        try:
            await db.ensure_user_id(user_id)
        except Exception:
            continue
    if missing:
        print(f"backfill: проставлен user_id для {len(missing)} аккаунтов")


async def backfill_uids() -> None:
    db = get_db()
    users = await db.list_users()
    missing = [
        (int(raw_id), u)
        for raw_id, u in users.items()
        if isinstance(u, dict) and not u.get("uid") and str(raw_id).lstrip("-").isdigit()
    ]
    if not missing:
        return
    used = [int(u.get("uid")) for u in users.values() if isinstance(u, dict) and u.get("uid")]
    counter = max(used) if used else 0
    missing.sort(key=lambda kv: kv[1].get("registered_at") or "")
    for raw_id, _user in missing:
        counter += 1
        await db.patch_user(raw_id, {"uid": counter})
    print(f"backfill: назначен UID для {len(missing)} аккаунтов")


async def backfill_subscriptions() -> None:
    """Привести старые типы подписок (beta_mid/beta_high, forever) к новой схеме."""
    db = get_db()
    users = await db.list_users()
    fixed = 0
    for raw_id, u in users.items():
        if not isinstance(u, dict):
            continue
        sub = u.get("subscription")
        if not isinstance(sub, dict):
            continue
        kind = sub.get("kind")
        until_raw = sub.get("until")
        try:
            until = date.fromisoformat(until_raw)
        except Exception:
            until = None
        new_sub = None
        if kind in ("beta_mid", "beta_high"):
            new_sub = {"kind": "beta", "label": "бета", "until": FOREVER_DATE.isoformat()}
        elif kind == "forever" and (until is None or until < date.today()):
            new_sub = {"kind": "forever", "label": "навсегда", "until": FOREVER_DATE.isoformat()}
        if new_sub is not None:
            try:
                await db.patch_user(int(raw_id), {"subscription": new_sub})
                fixed += 1
            except Exception as exc:
                print(f"backfill subscription {raw_id}: {exc}")
    if fixed:
        print(f"backfill: восстановлено/нормализовано подписок: {fixed}")


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    if await should_stop(message, state):
        return
    user = await get_db().get_user(message.from_user.id)
    if not user:
        await message.answer(GUEST_TEXT, reply_markup=guest_keyboard())
        return
    if not user.get("logged_in"):
        await message.answer(MEMBER_TEXT, reply_markup=login_keyboard())
        return
    await message.answer(MENU_TEXT, reply_markup=menu_keyboard(is_admin(message.from_user.id)))


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(
        "/start — главное меню\n"
        "/register — регистрация\n"
        "/profile — твой профиль\n"
        "/help — эта справка"
    )


# ------------------------- регистрация -------------------------

@router.message(Command("register"))
@router.message(F.text == "📝 Регистрация")
async def start_registration(message: Message, state: FSMContext) -> None:
    if await is_blocked(message):
        return
    if await get_db().get_user(message.from_user.id):
        await message.answer("Ты уже зарегистрирован ✅")
        return
    await state.set_state(Registration.nickname)
    await message.answer("Придумай никнейм:\n3–32 символа, только латиница, цифры и _")


@router.message(Registration.nickname, F.text)
async def got_nickname(message: Message, state: FSMContext) -> None:
    nickname = message.text.strip()
    if not NICKNAME_RE.fullmatch(nickname):
        await message.answer(
            "Никнейм не подходит. Нужно 3–32 символа: латиница, цифры, _. Попробуй ещё раз."
        )
        return
    if await get_db().find_by_nickname(nickname):
        await message.answer("Этот никнейм уже занят. Придумай другой.")
        return
    await state.update_data(nickname=nickname)
    await state.set_state(Registration.password)
    await message.answer(
        "Придумай пароль:\nот 6 до 64 символов, только английские символы (латиница, цифры, символы).\n\n"
        "⚠️ Отправь его одним сообщением — я сразу удалю его из чата, "
        "в базе будет храниться как есть, чтобы можно было восстановить аккаунт."
    )


@router.message(Registration.password, F.text)
async def got_password(message: Message, state: FSMContext) -> None:
    password = (message.text or "").replace(" ", "")
    if not password:
        await message.answer("Пароль не может быть пустым. Придумай другой.")
        return
    if not 6 <= len(password) <= 64:
        await message.answer("Пароль должен быть от 6 до 64 символов. Попробуй ещё раз.")
        return
    if not all(" " <= ch <= "~" for ch in password):
        await message.answer(
            "Пароль должен быть на английском (латиница, цифры и символы), без русских букв. Попробуй ещё раз."
        )
        return
    data = await state.get_data()
    try:
        await message.delete()
    except Exception:
        pass

    uid_number = await next_uid()
    await get_db().create_user(
        user_id=message.from_user.id,
        nickname=data["nickname"],
        password=password,
        uid=uid_number,
        username=message.from_user.username,
        first_name=message.from_user.first_name,
    )
    await state.clear()
    await message.answer(
        f"Готово! Аккаунт создан ✅\n"
        f"Никнейм: {data['nickname']}\n"
        f"UID: {uid_number}\n"
        f"Пароль: {password}\n\n"
        "Сохрани его — с ним можно восстановить доступ к аккаунту.",
        reply_markup=menu_keyboard(is_admin(message.from_user.id)),
    )
    await message.answer(MENU_TEXT)


# ------------------------- вход в аккаунт -------------------------

@router.message(Command("login"))
@router.message(F.text == "🔑 Вход в аккаунт")
async def start_login(message: Message, state: FSMContext) -> None:
    if await is_blocked(message, state):
        return
    user = await get_db().get_user(message.from_user.id)
    if user and user.get("logged_in"):
        await message.answer(MENU_TEXT, reply_markup=menu_keyboard(is_admin(message.from_user.id)))
        return
    await state.set_state(Login.nickname)
    await message.answer("Введи свой никнейм:")


@router.message(Login.nickname, F.text)
async def login_nickname(message: Message, state: FSMContext) -> None:
    nickname = (message.text or "").strip()
    if not NICKNAME_RE.fullmatch(nickname):
        await message.answer("Никнейм не подходит: 3–32 символа, латиница, цифры, _")
        return
    try:
        user = await get_db().find_by_nickname(nickname)
    except Exception as exc:
        print(f"login find error: {exc}")
        await message.answer("Ошибка связи с базой. Попробуй ещё раз через минуту.")
        return
    if not user:
        await message.answer("Аккаунт с таким никнеймом не найден. Попробуй ещё раз.")
        return
    owner_id = user.get("user_id")
    if owner_id is None:
        if await get_db().get_user(message.from_user.id):
            await message.answer("Этот ник не твой. Войди под своим аккаунтом.")
            return
        await get_db().ensure_user_id(message.from_user.id)
    elif str(owner_id) != str(message.from_user.id):
        await message.answer("Этот ник не твой. Войди под своим аккаунтом.")
        return
    await state.set_state(Login.password)
    await message.answer("Введи пароль:")


@router.message(Login.password, F.text)
async def login_password(message: Message, state: FSMContext) -> None:
    password = message.text or ""
    password_nospace = password.replace(" ", "")
    try:
        await message.delete()
    except Exception:
        pass
    user = await get_db().get_user(message.from_user.id)
    if not user:
        await message.answer("Аккаунт не найден. Пройди регистрацию.", reply_markup=guest_keyboard())
        return
    stored = user.get("password")
    if stored is not None:
        correct = password == stored or password_nospace == stored.replace(" ", "")
    else:
        correct = verify_password(
            password_nospace, user.get("password_hash", ""), user.get("password_salt", "")
        )
    if not correct:
        await message.answer("Неверный пароль. Попробуй ещё раз.")
        return
    await get_db().patch_user(
        message.from_user.id,
        {"logged_in": True, "login_at": datetime.now(timezone.utc).isoformat()},
    )
    await state.clear()
    await message.answer(MENU_TEXT, reply_markup=menu_keyboard(is_admin(message.from_user.id)))


# ------------------------- меню -------------------------

def buy_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"{d['label']} — {d['price']} ₽", callback_data=f"buy:{i}"
                )
            ]
            for i, d in enumerate(DURATIONS)
        ]
    )


@router.message(F.text == "🛒 Купить подписку")
@router.message(F.text == "🛒 Купить подписку (в разработке)")
async def buy_subscription(message: Message) -> None:
    if await is_blocked(message):
        return
    user = await get_db().get_user(message.from_user.id)
    if not user:
        await message.answer(GUEST_TEXT, reply_markup=guest_keyboard())
        return
    if not user.get("logged_in"):
        await message.answer(MEMBER_TEXT, reply_markup=login_keyboard())
        return
    await message.answer("Выбери тариф:", reply_markup=buy_keyboard())


@router.callback_query(F.data.startswith("buy:"))
async def buy_callback(call: CallbackQuery, state: FSMContext) -> None:
    user = await get_db().get_user(call.from_user.id)
    if user and user.get("blocked"):
        await call.answer("Вы заблокированы", show_alert=True)
        return
    if not user or not user.get("logged_in"):
        await call.answer("Сначала войди в аккаунт", show_alert=True)
        return
    raw = call.data.split(":")[1]
    if raw == "back":
        await state.clear()
        try:
            await call.message.edit_text("Выбери тариф:", reply_markup=buy_keyboard())
        except Exception:
            await call.message.answer("Выбери тариф:", reply_markup=buy_keyboard())
        await call.answer()
        return
    if raw == "proof":
        await state.set_state(PaymentProof.screenshot)
        await call.message.answer(
            "Пришли одним сообщением скриншот оплаты и в подписи к нему напиши "
            "последние 4 цифры карты, с которой платил (ровно 4 цифры, например "
            f"<code>{config.CARD_LAST4}</code>).\n\n"
            "Чтобы отменить, напиши «отмена»."
        )
        await call.answer()
        return
    try:
        index = int(raw)
        duration = DURATIONS[index]
    except Exception:
        await call.answer("Нет такого тарифа", show_alert=True)
        return
    if duration["kind"] == "beta" and not has_active_paid_subscription(user):
        await call.answer(
            "Бета доступна только при наличии активной платной подписки", show_alert=True
        )
        return
    await state.update_data(selected_tariff=index)
    pay_url = f"https://yoomoney.ru/to/{config.YOOMONEY_CARD}?sum={duration['price']}"
    pay_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"💳 Перевести {duration['price']} ₽", url=pay_url)],
            [InlineKeyboardButton(text="📸 Отправить скриншот и сообщение", callback_data="buy:proof")],
            [InlineKeyboardButton(text="↩️ Другой тариф", callback_data="buy:back")],
        ]
    )
    await call.message.answer(
        f"Тариф: {duration['label']} — {duration['price']} ₽\n\n"
        "Нажми «💳 Перевести» — ЮMoney откроет форму с уже указанной суммой.\n"
        f"Или переведи вручную на карту: <code>{config.YOOMONEY_CARD}</code>\n\n"
        "После оплаты нажми «📸 Отправить скриншот и сообщение» и пришли "
        "скриншот с подписью из последних 4 цифр карты, с которой платил "
        f"(например <code>{config.CARD_LAST4}</code>).\n\n"
        "После проверки админом подписка будет выдана автоматически.",
        reply_markup=pay_kb,
    )
    await call.answer()


async def notify_admins_about_payment(bot: Bot, payment_id: str, payment: dict, proof_file_id: str) -> None:
    text = (
        "💳 Новая заявка на оплату\n"
        f"👤 Никнейм: <code>{payment['nickname']}</code>\n"
        f"Тариф: {payment['tariff']} — {payment['price']} ₽\n"
        f"Последние 4 цифры карты: <code>{payment['card_last4']}</code>"
    )
    for admin_id in config.ADMIN_IDS:
        try:
            await bot.send_photo(
                admin_id,
                proof_file_id,
                caption=text,
                reply_markup=payment_decision_keyboard(payment_id),
            )
        except Exception as exc:
            print(f"notify admin {admin_id}: {exc}")


async def finish_payment(message: Message, state: FSMContext, proof_file_id: str, card_last4: str) -> None:
    data = await state.get_data()
    if "selected_tariff" not in data:
        await state.clear()
        await message.answer("Выбери тариф заново.", reply_markup=buy_keyboard())
        return
    index = int(data["selected_tariff"])
    duration = DURATIONS[index]
    user_rec = await get_db().get_user(message.from_user.id)
    if duration["kind"] == "beta" and not has_active_paid_subscription(user_rec):
        await state.clear()
        await message.answer(
            "Бета доступна только при наличии активной платной подписки.",
            reply_markup=menu_keyboard(is_admin(message.from_user.id)),
        )
        return
    payment_id = f"{message.from_user.id}_{int(datetime.now(timezone.utc).timestamp())}_{uuid.uuid4().hex[:6]}"
    payment = {
        "user_id": message.from_user.id,
        "nickname": (user_rec or {}).get("nickname") or "—",
        "tariff_index": index,
        "tariff": duration["label"],
        "kind": duration["kind"],
        "days": duration["days"],
        "price": duration["price"],
        "card_last4": card_last4,
        "proof_file_id": proof_file_id,
        "status": "pending",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    await get_db().save_payment(payment_id, payment)
    await notify_admins_about_payment(message.bot, payment_id, payment, proof_file_id)
    await state.clear()
    await message.answer(
        "Заявка на проверку отправлена ✅\n"
        f"Тариф: {duration['label']} — {duration['price']} ₽\n"
        f"Последние 4 цифры: {card_last4}\n\n"
        "Админ проверит оплату и выдаст подписку.",
        reply_markup=menu_keyboard(is_admin(message.from_user.id)),
    )


@router.message(PaymentProof.screenshot, F.photo)
async def payment_photo(message: Message, state: FSMContext) -> None:
    caption = (message.caption or "").strip()
    if not LAST4_RE.fullmatch(caption):
        await message.answer(
            "Пришли скриншот и в подписи к нему напиши последние 4 цифры карты "
            f"ровно 4 цифрами, например <code>{config.CARD_LAST4}</code>."
        )
        return
    await finish_payment(message, state, message.photo[-1].file_id, caption)


@router.message(PaymentProof.screenshot, F.document)
async def payment_document(message: Message, state: FSMContext) -> None:
    doc = message.document
    if not (doc.mime_type or "").startswith("image/") and not (
        (doc.file_name or "").lower().endswith((".png", ".jpg", ".jpeg", ".webp"))
    ):
        await message.answer("Пришли скриншот оплаты — изображение (PNG/JPG).")
        return
    caption = (message.caption or "").strip()
    if not LAST4_RE.fullmatch(caption):
        await message.answer(
            "Пришли скриншот и в подписи к нему напиши последние 4 цифры карты "
            f"ровно 4 цифрами, например <code>{config.CARD_LAST4}</code>."
        )
        return
    await finish_payment(message, state, doc.file_id, caption)


@router.message(PaymentProof.screenshot, F.text)
async def payment_cancel(message: Message, state: FSMContext) -> None:
    if (message.text or "").strip().lower() == "отмена":
        await state.clear()
        await message.answer("Отменено.", reply_markup=menu_keyboard(is_admin(message.from_user.id)))
        return
    await message.answer(
        "Нужно одним сообщением: скриншот оплаты + подпись с последними 4 цифрами карты "
        f"(например <code>{config.CARD_LAST4}</code>). Или напиши «отмена»."
    )


def find_client_file() -> str | None:
    if config.CLIENT_FILE and os.path.isfile(config.CLIENT_FILE):
        return config.CLIENT_FILE
    folder = os.path.join(os.path.dirname(os.path.abspath(__file__)), "client")
    if os.path.isdir(folder):
        files = [
            os.path.join(folder, name)
            for name in sorted(os.listdir(folder))
            if os.path.isfile(os.path.join(folder, name)) and not name.startswith(".")
        ]
        if files:
            return files[0]
    return None


def download_caption() -> str:
    return "Клиент на 26.2 фабрик"


@router.message(F.text == "📥 Скачать клиент")
async def download_client(message: Message) -> None:
    if await is_blocked(message):
        return
    user = await get_db().get_user(message.from_user.id)
    if not user:
        await message.answer(GUEST_TEXT, reply_markup=guest_keyboard())
        return
    if not user.get("logged_in"):
        await message.answer(MEMBER_TEXT, reply_markup=login_keyboard())
        return
    if not has_client_access(user):
        await message.answer(
            "⛔ Скачать клиент могут только пользователи с активной подпиской.\n"
            "Купи подписку через «🛒 Купить подписку».",
            reply_markup=menu_keyboard(is_admin(message.from_user.id)),
        )
        return
    is_beta = is_beta_subscription(user)
    loader = await get_db().get_loader(beta=is_beta)
    if loader and loader.get("file_id"):
        await message.answer_document(loader["file_id"], caption=download_caption())
        return
    path = find_client_file()
    if not path:
        await message.answer("Файл клиента ещё не добавлен.")
        return
    await message.answer_document(FSInputFile(path), caption=download_caption())


@router.message(F.document)
async def upload_loader(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        return
    doc = message.document
    name = (doc.file_name or "").lower()
    if not (name.endswith(".exe") or name.endswith(".jar")):
        await message.answer("Пришли .exe или .jar файл лоудера документом.")
        return
    is_beta = await state.get_state() == LoaderUpload.beta.state
    await get_db().set_loader(
        {
            "file_id": doc.file_id,
            "file_unique_id": doc.file_unique_id,
            "file_name": doc.file_name,
            "file_size": doc.file_size,
            "mime_type": doc.mime_type,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "updated_by": message.from_user.id,
        },
        beta=is_beta,
    )
    await state.clear()
    await message.answer(
        f"✅ {'Beta ' if is_beta else ''}лоудер обновлён: {doc.file_name}.\n"
        + ("Отправляю только бетам..." if is_beta else "Отправляю подписчикам...")
    )
    await broadcast_loader(message.bot, beta_only=is_beta)
    await message.answer("📢 Рассылка завершена.")


async def broadcast_loader(bot: Bot, beta_only: bool = False) -> None:
    loader = await get_db().get_loader(beta=beta_only)
    if not loader or not loader.get("file_id"):
        return
    users = await get_db().list_users()
    sent = 0
    for uid_str, u in users.items():
        try:
            uid = int(uid_str)
        except Exception:
            continue
        if not isinstance(u, dict) or u.get("blocked") or not u.get("logged_in"):
            continue
        if beta_only:
            if not is_beta_subscription(u):
                continue
        elif not has_client_access(u):
            continue
        try:
            await bot.send_document(uid, loader["file_id"], caption=download_caption())
            sent += 1
        except Exception as exc:
            print(f"broadcast to {uid}: {exc}")
    print(f"broadcast done: {sent} users, beta_only={beta_only}")


@router.message(F.text == "📢 Отправить всем")
async def admin_broadcast_all(message: Message) -> None:
    if not is_admin(message.from_user.id):
        return
    await message.answer("📢 Отправляю лоудер всем...")
    await broadcast_loader(message.bot, beta_only=False)
    await message.answer("✅ Готово.")


@router.message(F.text == "🥽 Beta лоудер")
async def admin_broadcast_beta(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        return
    await state.set_state(LoaderUpload.beta)
    await message.answer("🥽 Пришли .exe или .jar файл — отправлю его только бетам.")


@router.message(F.text == "👤 Профиль")
@router.message(Command("profile"))
@router.message(Command("me"))
async def cmd_profile(message: Message) -> None:
    if await is_blocked(message):
        return
    user = await get_db().get_user(message.from_user.id)
    if not user:
        await message.answer(GUEST_TEXT, reply_markup=guest_keyboard())
        return
    await message.answer(profile_text(user))


@router.message(F.text == "🚪 Выйти")
async def logout(message: Message, state: FSMContext) -> None:
    await state.clear()
    user = await get_db().get_user(message.from_user.id)
    if user:
        await get_db().patch_user(message.from_user.id, {"logged_in": False, "login_at": None})
    await message.answer(MEMBER_TEXT, reply_markup=login_keyboard())


# ------------------------- админ-панель -------------------------

@router.message(F.text == "🛠 Админ-панель")
@router.message(Command("admin"))
async def admin_panel(message: Message, state: FSMContext) -> None:
    await state.clear()
    if not is_admin(message.from_user.id):
        await message.answer("Не понял команду. Нажми /start.", reply_markup=menu_keyboard())
        return
    await message.answer("🛠 Админ-панель", reply_markup=admin_keyboard())


@router.message(F.text == "🔙 Назад")
async def admin_back(message: Message, state: FSMContext) -> None:
    await state.clear()
    if not is_admin(message.from_user.id):
        await message.answer("Не понял команду. Нажми /start.", reply_markup=menu_keyboard())
        return
    await message.answer(MENU_TEXT, reply_markup=menu_keyboard(admin=True))


@router.message(F.text.in_({"🚫 Заблокировать", "🚫 Заблокировать пользователя"}))
async def block_list(message: Message) -> None:
    if not is_admin(message.from_user.id):
        return
    users = await get_db().list_users()
    await message.answer(
        "Кого блокируем? (нажми на пользователя)",
        reply_markup=users_keyboard(users, show_blocked=False),
    )


@router.message(F.text.in_({"✅ Разблокировать", "✅ Разблокировать пользователя"}))
async def unblock_list(message: Message) -> None:
    if not is_admin(message.from_user.id):
        return
    users = await get_db().list_users()
    await message.answer(
        "Кого разблокируем?",
        reply_markup=users_keyboard(users, show_blocked=True),
    )


@router.message(F.text == "📋 Пароли")
async def admin_passwords(message: Message) -> None:
    if not is_admin(message.from_user.id):
        return
    users = await get_db().list_users()
    if not users:
        await message.answer("Пользователей нет.")
        return
    items = []
    for uid, u in sorted(users.items(), key=lambda kv: (kv[1] or {}).get("nickname") or ""):
        if not isinstance(u, dict):
            continue
        pwd = u.get("password") or "(старый аккаунт, пароль неизвестен)"
        items.append(f"{u.get('nickname') or uid}: {pwd}")
    for i in range(0, len(items), 8):
        chunk = items[i : i + 8]
        title = "📋 Пароли" if i == 0 else "📋 Пароли (продолжение)"
        await message.answer(f"{title}:\n" + "\n".join(chunk))


async def refresh_user_list(message: Message, show_blocked: bool) -> None:
    users = await get_db().list_users()
    text = "Список заблокированных:" if show_blocked else "Список пользователей:"
    try:
        await message.edit_text(text, reply_markup=users_keyboard(users, show_blocked))
    except Exception:
        await message.answer(text, reply_markup=users_keyboard(users, show_blocked))


@router.callback_query(F.data.startswith("blk:"))
async def cb_block(call: CallbackQuery) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    uid = int(call.data.split(":")[1])
    if uid in config.ADMIN_IDS:
        await call.answer("Админа заблокировать нельзя", show_alert=True)
        return
    await get_db().patch_user(uid, {"blocked": True, "logged_in": False})
    await call.answer("Заблокирован")
    await refresh_user_list(call.message, show_blocked=False)


@router.callback_query(F.data.startswith("ubk:"))
async def cb_unblock(call: CallbackQuery) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    uid = int(call.data.split(":")[1])
    await get_db().patch_user(uid, {"blocked": False})
    await call.answer("Разблокирован")
    await refresh_user_list(call.message, show_blocked=True)


@router.callback_query(F.data == "adm:none")
async def cb_none(call: CallbackQuery) -> None:
    await call.answer("Пусто")


@router.message(Command("count"))
async def cmd_count(message: Message) -> None:
    if not is_admin(message.from_user.id):
        await message.answer("Не понял команду. Нажми /start.")
        return
    await message.answer(f"Всего зарегистрировано: {await get_db().count_users()}")


@router.message(F.text == "👥 Пользователи")
async def admin_users(message: Message) -> None:
    if not is_admin(message.from_user.id):
        return
    users = await get_db().list_users()
    if not users:
        await message.answer("Пользователей нет.")
        return
    items = []
    for uid, u in sorted(users.items(), key=lambda kv: (kv[1] or {}).get("nickname") or ""):
        if not isinstance(u, dict):
            continue
        nick = u.get("nickname") or str(uid)
        uname = f"@{u['username']}" if u.get("username") else "—"
        status = " 🚫" if u.get("blocked") else ""
        items.append(f"{nick} • {uname}{status}")
    await message.answer(
        "👥 Пользователи:\n" + "\n".join(items),
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[
                [KeyboardButton(text="🔄 Обновить список"), KeyboardButton(text="🔙 Назад")],
            ],
            resize_keyboard=True,
        ),
    )


@router.message(F.text == "🔄 Обновить список")
async def admin_users_refresh(message: Message) -> None:
    if not is_admin(message.from_user.id):
        return
    await admin_users(message)


def hwid_users_keyboard(users: dict) -> InlineKeyboardMarkup:
    buttons = []
    for uid, u in sorted(users.items(), key=lambda kv: (kv[1] or {}).get("nickname") or ""):
        if not isinstance(u, dict):
            continue
        hwid = u.get("hwid")
        if not hwid or hwid == "нет":
            continue
        label = u.get("nickname") or str(uid)
        buttons.append(InlineKeyboardButton(text=f"♻️ {label}", callback_data=f"hwreset:{uid}"))
    if not buttons:
        return InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="пусто", callback_data="adm:none")]]
        )
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def grant_users_keyboard(users: dict) -> InlineKeyboardMarkup:
    buttons = []
    for uid, u in sorted(users.items(), key=lambda kv: (kv[1] or {}).get("nickname") or ""):
        if not isinstance(u, dict):
            continue
        label = u.get("nickname") or str(uid)
        buttons.append(InlineKeyboardButton(text=label, callback_data=f"giv:{uid}"))
    if not buttons:
        return InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="пусто", callback_data="adm:none")]]
        )
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(F.text == "🎁 Выдать подписку")
async def grant_start(message: Message) -> None:
    if not is_admin(message.from_user.id):
        return
    users = await get_db().list_users()
    await message.answer(
        "Кому выдаём подписку?",
        reply_markup=grant_users_keyboard(users),
    )


@router.callback_query(F.data.startswith("giv:"))
async def cb_grant_user(call: CallbackQuery) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    uid = int(call.data.split(":")[1])
    rows = [
        [
            InlineKeyboardButton(
                text=d["label"], callback_data=f"givdur:{uid}:{i}"
            )
        ]
        for i, d in enumerate(DURATIONS)
    ]
    await call.message.edit_text("Какой срок выдаём?", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await call.answer()


@router.callback_query(F.data.startswith("givdur:"))
async def cb_grant_duration(call: CallbackQuery) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    _, raw_uid, raw_index = call.data.split(":")
    uid = int(raw_uid)
    duration = DURATIONS[int(raw_index)]
    target = await get_db().get_user(uid)
    if not target:
        await call.answer("Пользователь не найден", show_alert=True)
        return
    if duration["kind"] == "beta" and not has_active_paid_subscription(target):
        await call.answer("Сначала должна быть активная платная подписка", show_alert=True)
        return
    subscription = grant_subscription(target, duration)
    await get_db().patch_user(uid, {"subscription": subscription})
    nick = target.get("nickname") or uid
    until = date.fromisoformat(subscription["until"])
    term = "навсегда" if subscription["kind"] in ("forever", "beta") else f"до {until.strftime('%d.%m.%Y')}"
    try:
        await call.message.edit_text(
            f"✅ Выдано: {nick}\n"
            f"Тариф: {duration['label']}\n"
            f"Подписка: {term}"
        )
    except Exception:
        pass
    await call.answer("Готово")


def payment_decision_keyboard(payment_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Подтвердить и выдать", callback_data=f"payok:{payment_id}"),
                InlineKeyboardButton(text="❌ Отклонить", callback_data=f"payno:{payment_id}"),
            ]
        ]
    )


async def show_user_payments(message: Message, nickname: str, state: FSMContext | None = None) -> None:
    users = await get_db().list_users()
    matches = [
        (raw_id, u)
        for raw_id, u in users.items()
        if isinstance(u, dict) and nickname.lower() in (u.get("nickname") or "").lower()
    ]
    if not matches:
        if state is not None:
            await state.set_state(AdminCheckPayment.nickname)
        await message.answer("Пользователь с таким никнеймом не найден. Введи никнейм ещё раз:")
        return
    payments = await get_db().list_payments()
    for raw_id, u in matches[:5]:
        nick = u.get("nickname") or raw_id
        user_payments = [
            (pid, p)
            for pid, p in payments.items()
            if isinstance(p, dict)
            and (str(p.get("user_id")) == str(raw_id) or (p.get("nickname") or "").lower() == nick.lower())
        ]
        user_payments.sort(key=lambda kv: kv[1].get("created_at") or "", reverse=True)
        if not user_payments:
            await message.answer(f"👤 {nick}: заявок на оплату нет.")
            continue
        for pid, p in user_payments[:10]:
            status = {
                "pending": "⏳ Ожидает проверки",
                "approved": "✅ Одобрена",
                "rejected": "❌ Отклонена",
            }.get(p.get("status"), p.get("status"))
            text = (
                f"👤 Пользователь: {nick}\n"
                f"Тариф: {p.get('tariff')} — {p.get('price')} ₽\n"
                f"Последние 4 цифры карты: <code>{p.get('card_last4')}</code>\n"
                f"Статус: {status}\n"
                f"Дата: {p.get('created_at', '')[:10]}"
            )
            proof = p.get("proof_file_id")
            if proof:
                markup = payment_decision_keyboard(pid) if p.get("status") == "pending" else None
                try:
                    await message.answer_photo(proof, caption=text, reply_markup=markup)
                except Exception:
                    await message.answer_document(proof, caption=text, reply_markup=markup)
            elif p.get("status") == "pending":
                await message.answer(text, reply_markup=payment_decision_keyboard(pid))
            else:
                await message.answer(text)
    if state is not None:
        await state.clear()


@router.message(Command("checkpay"))
@router.message(F.text.in_({"💳 Проверить оплату", "Проверить оплату"}))
async def admin_check_payment_start(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        return
    await state.set_state(AdminCheckPayment.nickname)
    await message.answer("Введи никнейм пользователя, чтобы проверить его оплату:")


@router.message(AdminCheckPayment.nickname, F.text)
async def admin_check_payment_nickname(message: Message, state: FSMContext) -> None:
    if not is_admin(message.from_user.id):
        await state.clear()
        return
    if (message.text or "").strip().lower() == "отмена":
        await state.clear()
        await message.answer("Отменено.", reply_markup=admin_keyboard())
        return
    await show_user_payments(message, (message.text or "").strip(), state)


@router.callback_query(F.data.startswith("payok:"))
async def cb_payment_approve(call: CallbackQuery) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    payment_id = call.data.split(":", 1)[1]
    payment = await get_db().get_payment(payment_id)
    if not isinstance(payment, dict):
        await call.answer("Заявка не найдена", show_alert=True)
        return
    if payment.get("status") != "pending":
        await call.answer("Заявка уже обработана", show_alert=True)
        return
    user_id = int(payment["user_id"])
    target = await get_db().get_user(user_id)
    if not target:
        await call.answer("Пользователь не найден", show_alert=True)
        return
    try:
        index = int(payment.get("tariff_index", 0))
        duration = DURATIONS[index]
    except Exception:
        await call.answer("Ошибка тарифа", show_alert=True)
        return
    subscription = grant_subscription(target, duration)
    await get_db().patch_user(user_id, {"subscription": subscription})
    await get_db().patch_payment(
        payment_id,
        {"status": "approved", "reviewed_by": call.from_user.id, "reviewed_at": datetime.now(timezone.utc).isoformat()},
    )
    try:
        await bot_send_approved(call, payment, duration, subscription)
    except Exception as exc:
        print(f"notify approved: {exc}")
    await call.answer("Подписка выдана ✅")
    try:
        await call.message.edit_caption(
            (call.message.caption or "") + "\n\n✅ Подтверждено, подписка выдана.",
            reply_markup=None,
        )
    except Exception:
        try:
            await call.message.edit_text(
                "✅ Заявка подтверждена, подписка выдана.", reply_markup=None
            )
        except Exception:
            pass


async def bot_send_approved(call: CallbackQuery, payment: dict, duration: dict, subscription: dict) -> None:
    until = date.fromisoformat(subscription["until"])
    term = (
        "навсегда"
        if subscription["kind"] in ("forever", "beta")
        else f"до {until.strftime('%d.%m.%Y')}"
    )
    await call.message.bot.send_message(
        int(payment["user_id"]),
        f"✅ Оплата подтверждена!\n"
        f"Тариф: {duration['label']} — {duration['price']} ₽\n"
        f"Подписка: {term}\n\n"
        "Теперь доступна кнопка «📥 Скачать клиент».",
        reply_markup=menu_keyboard(is_admin(int(payment["user_id"]))),
    )


@router.callback_query(F.data.startswith("payno:"))
async def cb_payment_reject(call: CallbackQuery) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    payment_id = call.data.split(":", 1)[1]
    payment = await get_db().get_payment(payment_id)
    if not isinstance(payment, dict):
        await call.answer("Заявка не найдена", show_alert=True)
        return
    if payment.get("status") != "pending":
        await call.answer("Заявка уже обработана", show_alert=True)
        return
    await get_db().patch_payment(
        payment_id,
        {"status": "rejected", "reviewed_by": call.from_user.id, "reviewed_at": datetime.now(timezone.utc).isoformat()},
    )
    try:
        await call.message.bot.send_message(
            int(payment["user_id"]),
            "❌ Оплата не подтверждена.\n"
            "Проверь реквизиты и последние 4 цифры карты, затем отправь заявку заново.",
        )
    except Exception as exc:
        print(f"notify rejected: {exc}")
    await call.answer("Отклонено ❌")
    try:
        await call.message.edit_caption(
            (call.message.caption or "") + "\n\n❌ Отклонено.", reply_markup=None
        )
    except Exception:
        try:
            await call.message.edit_text("❌ Заявка отклонена.", reply_markup=None)
        except Exception:
            pass


@router.message(F.text == "🔄 Сбросить HWID")
async def hwid_reset_start(message: Message) -> None:
    if not is_admin(message.from_user.id):
        return
    users = await get_db().list_users()
    await message.answer("Кому сбросить HWID?", reply_markup=hwid_users_keyboard(users))


@router.callback_query(F.data.startswith("hwreset:"))
async def cb_hwid_reset(call: CallbackQuery) -> None:
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    uid = int(call.data.split(":")[1])
    await get_db().patch_user(uid, {"hwid": None})
    await call.answer("HWID сброшен ✅")
    users = await get_db().list_users()
    try:
        await call.message.edit_text(
            "Кому сбросить HWID?", reply_markup=hwid_users_keyboard(users)
        )
    except Exception:
        pass


@router.message(F.text)
async def unknown_text(message: Message, state: FSMContext) -> None:
    if await state.get_state() is not None:
        return
    user = await get_db().get_user(message.from_user.id)
    if user and not user.get("logged_in"):
        nickname = (message.text or "").strip()
        if NICKNAME_RE.fullmatch(nickname):
            found_id = await get_db().find_user_id(nickname)
            if found_id == message.from_user.id:
                await state.set_state(Login.password)
                await message.answer("Введи пароль:")
                return
    if not user:
        markup = guest_keyboard()
    elif user.get("logged_in"):
        markup = menu_keyboard(is_admin(message.from_user.id))
    else:
        markup = login_keyboard()
    await message.answer("Не понял команду. Нажми /start.", reply_markup=markup)


@dp.errors()
async def on_error(event: ErrorEvent) -> None:
    update = event.update
    message = update.message if update and hasattr(update, "message") else None
    print(f"HANDLER ERROR [{type(event.exception).__name__}]: {event.exception}")
    if message is not None:
        try:
            await message.answer("⚠️ Ошибка. Попробуй ещё раз.")
        except Exception:
            pass


async def main() -> None:
    if not config.BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN не задан в .env")
    bot = Bot(config.BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp.include_router(router)
    try:
        await backfill_uids()
    except Exception as exc:
        print(f"backfill error: {exc}")
    try:
        await backfill_user_ids()
    except Exception as exc:
        print(f"backfill user_id error: {exc}")
    try:
        await backfill_subscriptions()
    except Exception as exc:
        print(f"backfill subscriptions error: {exc}")
    print("Bot started, polling...")
    try:
        await dp.start_polling(bot)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
