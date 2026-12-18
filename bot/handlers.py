"""Сценарий бота: phone → code → name. Логика отделена от транспорта, чтобы её можно было тестировать."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from aiogram import BaseMiddleware, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.base import BaseStorage, StorageKey
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .ratelimit import RateLimiter
from .repo import Repo, utcnow
from .validators import DEFAULT_NAME, normalize_phone, validate_name
from .wa_client import WAClient, WAError

log = logging.getLogger("bot")


class Form(StatesGroup):
    phone = State()
    waiting_link = State()
    name = State()


@dataclass
class Services:
    repo: Repo
    wa: WAClient
    limiter: RateLimiter
    cooldown: int = 60
    pair_ttl: int = 160
    bot: Any = None
    storage: BaseStorage | None = None


# ---------- тексты и клавиатуры ----------
ASK_PHONE = "Введи номер WhatsApp в международном формате, например +48 600 100 200."
BAD_PHONE = "Не похоже на номер: нужно 8–15 цифр, без ведущего 0 (формат +код страны...)."
EXPIRED = "Код устарел, начни заново: /start"
BUSY = "У тебя уже есть активная сессия. Дождись окончания кода или отправь /cancel."
RATE = "Слишком много действий, подожди минуту."


def code_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="Код не пришёл", callback_data="resend"),
        InlineKeyboardButton(text="Отмена", callback_data="cancel"),
    ]])


def skip_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="Пропустить", callback_data="skip_name")]])


def code_text(code: str, ttl: int) -> str:
    return (
        f"Твой код: <code>{code}</code>\n\n"
        "В WhatsApp: Настройки → Связанные устройства → Привязать устройство → "
        "«Привязать по номеру телефона» и введи этот код.\n"
        f"Код действует {ttl} секунд."
    )


# ---------- middleware ----------
class RateLimitMiddleware(BaseMiddleware):
    def __init__(self, limiter: RateLimiter):
        self.limiter = limiter

    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        if user and not self.limiter.allow(user.id):
            if isinstance(event, CallbackQuery):
                await event.answer(RATE, show_alert=True)
            else:
                await event.answer(RATE)
            return None
        return await handler(event, data)


# ---------- общая логика выдачи кода ----------
async def issue_code(svc: Services, tg: int, phone: str, resend: bool) -> tuple[str, Any]:
    """Возвращает (статус, данные): ok|busy|wait|error."""
    pr = await svc.repo.get_pair_request(tg)
    now = utcnow()
    if pr and resend:
        wait = svc.cooldown - (now - pr["issued_at"]).total_seconds()
        if wait > 0:
            return "wait", int(wait) + 1
    elif pr and pr["expires_at"] > now:
        return "busy", None
    if resend:
        try:
            await svc.wa.logout(tg)
        except WAError as e:
            if e.key != "no_session":
                return "error", e.key
    try:
        data = await svc.wa.pair(tg, phone)
    except WAError as e:
        return "error", e.key
    await svc.repo.save_pair_request(tg, phone, svc.pair_ttl)
    return "ok", data


ERR_TEXT = {
    "session_exists": BUSY,
    "too_many_sessions": "Сервис сейчас перегружен, попробуй позже.",
    "bad_phone": BAD_PHONE,
    "sidecar_unavailable": "Сервис временно недоступен, попробуй позже.",
}


def err_text(key: str) -> str:
    return ERR_TEXT.get(key, "Не удалось получить код. Попробуй ещё раз позже.")


# ---------- хендлеры ----------
async def cmd_start(message: Message, state: FSMContext, svc: Services):
    if await svc.repo.get_user(message.from_user.id):
        await message.answer("Аккаунт уже привязан. /status — состояние, /logout — отвязать.")
        return
    await state.set_state(Form.phone)
    await message.answer(ASK_PHONE)


async def got_phone(message: Message, state: FSMContext, svc: Services):
    phone = normalize_phone(message.text)
    if phone is None:
        await message.answer(BAD_PHONE)
        return
    status, data = await issue_code(svc, message.from_user.id, phone, resend=False)
    if status == "busy":
        await message.answer(BUSY)
    elif status == "error":
        await message.answer(err_text(data))
    elif status == "ok":
        await state.set_state(Form.waiting_link)
        await message.answer(code_text(data["code"], data.get("ttl", svc.pair_ttl)), reply_markup=code_kb(), parse_mode="HTML")


async def cb_resend(cb: CallbackQuery, state: FSMContext, svc: Services):
    tg = cb.from_user.id
    pr = await svc.repo.get_pair_request(tg)
    if not pr:
        await cb.answer()
        await cb.message.answer(EXPIRED)
        return
    status, data = await issue_code(svc, tg, pr["phone"], resend=True)
    if status == "wait":
        await cb.answer(f"Подожди {data} с перед повторным запросом.", show_alert=True)
    elif status == "error":
        await cb.answer()
        await cb.message.answer(err_text(data))
    else:
        await cb.answer()
        await state.set_state(Form.waiting_link)
        await cb.message.answer(code_text(data["code"], data.get("ttl", svc.pair_ttl)), reply_markup=code_kb(), parse_mode="HTML")


async def _cancel(svc: Services, tg: int) -> None:
    try:
        await svc.wa.logout(tg)
    except WAError:
        pass
    await svc.repo.clear_pair_request(tg)


async def cb_cancel(cb: CallbackQuery, state: FSMContext, svc: Services):
    await _cancel(svc, cb.from_user.id)
    await state.clear()
    await cb.answer()
    await cb.message.answer("Отменено. /start — начать заново.")


async def cmd_cancel(message: Message, state: FSMContext, svc: Services):
    await _cancel(svc, message.from_user.id)
    await state.clear()
    await message.answer("Отменено. /start — начать заново.")


async def _save_name(svc: Services, tg: int, name: str) -> str:
    try:
        await svc.wa.set_name(tg, name)
        note = ""
    except WAError:
        note = "\n(Имя в WhatsApp задать не удалось, оно сохранено локально.)"
    await svc.repo.set_push_name(tg, name)
    return f"Готово! Имя: {name}.{note}"


async def got_name(message: Message, state: FSMContext, svc: Services):
    name = validate_name(message.text)
    if name is None:
        await message.answer("Имя должно быть от 2 до 25 символов.", reply_markup=skip_kb())
        return
    await state.clear()
    await message.answer(await _save_name(svc, message.from_user.id, name))


async def cb_skip_name(cb: CallbackQuery, state: FSMContext, svc: Services):
    await state.clear()
    await cb.answer()
    await cb.message.answer(await _save_name(svc, cb.from_user.id, DEFAULT_NAME))


async def cmd_status(message: Message, svc: Services):
    tg = message.from_user.id
    user = await svc.repo.get_user(tg)
    if not user:
        pr = await svc.repo.get_pair_request(tg)
        await message.answer("Идёт привязка, жду ввода кода в WhatsApp." if pr and pr["expires_at"] > utcnow()
                             else "Аккаунт не привязан. /start")
        return
    try:
        st = await svc.wa.status(tg)
        state = "подключён" if st.get("connected") and st.get("logged_in") else "не в сети"
    except WAError:
        state = "неизвестно (сервис недоступен)"
    await message.answer(f"Номер: +{user['phone']}\nИмя: {user['push_name']}\nСостояние: {state}")


async def cmd_logout(message: Message, state: FSMContext, svc: Services):
    tg = message.from_user.id
    await _cancel(svc, tg)
    await svc.repo.delete_user(tg)
    await state.clear()
    await message.answer("Выход выполнен, данные удалены. /start — привязать заново.")


# ---------- события от сайдкара ----------
def _ctx(svc: Services, tg: int) -> FSMContext:
    return FSMContext(storage=svc.storage, key=StorageKey(bot_id=svc.bot.id, chat_id=tg, user_id=tg))


async def on_paired(svc: Services, tg: int, jid: str, phone: str) -> None:
    await svc.repo.upsert_user(tg, phone, jid)
    await svc.repo.clear_pair_request(tg)
    await _ctx(svc, tg).set_state(Form.name)
    await svc.bot.send_message(tg, "Связано! Как назвать устройство? Введи имя (2–25 символов) или нажми «Пропустить».",
                               reply_markup=skip_kb())


async def on_status(svc: Services, tg: int, status: str) -> None:
    log.info("wa status", extra={"tg": tg, "status": status})
    if status in ("expired", "pair_error"):
        await svc.repo.clear_pair_request(tg)
        await _ctx(svc, tg).clear()
        await svc.bot.send_message(tg, EXPIRED)
    elif status == "logged_out":
        await svc.repo.delete_user(tg)
        await svc.repo.clear_pair_request(tg)
        await svc.bot.send_message(tg, "Сессия WhatsApp завершена (устройство отвязано). /start — привязать заново.")
    elif status == "temp_ban":
        await svc.bot.send_message(tg, "WhatsApp временно ограничил этот номер. Попробуй позже.")
    elif status == "client_outdated":
        await svc.bot.send_message(tg, "Версия клиента WhatsApp устарела, сервису нужно обновление.")


def build_router(limiter: RateLimiter) -> Router:
    """Новый Router на каждый вызов: один Router нельзя подключить к двум Dispatcher."""
    router = Router()
    for observer in (router.message, router.callback_query):
        observer.outer_middleware(RateLimitMiddleware(limiter))
    router.message.register(cmd_start, CommandStart())
    router.message.register(got_phone, Form.phone, F.text)
    router.callback_query.register(cb_resend, F.data == "resend")
    router.callback_query.register(cb_cancel, F.data == "cancel")
    router.message.register(cmd_cancel, Command("cancel"))
    router.message.register(got_name, Form.name, F.text)
    router.callback_query.register(cb_skip_name, F.data == "skip_name")
    router.message.register(cmd_status, Command("status"))
    router.message.register(cmd_logout, Command("logout"))
    return router
